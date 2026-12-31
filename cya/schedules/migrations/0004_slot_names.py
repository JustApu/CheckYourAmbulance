"""The schedule_slot_name table: the names people see for schedule slots (issue #878).

Append-only (A): the newest row of a slot is its name in force. It is written by the audited
SCHEDULE_PUBLISH command for a new slot and by SCHEDULE_RENAME afterwards (cya.schedules.commands).
Besides the table, this adds the rules every audited append-only table has: organization-pair
foreign keys, the id and roles CHECKs, the append-only triggers and the receipt attribution guard
on insert. The insert trigger also keeps a slot's name revisions consecutive and requires that the
slot exists in schedule_rule, which has no row per slot to reference. That no two slots show the
same name is kept by the commands under the organization row lock: it ignores case and accents,
and covers slots that have no row here.

No row is written for existing slots; until renamed they show a readable form of their key.
Reversing drops the table, so it is refused while the table holds a row (the guard is the last
operation, so on reverse it runs first).
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

TABLE = "schedule_slot_name"
UUID = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
ROLES = '["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]'

# (constraint, statement)
FOREIGN_KEYS = [
    (
        f"cya_{TABLE}_{column}_org_fk",
        f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `cya_{TABLE}_{column}_org_fk` "
        f"FOREIGN KEY (organization_id,{column}) REFERENCES `{table}` (organization_id,id) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT",
    )
    for column, table in (("actor_user_id", "user"), ("command_id", "command_receipt"))
]

# (constraint, condition)
CHECKS = [
    (f"cya_{TABLE}_uuid", f"cast(`id` as char charset binary) regexp '{UUID}'"),
    (
        f"cya_{TABLE}_roles",
        "json_type(`actor_roles_at_time`) = 'ARRAY' and json_length(`actor_roles_at_time`) <= 5 "
        f"and json_contains('{ROLES}',`actor_roles_at_time`)",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    f"cya_{TABLE}_bd": f"CREATE TRIGGER `cya_{TABLE}_bd` BEFORE DELETE ON `{TABLE}` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    f"cya_{TABLE}_bi": r"""CREATE TRIGGER cya_schedule_slot_name_bi BEFORE INSERT ON schedule_slot_name
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SCHEDULE_PUBLISH','SCHEDULE_RENAME'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'slot name receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM schedule_rule s WHERE s.organization_id=NEW.organization_id
 AND BINARY s.slot=BINARY NEW.slot)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'slot name without a schedule slot'; END IF;
IF NEW.revision <> (SELECT COALESCE(MAX(n.revision),0)+1 FROM schedule_slot_name n
 WHERE n.organization_id=NEW.organization_id AND BINARY n.slot=BINARY NEW.slot)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'slot name revision order'; END IF;
END""",
    f"cya_{TABLE}_bu": f"CREATE TRIGGER `cya_{TABLE}_bu` BEFORE UPDATE ON `{TABLE}` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to drop the table while it holds a row: the names and their history would go."""
    model = apps.get_model("cya_schedules", "ScheduleSlotName")
    if model._default_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError(
            "cannot reverse cya_schedules 0004 while schedule_slot_name holds rows; "
            "restore a backup or rebuild the database instead"
        )


def _fk(to):
    return models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=to)


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0002_database_rules"),
        ("cya_schedules", "0003_vehicle_officer_roles"),
    ]

    operations = [
        migrations.CreateModel(
            name="ScheduleSlotName",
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
                ("slot", models.CharField(db_collation="utf8mb4_bin", max_length=100)),
                ("revision", models.PositiveIntegerField()),
                ("name", models.CharField(max_length=100)),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
                ("actor_user", _fk("cya_accounts.user")),
                ("command", _fk("cya_core.commandreceipt")),
                ("organization", _fk("cya_accounts.organization")),
            ],
            options={
                "db_table": TABLE,
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="slotname_org_id"),
                    models.UniqueConstraint(
                        fields=("organization", "slot", "revision"), name="slotname_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gt", 0)), name="slotname_positive_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="slotname_name"
                    ),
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
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
