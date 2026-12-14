"""kit_movement: a storage place and note extending a kit assignment event (SPEC 18.0.0 KMV-2,
issue #607).

The table is append-only and attributed to the command that wrote its event. A storage place
is accepted only on an event that names no vehicle; the event must belong to the same kit,
organization and command. Reversing refuses while the table holds rows.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

UUID = "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
ROLES = (
    "json_type(`actor_roles_at_time`) = 'ARRAY' and json_length(`actor_roles_at_time`) <= 5 and "
    'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\','
    "`actor_roles_at_time`)"
)

# (column, referenced table): each reference stays inside the organization.
_ORG_FKS = [
    ("actor_user_id", "user"),
    ("command_id", "command_receipt"),
    ("event_id", "kit_assignment_event"),
    ("kit_id", "kit_instance"),
]
FOREIGN_KEYS = [
    (
        "kit_movement",
        f"cya_kit_movement_{column}_org_fk",
        f"ALTER TABLE `kit_movement` ADD CONSTRAINT `cya_kit_movement_{column}_org_fk` FOREIGN KEY "
        f"(organization_id,{column}) REFERENCES `{target}` (organization_id,id) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT",
    )
    for column, target in _ORG_FKS
]

CHECKS = [
    ("kit_movement", "cya_kit_movement_roles", ROLES),
    ("kit_movement", "cya_kit_movement_uuid", UUID),
]

TRIGGERS = {
    "cya_kit_movement_bd": "CREATE TRIGGER cya_kit_movement_bd BEFORE DELETE ON kit_movement FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_movement_bi": r"""CREATE TRIGGER cya_kit_movement_bi BEFORE INSERT ON kit_movement
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('KIT_ADD','KIT_ASSIGNMENT_RECORD'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit movement receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM kit_assignment_event e WHERE e.id=NEW.event_id
 AND e.organization_id=NEW.organization_id AND e.kit_id=NEW.kit_id
 AND e.command_id=NEW.command_id AND e.recorded_at=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit movement must extend its own command''s assignment event'; END IF;
IF NEW.storage_place IS NOT NULL AND EXISTS (SELECT 1 FROM kit_assignment_event e
 WHERE e.id=NEW.event_id AND e.vehicle_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a kit on a vehicle has no storage place'; END IF;
END""",
    "cya_kit_movement_bu": "CREATE TRIGGER cya_kit_movement_bu BEFORE UPDATE ON kit_movement FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while kit_movement holds a row; it runs first on reverse."""
    model = apps.get_model("cya_kits", "KitMovement")
    if model._default_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError(
            "cannot reverse cya_kits 0004 while kit_movement holds rows (issue #607); "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_core", "0003_vehicle_officer_roles"),
        ("cya_kits", "0003_vehicle_officer_roles"),
    ]

    operations = [
        migrations.CreateModel(
            name="KitMovement",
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
                ("storage_place", models.CharField(max_length=200, null=True)),
                ("note", models.CharField(max_length=500, null=True)),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="movement",
                        to="cya_kits.kitassignmentevent",
                    ),
                ),
                (
                    "kit",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.kitinstance",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "kit_movement",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="kitmove_org_id"),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("storage_place__isnull", True),
                            ("storage_place__regex", "\\S"),
                            _connector="OR",
                        ),
                        name="kitmove_place_nonblank",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("note__isnull", True), ("note__regex", "\\S"), _connector="OR"
                        ),
                        name="kitmove_note_nonblank",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("storage_place__isnull", False),
                            ("note__isnull", False),
                            _connector="OR",
                        ),
                        name="kitmove_says_something",
                    ),
                ],
            },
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
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
