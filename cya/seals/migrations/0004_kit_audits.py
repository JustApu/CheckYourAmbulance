"""Scheduled and random kit and cabinet audits (SPEC 18.0.0 KAUD-1 to KAUD-9, issue #608).

Three new tables: kit_audit_program (append-only revisions, consecutive per program, the subject
fixed by revision 1, nothing after an ended revision), kit_audit_exemption (append-only, ending
within 365 days) and kit_audit_selection (append-only, written only by the audit-selection
worker, one per program period, its period checked against the program's start).

seal_event: the actor becomes nullable, a request may name its selection, and a new event type,
AUDIT_WITHDRAWN, ends a pending audit whose kit or cabinet is no longer sealable (KAUD-4). Its
insert trigger is replaced: every rule of migration 0002 is kept, and the worker's two commands
are admitted with a worker receipt only (no actor user, service worker.kit_audit_selection).
A withdrawal must name the stream's latest request, not already withdrawn, and the subject must
really not be sealable at that instant; it is exempt from the sealable checks, as a break is.

Each SQL statement is its own list item. Reversing refuses while any of the new tables holds a
row, or any seal event has no actor or is a withdrawal; it then restores 0002's trigger.
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

_RULES_0002 = importlib.import_module("cya.seals.migrations.0002_database_rules")

UUID = "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
ROLES = (
    "json_type(`actor_roles_at_time`) = 'ARRAY' and json_length(`actor_roles_at_time`) <= 5 and "
    'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\','
    "`actor_roles_at_time`)"
)

# (table, column, referenced table): each reference stays inside the organization.
_ORG_FKS = [
    ("kit_audit_program", "actor_user_id", "user"),
    ("kit_audit_program", "command_id", "command_receipt"),
    ("kit_audit_program", "kit_definition_id", "kit_definition"),
    ("kit_audit_exemption", "actor_user_id", "user"),
    ("kit_audit_exemption", "command_id", "command_receipt"),
    ("kit_audit_exemption", "kit_id", "kit_instance"),
    ("kit_audit_exemption", "vehicle_id", "vehicle"),
    ("kit_audit_selection", "actor_user_id", "user"),
    ("kit_audit_selection", "command_id", "command_receipt"),
    ("kit_audit_selection", "program_revision_id", "kit_audit_program"),
    ("seal_event", "audit_selection_id", "kit_audit_selection"),
]
FOREIGN_KEYS = [
    (
        table,
        f"cya_{table}_{column}_org_fk",
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{table}_{column}_org_fk` FOREIGN KEY "
        f"(organization_id,{column}) REFERENCES `{target}` (organization_id,id) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT",
    )
    for table, column, target in _ORG_FKS
]

_ACTOR_NULL = (
    "ALTER TABLE `seal_event` MODIFY `actor_user_id` char(36) CHARACTER SET ascii "
    "COLLATE ascii_bin NULL"
)
_ACTOR_NOT_NULL = (
    "ALTER TABLE `seal_event` MODIFY `actor_user_id` char(36) CHARACTER SET ascii "
    "COLLATE ascii_bin NOT NULL"
)

CHECKS = [
    ("kit_audit_program", "cya_kit_audit_program_roles", ROLES),
    ("kit_audit_program", "cya_kit_audit_program_uuid", UUID),
    ("kit_audit_exemption", "cya_kit_audit_exemption_roles", ROLES),
    ("kit_audit_exemption", "cya_kit_audit_exemption_uuid", UUID),
    ("kit_audit_exemption", "cya_kit_audit_exemption_reason_len", "char_length(`reason`) <= 4000"),
    ("kit_audit_selection", "cya_kit_audit_selection_uuid", UUID),
    (
        "kit_audit_selection",
        "cya_kit_audit_selection_lists",
        "json_type(`candidates`) = 'ARRAY' and json_length(`candidates`) <= 2000 and "
        "json_type(`selected`) = 'ARRAY' and json_length(`selected`) <= json_length(`candidates`)",
    ),
]

SEAL_EVENT_BI = r"""CREATE TRIGGER cya_seal_event_bi BEFORE INSERT ON `seal_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_BREAK','SEAL_RESEAL','SEAL_AUDIT_REQUEST','SEAL_AUDIT_SELECT','SEAL_AUDIT_WITHDRAW'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND
 ((NEW.event_type='BREAK' AND r.command_type='SEAL_BREAK') OR
  (NEW.event_type IN ('RESEAL','AUDIT_FULFILLED') AND r.command_type='SEAL_RESEAL') OR
  (NEW.event_type='AUDIT_REQUEST' AND NEW.audit_selection_id IS NULL AND r.command_type='SEAL_AUDIT_REQUEST') OR
  (NEW.event_type='AUDIT_REQUEST' AND NEW.audit_selection_id IS NOT NULL AND r.command_type='SEAL_AUDIT_SELECT') OR
  (NEW.event_type='AUDIT_WITHDRAWN' AND r.command_type='SEAL_AUDIT_WITHDRAW')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal event command mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND
 ((r.command_type IN ('SEAL_AUDIT_SELECT','SEAL_AUDIT_WITHDRAW') AND r.actor_user_id IS NULL
   AND r.service_identity='worker.kit_audit_selection' AND NEW.actor_user_id IS NULL) OR
  (r.command_type NOT IN ('SEAL_AUDIT_SELECT','SEAL_AUDIT_WITHDRAW') AND r.actor_user_id IS NOT NULL
   AND NEW.actor_user_id IS NOT NULL)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal event worker attribution mismatch'; END IF;
IF NEW.kit_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM kit_instance k WHERE k.id=NEW.kit_id
 AND k.organization_id=NEW.organization_id AND k.vehicle_id=NEW.vehicle_id AND k.active=1)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal kit vehicle mismatch'; END IF;
IF NEW.kit_id IS NOT NULL AND NEW.event_type NOT IN ('BREAK','AUDIT_WITHDRAWN') AND NOT EXISTS
 (SELECT 1 FROM kit_seal_designation d WHERE d.kit_id=NEW.kit_id
 AND d.organization_id=NEW.organization_id AND d.recorded_at<=COALESCE(NEW.performed_at,NEW.recorded_at) AND d.sealable=1
 AND NOT EXISTS (SELECT 1 FROM kit_seal_designation n WHERE n.kit_id=d.kit_id
 AND n.organization_id=d.organization_id AND n.sequence>d.sequence AND n.recorded_at<=COALESCE(NEW.performed_at,NEW.recorded_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal kit not sealable'; END IF;
IF NEW.compartment_slot_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM compartment c
 WHERE c.organization_id=NEW.organization_id AND c.vehicle_id=NEW.vehicle_id
 AND c.stable_slot_id=NEW.compartment_slot_id AND c.effective_at<=COALESCE(NEW.performed_at,NEW.recorded_at)
 AND (c.sealable=1 OR NEW.event_type IN ('BREAK','AUDIT_WITHDRAWN')) AND NOT EXISTS (SELECT 1 FROM compartment n
 WHERE n.organization_id=c.organization_id AND n.vehicle_id=c.vehicle_id
 AND n.stable_slot_id=c.stable_slot_id AND n.revision>c.revision
 AND n.effective_at<=COALESCE(NEW.performed_at,NEW.recorded_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal compartment not sealable'; END IF;
IF NEW.event_type='AUDIT_WITHDRAWN' AND NEW.kit_id IS NOT NULL AND EXISTS
 (SELECT 1 FROM kit_seal_designation d WHERE d.kit_id=NEW.kit_id
 AND d.organization_id=NEW.organization_id AND d.recorded_at<=NEW.recorded_at AND d.sealable=1
 AND NOT EXISTS (SELECT 1 FROM kit_seal_designation n WHERE n.kit_id=d.kit_id
 AND n.organization_id=d.organization_id AND n.sequence>d.sequence AND n.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal audit withdrawn while the kit is sealable'; END IF;
IF NEW.event_type='AUDIT_WITHDRAWN' AND NEW.compartment_slot_id IS NOT NULL AND EXISTS
 (SELECT 1 FROM compartment c WHERE c.organization_id=NEW.organization_id AND c.vehicle_id=NEW.vehicle_id
 AND c.stable_slot_id=NEW.compartment_slot_id AND c.effective_at<=NEW.recorded_at
 AND c.sealable=1 AND c.retired=0 AND NOT EXISTS (SELECT 1 FROM compartment n
 WHERE n.organization_id=c.organization_id AND n.vehicle_id=c.vehicle_id
 AND n.stable_slot_id=c.stable_slot_id AND n.revision>c.revision AND n.effective_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal audit withdrawn while the compartment is sealable'; END IF;
IF NEW.event_type='AUDIT_WITHDRAWN' AND (EXISTS (SELECT 1 FROM seal_event x
 WHERE x.audit_request_id=NEW.audit_request_id AND (x.event_type='AUDIT_WITHDRAWN'
 OR NOT EXISTS (SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=x.paper_entry_batch_id)))
 OR EXISTS (SELECT 1 FROM seal_event a JOIN seal_event later ON later.organization_id=a.organization_id
 AND later.kit_id <=> a.kit_id AND (a.kit_id IS NOT NULL OR (later.vehicle_id=a.vehicle_id
 AND later.compartment_slot_id=a.compartment_slot_id))
 AND later.sequence>a.sequence AND later.event_type='AUDIT_REQUEST'
 WHERE a.id=NEW.audit_request_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal audit withdrawal must end the pending request'; END IF;
IF NEW.audit_selection_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM kit_audit_selection s
 WHERE s.id=NEW.audit_selection_id AND s.organization_id=NEW.organization_id
 AND s.command_id=NEW.command_id AND s.recorded_at=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal audit selection mismatch'; END IF;
IF NEW.prior_event_id IS NOT NULL AND NOT EXISTS
 (SELECT 1 FROM seal_event p WHERE p.id=NEW.prior_event_id
 AND p.organization_id=NEW.organization_id AND p.sequence=NEW.sequence-1
 AND (p.recorded_at < NEW.recorded_at OR (p.recorded_at=NEW.recorded_at
 AND p.command_id=NEW.command_id AND p.event_type='RESEAL' AND NEW.event_type='AUDIT_FULFILLED'))
 AND p.kit_id <=> NEW.kit_id AND COALESCE(p.performed_at,p.recorded_at)<=COALESCE(NEW.performed_at,NEW.recorded_at)
 AND (NEW.kit_id IS NOT NULL OR (p.vehicle_id=NEW.vehicle_id
 AND p.compartment_slot_id=NEW.compartment_slot_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal event chain mismatch'; END IF;
IF NEW.audit_request_id IS NOT NULL AND NOT EXISTS
 (SELECT 1 FROM seal_event a WHERE a.id=NEW.audit_request_id
 AND a.organization_id=NEW.organization_id AND a.event_type='AUDIT_REQUEST'
 AND a.sequence < NEW.sequence AND a.kit_id <=> NEW.kit_id
 AND (NEW.kit_id IS NOT NULL OR (a.vehicle_id=NEW.vehicle_id
 AND a.compartment_slot_id=NEW.compartment_slot_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal audit request mismatch'; END IF;
IF (NEW.paper_entry_batch_id IS NULL) <> (NEW.performed_at IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal record needs its batch and performance time'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND (NEW.event_type IN ('AUDIT_REQUEST','AUDIT_WITHDRAWN') OR NEW.performed_at>NEW.recorded_at
 OR NOT EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=NEW.paper_entry_batch_id
  AND b.organization_id=NEW.organization_id AND b.vehicle_id=NEW.vehicle_id
  AND b.actor_user_id=NEW.actor_user_id AND b.performed_at=NEW.performed_at
  AND b.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal record does not match its batch'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND EXISTS (SELECT 1 FROM seal_substitution s
 JOIN seal_event e ON e.id=s.seal_event_id WHERE e.organization_id=NEW.organization_id
 AND e.kit_id<=>NEW.kit_id AND (NEW.kit_id IS NOT NULL OR (e.vehicle_id=NEW.vehicle_id AND e.compartment_slot_id=NEW.compartment_slot_id)) AND COALESCE(s.performed_at,s.recorded_at)>NEW.performed_at
 AND NOT EXISTS (SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=s.paper_entry_batch_id)
 AND NOT EXISTS (SELECT 1 FROM paper_entry_invalidation_event j WHERE j.batch_id=e.paper_entry_batch_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal event precedes later seal evidence'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=NEW.paper_entry_batch_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry batch is invalidated'; END IF;
END"""

TRIGGERS = {
    "cya_kit_audit_program_bd": "CREATE TRIGGER cya_kit_audit_program_bd BEFORE DELETE ON kit_audit_program FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_audit_program_bi": r"""CREATE TRIGGER cya_kit_audit_program_bi BEFORE INSERT ON kit_audit_program
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('KIT_AUDIT_PROGRAM_SET','KIT_AUDIT_PROGRAM_END')
 AND NEW.actor_user_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit audit program receipt attribution mismatch'; END IF;
IF NEW.revision <> 1 + COALESCE((SELECT MAX(p.revision) FROM kit_audit_program p
 WHERE p.organization_id=NEW.organization_id AND p.program_id=NEW.program_id), 0)
 OR EXISTS (SELECT 1 FROM kit_audit_program o WHERE o.program_id=NEW.program_id
 AND o.organization_id<>NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit audit program revisions are consecutive'; END IF;
IF NEW.revision=1 AND NEW.active<>1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a kit audit program starts active'; END IF;
IF NEW.revision>1 AND NOT EXISTS (SELECT 1 FROM kit_audit_program p
 WHERE p.organization_id=NEW.organization_id AND p.program_id=NEW.program_id
 AND p.revision=NEW.revision-1 AND p.active=1 AND p.subject=NEW.subject
 AND p.kit_definition_id <=> NEW.kit_definition_id AND p.recorded_at<NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a kit audit program revision continues an active program of the same subject'; END IF;
IF NEW.revision>1 AND NOT EXISTS (SELECT 1 FROM kit_audit_program p
 WHERE p.organization_id=NEW.organization_id AND p.program_id=NEW.program_id
 AND p.revision=NEW.revision-1 AND p.mode=NEW.mode AND p.period_days=NEW.period_days)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a kit audit program keeps its mode and period'; END IF;
END""",
    "cya_kit_audit_program_bu": "CREATE TRIGGER cya_kit_audit_program_bu BEFORE UPDATE ON kit_audit_program FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_audit_exemption_bd": "CREATE TRIGGER cya_kit_audit_exemption_bd BEFORE DELETE ON kit_audit_exemption FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_audit_exemption_bi": r"""CREATE TRIGGER cya_kit_audit_exemption_bi BEFORE INSERT ON kit_audit_exemption
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='KIT_AUDIT_EXEMPT'
 AND NEW.actor_user_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit audit exemption receipt attribution mismatch'; END IF;
IF NEW.ends_at<=NEW.recorded_at OR NEW.ends_at>NEW.recorded_at + INTERVAL 365 DAY
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a kit audit exemption ends within 365 days'; END IF;
IF NEW.compartment_slot_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM compartment c
 WHERE c.organization_id=NEW.organization_id AND c.vehicle_id=NEW.vehicle_id
 AND c.stable_slot_id=NEW.compartment_slot_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit audit exemption compartment mismatch'; END IF;
END""",
    "cya_kit_audit_exemption_bu": "CREATE TRIGGER cya_kit_audit_exemption_bu BEFORE UPDATE ON kit_audit_exemption FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_audit_selection_bd": "CREATE TRIGGER cya_kit_audit_selection_bd BEFORE DELETE ON kit_audit_selection FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_audit_selection_bi": r"""CREATE TRIGGER cya_kit_audit_selection_bi BEFORE INSERT ON kit_audit_selection
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='SEAL_AUDIT_SELECT'
 AND r.service_identity='worker.kit_audit_selection' AND NEW.actor_user_id IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit audit selection receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM kit_audit_program p WHERE p.id=NEW.program_revision_id
 AND p.organization_id=NEW.organization_id AND p.program_id=NEW.program_id AND p.active=1
 AND p.recorded_at<=NEW.recorded_at AND NOT EXISTS (SELECT 1 FROM kit_audit_program n
 WHERE n.organization_id=p.organization_id AND n.program_id=p.program_id
 AND n.revision>p.revision AND n.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit audit selection must use the program revision in force'; END IF;
IF NOT EXISTS (SELECT 1 FROM kit_audit_program first JOIN kit_audit_program p
 ON p.id=NEW.program_revision_id WHERE first.organization_id=NEW.organization_id
 AND first.program_id=NEW.program_id AND first.revision=1
 AND NEW.period_start=first.recorded_at + INTERVAL (NEW.period_index * IF(p.mode='PERIODIC',1,p.period_days)) DAY
 AND NEW.period_end=NEW.period_start + INTERVAL IF(p.mode='PERIODIC',1,p.period_days) DAY
 AND NEW.period_start<=NEW.recorded_at AND NEW.recorded_at<NEW.period_end)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit audit selection period mismatch'; END IF;
END""",
    "cya_kit_audit_selection_bu": "CREATE TRIGGER cya_kit_audit_selection_bu BEFORE UPDATE ON kit_audit_selection FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while an audit row exists; it runs first on reverse."""
    alias = schema_editor.connection.alias
    for name in ("KitAuditProgram", "KitAuditExemption", "KitAuditSelection"):
        if apps.get_model("cya_seals", name)._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_seals 0004 while {name} holds rows (issue #608); "
                "restore a backup or rebuild the database instead"
            )
    events = apps.get_model("cya_seals", "SealEvent")._default_manager.using(alias)
    if events.filter(models.Q(actor_user__isnull=True) | models.Q(event_type="AUDIT_WITHDRAWN")):
        raise RuntimeError(
            "cannot reverse cya_seals 0004 while worker seal events exist (issue #608); "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_core", "0003_vehicle_officer_roles"),
        ("cya_kits", "0004_kit_movement"),
        ("cya_paper", "0003_vehicle_officer_roles"),
        ("cya_seals", "0003_vehicle_officer_roles"),
    ]

    operations = [
        migrations.CreateModel(
            name="KitAuditExemption",
            fields=[
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "compartment_slot_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("reason", models.TextField()),
                ("ends_at", models.DateTimeField()),
            ],
            options={
                "db_table": "kit_audit_exemption",
            },
        ),
        migrations.CreateModel(
            name="KitAuditProgram",
            fields=[
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "program_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("revision", models.PositiveIntegerField()),
                ("subject", models.CharField(max_length=20)),
                ("mode", models.CharField(max_length=10)),
                ("period_days", models.PositiveSmallIntegerField()),
                ("select_count", models.PositiveIntegerField(null=True)),
                ("select_percent", models.PositiveSmallIntegerField(null=True)),
                ("min_days", models.PositiveSmallIntegerField(null=True)),
                ("active", models.BooleanField()),
            ],
            options={
                "db_table": "kit_audit_program",
            },
        ),
        migrations.CreateModel(
            name="KitAuditSelection",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "program_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("period_index", models.PositiveIntegerField()),
                ("period_start", models.DateTimeField()),
                ("period_end", models.DateTimeField()),
                ("seed", models.CharField(max_length=64)),
                ("candidates", models.JSONField()),
                ("selected", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "kit_audit_selection",
            },
        ),
        migrations.RemoveConstraint(
            model_name="sealevent",
            name="seal_event_type",
        ),
        migrations.RemoveConstraint(
            model_name="sealevent",
            name="seal_event_audit_ref",
        ),
        # The column only becomes nullable. Django's own ALTER would restate the column without
        # its ascii_bin collation, which its foreign keys then refuse, so the change is written
        # out; reversing restores NOT NULL (refuse_reverse_with_rows runs first).
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=[_ACTOR_NULL],
                    reverse_sql=[_ACTOR_NOT_NULL],
                ),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="sealevent",
                    name="actor_user",
                    field=models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
            ],
        ),
        migrations.AddField(
            model_name="kitauditexemption",
            name="actor_user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="kitauditexemption",
            name="command",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_core.commandreceipt",
            ),
        ),
        migrations.AddField(
            model_name="kitauditexemption",
            name="kit",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_checklists.kitinstance",
            ),
        ),
        migrations.AddField(
            model_name="kitauditexemption",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddField(
            model_name="kitauditexemption",
            name="vehicle",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_checklists.vehicle",
            ),
        ),
        migrations.AddField(
            model_name="kitauditprogram",
            name="actor_user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="kitauditprogram",
            name="command",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_core.commandreceipt",
            ),
        ),
        migrations.AddField(
            model_name="kitauditprogram",
            name="kit_definition",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_kits.kitdefinition",
            ),
        ),
        migrations.AddField(
            model_name="kitauditprogram",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddField(
            model_name="kitauditselection",
            name="actor_user",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="kitauditselection",
            name="command",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_core.commandreceipt",
            ),
        ),
        migrations.AddField(
            model_name="kitauditselection",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddField(
            model_name="kitauditselection",
            name="program_revision",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_seals.kitauditprogram",
            ),
        ),
        migrations.AddField(
            model_name="sealevent",
            name="audit_selection",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_seals.kitauditselection",
            ),
        ),
        migrations.AddConstraint(
            model_name="sealevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "event_type__in",
                        ["BREAK", "RESEAL", "AUDIT_REQUEST", "AUDIT_FULFILLED", "AUDIT_WITHDRAWN"],
                    )
                ),
                name="seal_event_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="sealevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("audit_request__isnull", False),
                        ("event_type__in", ["AUDIT_FULFILLED", "AUDIT_WITHDRAWN"]),
                    ),
                    models.Q(
                        models.Q(
                            ("event_type__in", ["AUDIT_FULFILLED", "AUDIT_WITHDRAWN"]),
                            _negated=True,
                        ),
                        ("audit_request__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="seal_event_audit_ref",
            ),
        ),
        migrations.AddConstraint(
            model_name="sealevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("audit_selection__isnull", True),
                    ("event_type", "AUDIT_REQUEST"),
                    _connector="OR",
                ),
                name="seal_event_selection_ref",
            ),
        ),
        migrations.AddConstraint(
            model_name="sealevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("actor_user__isnull", True),
                        models.Q(
                            ("event_type", "AUDIT_WITHDRAWN"),
                            models.Q(
                                ("audit_selection__isnull", False), ("event_type", "AUDIT_REQUEST")
                            ),
                            _connector="OR",
                        ),
                    ),
                    models.Q(
                        ("actor_user__isnull", False),
                        models.Q(("event_type", "AUDIT_WITHDRAWN"), _negated=True),
                        models.Q(
                            models.Q(("event_type", "AUDIT_REQUEST"), _negated=True),
                            ("audit_selection__isnull", True),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="seal_event_actor_shape",
            ),
        ),
        migrations.AddConstraint(
            model_name="sealevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("event_type", "AUDIT_WITHDRAWN"), _negated=True),
                    ("reason", "no longer sealable"),
                    _connector="OR",
                ),
                name="seal_event_withdrawn_reason",
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditexemption",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="kitauditexempt_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditexemption",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("compartment_slot_id__isnull", True),
                        ("kit__isnull", False),
                        ("vehicle__isnull", True),
                    ),
                    models.Q(
                        ("compartment_slot_id__isnull", False),
                        ("kit__isnull", True),
                        ("vehicle__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="kitauditexempt_subject",
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditexemption",
            constraint=models.CheckConstraint(
                condition=models.Q(("reason__regex", "\\S")), name="kitauditexempt_reason"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditexemption",
            constraint=models.CheckConstraint(
                condition=models.Q(("ends_at__gt", models.F("recorded_at"))),
                name="kitauditexempt_ends",
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="kitauditprog_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.UniqueConstraint(
                fields=("program_id", "revision"), name="kitauditprog_rev"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="kitauditprog_rev_min"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("kit_definition__isnull", False), ("subject", "KIT_DEFINITION")),
                    models.Q(("kit_definition__isnull", True), ("subject", "CABINETS")),
                    _connector="OR",
                ),
                name="kitauditprog_subject",
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.CheckConstraint(
                condition=models.Q(("mode__in", ("PERIODIC", "RANDOM"))), name="kitauditprog_mode"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.CheckConstraint(
                condition=models.Q(("period_days__gte", 1), ("period_days__lte", 365)),
                name="kitauditprog_period",
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("mode", "PERIODIC"),
                        ("select_count__isnull", True),
                        ("select_percent__isnull", True),
                    ),
                    models.Q(
                        ("mode", "RANDOM"),
                        ("select_count__isnull", False),
                        ("select_percent__isnull", True),
                    ),
                    models.Q(
                        ("mode", "RANDOM"),
                        ("select_count__isnull", True),
                        ("select_percent__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="kitauditprog_amount",
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("select_count__isnull", True),
                    models.Q(("select_count__gte", 1), ("select_count__lte", 2000)),
                    _connector="OR",
                ),
                name="kitauditprog_count",
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("select_percent__isnull", True),
                    models.Q(("select_percent__gte", 1), ("select_percent__lte", 100)),
                    _connector="OR",
                ),
                name="kitauditprog_percent",
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("min_days__isnull", True),
                    models.Q(("min_days__gte", 1), ("min_days__lte", 365)),
                    _connector="OR",
                ),
                name="kitauditprog_min_days",
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditprogram",
            constraint=models.CheckConstraint(
                condition=models.Q(("active__in", [True, False])), name="kitauditprog_active"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditselection",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="kitauditsel_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditselection",
            constraint=models.UniqueConstraint(
                fields=("program_id", "period_index"), name="kitauditsel_period"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditselection",
            constraint=models.CheckConstraint(
                condition=models.Q(("actor_user__isnull", True)), name="kitauditsel_worker"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditselection",
            constraint=models.CheckConstraint(
                condition=models.Q(("seed__regex", "^[0-9a-f]{32}$")), name="kitauditsel_seed"
            ),
        ),
        migrations.AddConstraint(
            model_name="kitauditselection",
            constraint=models.CheckConstraint(
                condition=models.Q(("period_end__gt", models.F("period_start"))),
                name="kitauditsel_period_order",
            ),
        ),
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in FOREIGN_KEYS],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"
                for table, name, _sql in reversed(FOREIGN_KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK ({condition})"
                for table, name, condition in CHECKS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`"
                for table, name, _condition in reversed(CHECKS)
            ],
        ),
        migrations.RunSQL(
            sql=["DROP TRIGGER IF EXISTS `cya_seal_event_bi`", SEAL_EVENT_BI],
            reverse_sql=[
                "DROP TRIGGER IF EXISTS `cya_seal_event_bi`",
                _RULES_0002.TRIGGERS["cya_seal_event_bi"],
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
