"""kit_definition_draft_discard: who discarded a working draft and when (SPEC 23.4.0 CHK-2c, issue #885).

Append-only, one row for each discarded revision, written by KIT_DEFINITION_DRAFT_DISCARD. Only
the newest revision can be discarded, and never a published one; a discarded revision can
never be published. Reversing refuses while the table holds rows.

It also adds kit_definition_version.saved_by, who saved a revision (CHK-2a). Unpublished revisions
get it from the command that saved them; published ones are frozen and keep null, and their
publication names its actor.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

TABLE = "kit_definition_draft_discard"
UUID = "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
ROLES = (
    "json_type(`actor_roles_at_time`) = 'ARRAY' and json_length(`actor_roles_at_time`) <= 5 and "
    'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\','
    "`actor_roles_at_time`)"
)

# (column, referenced table): each reference stays inside the organization.
FOREIGN_KEYS = [
    (
        f"cya_{TABLE}_{column}_org_fk",
        f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `cya_{TABLE}_{column}_org_fk` FOREIGN KEY "
        f"(organization_id,{column}) REFERENCES `{target}` (organization_id,id) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT",
    )
    for column, target in (
        ("actor_user_id", "user"),
        ("command_id", "command_receipt"),
        ("version_id", "kit_definition_version"),
    )
]
CHECKS = [(f"cya_{TABLE}_roles", ROLES), (f"cya_{TABLE}_uuid", UUID)]

TRIGGERS = {
    "cya_kit_definition_draft_discard_bd": "CREATE TRIGGER cya_kit_definition_draft_discard_bd BEFORE DELETE ON kit_definition_draft_discard FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_definition_draft_discard_bi": r"""CREATE TRIGGER cya_kit_definition_draft_discard_bi BEFORE INSERT ON kit_definition_draft_discard
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='KIT_DEFINITION_DRAFT_DISCARD')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'draft discard receipt attribution mismatch'; END IF;
IF EXISTS (SELECT 1 FROM kit_definition_publication p WHERE p.version_id=NEW.version_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a published version cannot be discarded'; END IF;
IF EXISTS (SELECT 1 FROM kit_definition_version v JOIN kit_definition_version n ON n.definition_id=v.definition_id
 WHERE v.id=NEW.version_id AND n.revision>v.revision)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only the newest revision can be discarded'; END IF;
END""",
    "cya_kit_definition_draft_discard_bu": "CREATE TRIGGER cya_kit_definition_draft_discard_bu BEFORE UPDATE ON kit_definition_draft_discard FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_definition_publication_discard_bi": r"""CREATE TRIGGER cya_kit_definition_publication_discard_bi BEFORE INSERT ON kit_definition_publication
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM kit_definition_draft_discard d WHERE d.version_id=NEW.version_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a discarded draft cannot be published'; END IF;
END""",
}

SAVED_BY_FK = "cya_kit_definition_version_saved_by_id_org_fk"
# A revision's created_at is its command's recorded_at. Left null unless exactly one person fits.
BACKFILL = """UPDATE kit_definition_version v JOIN (
 SELECT u.id, MIN(r.actor_user_id) AS actor FROM kit_definition_version u
 JOIN command_receipt r ON r.organization_id=u.organization_id AND r.recorded_at=u.created_at
 WHERE r.actor_user_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM kit_definition_publication p WHERE p.version_id=u.id)
 GROUP BY u.id HAVING COUNT(DISTINCT r.actor_user_id)=1
) s ON s.id=v.id SET v.saved_by_id=s.actor"""


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo, before it drops anything, while a discard is recorded."""
    model = apps.get_model("cya_kits", "KitDefinitionDraftDiscard")
    if model._default_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError(
            "cannot reverse cya_kits 0006 while kit_definition_draft_discard holds rows (issue #885); "
            "restore a backup or rebuild the database instead"
        )


def _reference(to, one=False):
    kind = models.OneToOneField if one else models.ForeignKey
    return kind(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=to)


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0003_vehicle_officer_roles"),
        ("cya_kits", "0005_measurement_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="KitDefinitionDraftDiscard",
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
                ("actor_user", _reference("cya_accounts.user")),
                ("command", _reference("cya_core.commandreceipt")),
                ("organization", _reference("cya_accounts.organization")),
                ("version", _reference("cya_kits.kitdefinitionversion", one=True)),
            ],
            options={
                "db_table": TABLE,
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="kitdefdiscard_org_id"
                    )
                ],
            },
        ),
        migrations.RunSQL(
            sql=[sql for _name, sql in FOREIGN_KEYS],
            reverse_sql=[
                f"ALTER TABLE `{TABLE}` DROP FOREIGN KEY `{name}`"
                for name, _sql in reversed(FOREIGN_KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `{name}` CHECK ({condition})"
                for name, condition in CHECKS
            ],
            reverse_sql=[
                f"ALTER TABLE `{TABLE}` DROP CONSTRAINT `{name}`"
                for name, _condition in reversed(CHECKS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.AddField(
            model_name="kitdefinitionversion",
            name="saved_by",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.RunSQL(
            sql=f"ALTER TABLE `kit_definition_version` ADD CONSTRAINT `{SAVED_BY_FK}` FOREIGN KEY "
            "(organization_id,saved_by_id) REFERENCES `user` (organization_id,id) "
            "ON DELETE RESTRICT ON UPDATE RESTRICT",
            reverse_sql=f"ALTER TABLE `kit_definition_version` DROP FOREIGN KEY `{SAVED_BY_FK}`",
        ),
        migrations.RunSQL(sql=BACKFILL, reverse_sql=migrations.RunSQL.noop),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
