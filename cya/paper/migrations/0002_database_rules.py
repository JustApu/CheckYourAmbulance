"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: organization-pair foreign keys, CHECK constraints, and triggers. They were
copied from a database migrated through the old chain, and a database built from the new migrations
was compared with it (the PR for #501 records the comparison). The SPEC and design notes cited in
the old migrations still describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "paper_entry_batch",
        "cya_paper_entry_batch_actor_user_id_org_fk",
        "ALTER TABLE `paper_entry_batch` ADD CONSTRAINT `cya_paper_entry_batch_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_batch",
        "cya_paper_entry_batch_checklist_version_id_org_fk",
        "ALTER TABLE `paper_entry_batch` ADD CONSTRAINT `cya_paper_entry_batch_checklist_version_id_org_fk` FOREIGN KEY (organization_id,checklist_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_batch",
        "cya_paper_entry_batch_command_id_org_fk",
        "ALTER TABLE `paper_entry_batch` ADD CONSTRAINT `cya_paper_entry_batch_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_batch",
        "cya_paper_entry_batch_vehicle_id_org_fk",
        "ALTER TABLE `paper_entry_batch` ADD CONSTRAINT `cya_paper_entry_batch_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_invalidation_event",
        "cya_paper_entry_invalidation_event_actor_user_id_org_fk",
        "ALTER TABLE `paper_entry_invalidation_event` ADD CONSTRAINT `cya_paper_entry_invalidation_event_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_invalidation_event",
        "cya_paper_entry_invalidation_event_batch_id_org_fk",
        "ALTER TABLE `paper_entry_invalidation_event` ADD CONSTRAINT `cya_paper_entry_invalidation_event_batch_id_org_fk` FOREIGN KEY (organization_id,batch_id) REFERENCES `paper_entry_batch` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_invalidation_event",
        "cya_paper_entry_invalidation_event_command_id_org_fk",
        "ALTER TABLE `paper_entry_invalidation_event` ADD CONSTRAINT `cya_paper_entry_invalidation_event_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_kit_version",
        "cya_paper_entry_kit_version_actor_user_id_org_fk",
        "ALTER TABLE `paper_entry_kit_version` ADD CONSTRAINT `cya_paper_entry_kit_version_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_kit_version",
        "cya_paper_entry_kit_version_batch_id_org_fk",
        "ALTER TABLE `paper_entry_kit_version` ADD CONSTRAINT `cya_paper_entry_kit_version_batch_id_org_fk` FOREIGN KEY (organization_id,batch_id) REFERENCES `paper_entry_batch` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_kit_version",
        "cya_paper_entry_kit_version_command_id_org_fk",
        "ALTER TABLE `paper_entry_kit_version` ADD CONSTRAINT `cya_paper_entry_kit_version_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_kit_version",
        "cya_paper_entry_kit_version_kit_definition_version_id_org_fk",
        "ALTER TABLE `paper_entry_kit_version` ADD CONSTRAINT `cya_paper_entry_kit_version_kit_definition_version_id_org_fk` FOREIGN KEY (organization_id,kit_definition_version_id) REFERENCES `kit_definition_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_performer",
        "cya_paper_entry_performer_actor_user_id_org_fk",
        "ALTER TABLE `paper_entry_performer` ADD CONSTRAINT `cya_paper_entry_performer_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_performer",
        "cya_paper_entry_performer_batch_id_org_fk",
        "ALTER TABLE `paper_entry_performer` ADD CONSTRAINT `cya_paper_entry_performer_batch_id_org_fk` FOREIGN KEY (organization_id,batch_id) REFERENCES `paper_entry_batch` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_performer",
        "cya_paper_entry_performer_command_id_org_fk",
        "ALTER TABLE `paper_entry_performer` ADD CONSTRAINT `cya_paper_entry_performer_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "paper_entry_performer",
        "cya_paper_entry_performer_performer_id_org_fk",
        "ALTER TABLE `paper_entry_performer` ADD CONSTRAINT `cya_paper_entry_performer_performer_id_org_fk` FOREIGN KEY (organization_id,performer_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "paper_entry_batch",
        "cya_paper_entry_batch_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "paper_entry_batch",
        "cya_paper_entry_batch_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "paper_entry_invalidation_event",
        "cya_paper_entry_invalidation_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "paper_entry_invalidation_event",
        "cya_paper_entry_invalidation_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "paper_entry_kit_version",
        "cya_paper_entry_kit_version_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "paper_entry_kit_version",
        "cya_paper_entry_kit_version_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "paper_entry_performer",
        "cya_paper_entry_performer_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "paper_entry_performer",
        "cya_paper_entry_performer_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_paper_entry_batch_bd": "CREATE TRIGGER cya_paper_entry_batch_bd BEFORE DELETE ON paper_entry_batch FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_paper_entry_batch_bi": r"""CREATE TRIGGER cya_paper_entry_batch_bi BEFORE INSERT ON paper_entry_batch
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='PAPER_ENTRY_BATCH_RECORD')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM checklist_version v
 JOIN checklist_template t ON t.id=v.template_id AND t.organization_id=v.organization_id
 JOIN checklist_publication p ON p.checklist_version_id=v.id AND p.organization_id=v.organization_id
 WHERE v.id=NEW.checklist_version_id AND v.organization_id=NEW.organization_id AND t.vehicle_id=NEW.vehicle_id
 AND p.recorded_at<=NEW.recorded_at AND p.effective_at<=NEW.performed_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry batch checklist version not in force for the vehicle'; END IF;
END""",
    "cya_paper_entry_batch_bu": "CREATE TRIGGER cya_paper_entry_batch_bu BEFORE UPDATE ON paper_entry_batch FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_paper_entry_invalidation_event_bd": "CREATE TRIGGER cya_paper_entry_invalidation_event_bd BEFORE DELETE ON paper_entry_invalidation_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_paper_entry_invalidation_event_bi": r"""CREATE TRIGGER cya_paper_entry_invalidation_event_bi BEFORE INSERT ON paper_entry_invalidation_event
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='PAPER_ENTRY_BATCH_INVALIDATION'
 AND JSON_VALUE(r.response_body,'$.batch_id')=NEW.batch_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry invalidation receipt attribution mismatch'; END IF;
IF NOT (JSON_CONTAINS(NEW.actor_roles_at_time, '"SUPERVISOR"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time, '"ADMINISTRATOR"'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry invalidation needs a supervisor or administrator'; END IF;
IF EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=NEW.batch_id
 AND b.actor_user_id=NEW.actor_user_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a paper entry batch cannot be invalidated by its entry actor'; END IF;
IF EXISTS (SELECT 1 FROM check_record c WHERE c.organization_id=NEW.organization_id
  AND c.paper_entry_batch_id=NEW.batch_id AND c.root_check_id=c.id
  AND NOT EXISTS (SELECT 1 FROM check_event e WHERE e.root_check_id=c.id
   AND e.event_type='INVALIDATION'))
 OR EXISTS (SELECT 1 FROM odometer_entry o WHERE o.organization_id=NEW.organization_id
  AND o.paper_entry_batch_id=NEW.batch_id AND o.root_entry_id=o.id
  AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.root_odometer_id=o.id
   AND x.event_type='INVALIDATION'))
 OR EXISTS (SELECT 1 FROM engine_hours_entry h WHERE h.organization_id=NEW.organization_id
  AND h.paper_entry_batch_id=NEW.batch_id AND h.root_entry_id=h.id
  AND NOT EXISTS (SELECT 1 FROM reading_event x WHERE x.root_hours_id=h.id
   AND x.event_type='INVALIDATION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a record chain of the paper entry batch is not invalidated'; END IF;
END""",
    "cya_paper_entry_invalidation_event_bu": "CREATE TRIGGER cya_paper_entry_invalidation_event_bu BEFORE UPDATE ON paper_entry_invalidation_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_paper_entry_kit_version_bd": "CREATE TRIGGER cya_paper_entry_kit_version_bd BEFORE DELETE ON paper_entry_kit_version FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_paper_entry_kit_version_bi": r"""CREATE TRIGGER cya_paper_entry_kit_version_bi BEFORE INSERT ON paper_entry_kit_version
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='PAPER_ENTRY_BATCH_RECORD')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=NEW.batch_id
 AND b.organization_id=NEW.organization_id AND b.command_id=NEW.command_id AND b.recorded_at=NEW.recorded_at
 AND b.actor_user_id=NEW.actor_user_id AND b.actor_roles_at_time=NEW.actor_roles_at_time)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry row is not of its batch command'; END IF;
IF NOT EXISTS (SELECT 1 FROM paper_entry_batch b
 JOIN kit_definition_version kv ON kv.id=NEW.kit_definition_version_id AND kv.organization_id=b.organization_id
 JOIN kit_definition_publication kp ON kp.version_id=kv.id AND kp.organization_id=kv.organization_id
 JOIN checklist_kit_placement cp ON cp.checklist_version_id=b.checklist_version_id
  AND cp.definition_id=kv.definition_id
 WHERE b.id=NEW.batch_id AND kp.recorded_at<=NEW.recorded_at AND kp.effective_at<=b.performed_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry kit version not in force for the batch checklist'; END IF;
END""",
    "cya_paper_entry_kit_version_bu": "CREATE TRIGGER cya_paper_entry_kit_version_bu BEFORE UPDATE ON paper_entry_kit_version FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_paper_entry_performer_bd": "CREATE TRIGGER cya_paper_entry_performer_bd BEFORE DELETE ON paper_entry_performer FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_paper_entry_performer_bi": r"""CREATE TRIGGER cya_paper_entry_performer_bi BEFORE INSERT ON paper_entry_performer
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='PAPER_ENTRY_BATCH_RECORD')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=NEW.batch_id
 AND b.organization_id=NEW.organization_id AND b.command_id=NEW.command_id AND b.recorded_at=NEW.recorded_at
 AND b.actor_user_id=NEW.actor_user_id AND b.actor_roles_at_time=NEW.actor_roles_at_time)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry row is not of its batch command'; END IF;
IF NOT (JSON_CONTAINS(NEW.actor_roles_at_time, '"SUPERVISOR"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time, '"ADMINISTRATOR"')
 OR (NEW.performer_id=NEW.actor_user_id AND (JSON_CONTAINS(NEW.actor_roles_at_time, '"CREW"')
  OR JSON_CONTAINS(NEW.actor_roles_at_time, '"EMT"'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry performer not permitted for the entry actor'; END IF;
END""",
    "cya_paper_entry_performer_bu": "CREATE TRIGGER cya_paper_entry_performer_bu BEFORE UPDATE ON paper_entry_performer FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_paper's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_paper").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_paper while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_kits", "0001_initial"),
        ("cya_paper", "0001_initial"),
    ]

    operations = [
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
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
