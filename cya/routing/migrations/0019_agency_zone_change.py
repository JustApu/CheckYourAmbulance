"""Changing an agency's time zone (SPEC 15.1.0 TIME-5 "Changing the zone"; issue #481). Routing only.

The maintenance fence gains a fifth holder, ZONE: a zone change being applied. routing_agency
gains maintenance_operation, the operation id of the change a ZONE fence is held for (TIME-5: the
fence "records who holds it, here the zone change under its operation id"); a CHECK keeps it set
exactly when the holder is ZONE.

routing_agency_zone_change records each change, Pending until routing_agency_zone_change_end
records how it ended (APPLIED or CANCELLED). Both are append-only like the other routing audit
tables. Only the schema owner writes them (the runtime login gets no privilege on them), and
insert triggers refuse a row unless the operator's routing audit event of the same operation id,
with its outbox copy for the agency, is already there:
- a change is refused while the agency has another Pending change (at most one, TIME-5 "Later
  instants"); the service also checks it under the agency row's lock;
- an end is refused while the agency's fence is still held for the change: a cancellation once
  the fence is raised for it, and an APPLIED end unless the same transaction lowered it first
  ("Lowering it");
- an APPLIED end is refused unless the routing entry's copy of the zone is already the new zone.

Reversing is refused while any zone change exists or any fence is held for one.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.accounts.fields import UUID_PATTERN
from tools.audit_enforcement import append_only_triggers

CHANGE = "routing_agency_zone_change"
END = "routing_agency_zone_change_end"
UUID_COLUMNS = {
    CHANGE: ("id", "agency_id", "operation_id"),
    END: ("id", "change_id", "operation_id"),
}
CHANGE_TRIGGER = "cya_routing_agency_zone_change_bi"
END_TRIGGER = "cya_routing_agency_zone_change_end_bi"


# The routing audit event of an operator's zone-change action, with its outbox copy.
def _audited(action, target_id, agency_id):
    return f"""EXISTS (
      SELECT 1 FROM `routing_audit_event` e
        JOIN `routing_audit_outbox` x ON x.event_id = e.id AND x.agency_id = e.agency_id
      WHERE e.operation_id = NEW.operation_id AND e.action = {action}
        AND e.outcome = 'SUCCEEDED' AND e.actor_kind = 'OPERATOR'
        AND e.target_type = 'agency_zone_change' AND e.target_id = {target_id}
        AND e.agency_id = {agency_id}
    )"""


CHANGE_TRIGGER_SQL = f"""CREATE TRIGGER `{CHANGE_TRIGGER}` BEFORE INSERT ON `{CHANGE}`
FOR EACH ROW
BEGIN
  IF NOT {_audited("'AGENCY_ZONE_CHANGE_RECORDED'", "NEW.id", "NEW.agency_id")} THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a zone change needs its audit event';
  END IF;
  IF EXISTS (
    SELECT 1 FROM `{CHANGE}` c WHERE c.agency_id = NEW.agency_id
      AND NOT EXISTS (SELECT 1 FROM `{END}` e WHERE e.change_id = c.id)
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the agency already has a pending zone change';
  END IF;
END"""

END_TRIGGER_SQL = f"""CREATE TRIGGER `{END_TRIGGER}` BEFORE INSERT ON `{END}`
FOR EACH ROW
BEGIN
  IF NOT {
    _audited(
        "CONCAT('AGENCY_ZONE_CHANGE_', NEW.outcome)",
        "NEW.change_id",
        f"(SELECT c.agency_id FROM `{CHANGE}` c WHERE c.id = NEW.change_id)",
    )
} THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a zone change end needs its audit event';
  END IF;
  IF EXISTS (
    SELECT 1 FROM `{CHANGE}` c JOIN `routing_agency` a ON a.id = c.agency_id
    WHERE c.id = NEW.change_id AND a.maintenance_reason = 'ZONE'
      AND a.maintenance_operation = c.operation_id
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the fence is still held for the zone change';
  END IF;
  IF NEW.outcome = 'APPLIED' AND NOT EXISTS (
    SELECT 1 FROM `{CHANGE}` c JOIN `routing_agency` a ON a.id = c.agency_id
    WHERE c.id = NEW.change_id AND BINARY a.station_zone = BINARY c.new_zone
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an applied zone change needs the new zone';
  END IF;
END"""


def _uuid_check(table, column):
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{table}_{column}_uuid` "
        f"CHECK (BINARY `{column}` REGEXP '{UUID_PATTERN}')"
    )


FORWARD = [
    *(_uuid_check(table, column) for table, columns in UUID_COLUMNS.items() for column in columns),
    _uuid_check("routing_agency", "maintenance_operation"),
    *append_only_triggers(CHANGE),
    *append_only_triggers(END),
    CHANGE_TRIGGER_SQL,
    END_TRIGGER_SQL,
]
REVERSE = [
    f"DROP TRIGGER `{END_TRIGGER}`",
    f"DROP TRIGGER `{CHANGE_TRIGGER}`",
    *(f"DROP TRIGGER `cya_{table}_{suffix}`" for table in (END, CHANGE) for suffix in ("bd", "bu")),
    "ALTER TABLE `routing_agency` DROP CONSTRAINT `cya_routing_agency_maintenance_operation_uuid`",
    *(
        f"ALTER TABLE `{table}` DROP CONSTRAINT `cya_{table}_{column}_uuid`"
        for table in (END, CHANGE)
        for column in reversed(UUID_COLUMNS[table])
    ),
]


def refuse_reverse_with_rows(apps, schema_editor):
    queries = (
        f"SELECT COUNT(*) FROM `{CHANGE}`",
        "SELECT COUNT(*) FROM `routing_agency` WHERE maintenance_reason = 'ZONE'",
    )
    with schema_editor.connection.cursor() as cursor:
        for query in queries:
            cursor.execute(query)
            if cursor.fetchone()[0]:
                raise RuntimeError("cannot reverse while agency zone changes exist")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0018_agency_station_zone"),
    ]

    operations = [
        migrations.CreateModel(
            name="AgencyZoneChange",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_ordered_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
                ("old_zone", models.CharField(max_length=64)),
                ("new_zone", models.CharField(max_length=64)),
                ("effective_at", models.DateTimeField()),
                ("reason", models.CharField(max_length=500)),
                ("operator", models.CharField(max_length=200)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "routing_agency_zone_change",
            },
        ),
        migrations.CreateModel(
            name="AgencyZoneChangeEnd",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_ordered_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "outcome",
                    models.CharField(
                        choices=[("APPLIED", "Applied"), ("CANCELLED", "Cancelled")],
                        max_length=9,
                    ),
                ),
                ("ended_at", models.DateTimeField()),
                ("operator", models.CharField(max_length=200)),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
            ],
            options={
                "db_table": "routing_agency_zone_change_end",
            },
        ),
        migrations.RemoveConstraint(
            model_name="agency",
            name="routing_agency_maintenance_reason",
        ),
        migrations.AddField(
            model_name="agency",
            name="maintenance_operation",
            field=cya.accounts.fields.IdentityIDField(
                blank=True,
                db_collation="ascii_bin",
                default=None,
                editable=False,
                max_length=36,
                null=True,
            ),
        ),
        migrations.AddConstraint(
            model_name="agency",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("maintenance_reason__in", ["", "MIGRATE", "MANUAL", "RESTORE", "ZONE"])
                ),
                name="routing_agency_maintenance_reason",
            ),
        ),
        migrations.AddConstraint(
            model_name="agency",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("maintenance_operation__isnull", False), ("maintenance_reason", "ZONE")
                    ),
                    models.Q(
                        models.Q(("maintenance_reason", "ZONE"), _negated=True),
                        ("maintenance_operation__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="routing_agency_maintenance_operation",
            ),
        ),
        migrations.AddField(
            model_name="agencyzonechange",
            name="agency",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_routing.agency",
            ),
        ),
        migrations.AddField(
            model_name="agencyzonechangeend",
            name="change",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="end",
                to="cya_routing.agencyzonechange",
            ),
        ),
        migrations.AddIndex(
            model_name="agencyzonechange",
            index=models.Index(fields=["agency", "recorded_at"], name="routing_zone_change_agency"),
        ),
        migrations.AddIndex(
            model_name="agencyzonechange",
            index=models.Index(fields=["effective_at"], name="routing_zone_change_due"),
        ),
        migrations.AddConstraint(
            model_name="agencyzonechange",
            constraint=models.CheckConstraint(
                condition=models.Q(("new_zone", models.F("old_zone")), _negated=True),
                name="routing_zone_change_differs",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencyzonechange",
            constraint=models.CheckConstraint(
                condition=models.Q(("reason", ""), _negated=True),
                name="routing_zone_change_reason",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencyzonechangeend",
            constraint=models.CheckConstraint(
                condition=models.Q(("outcome__in", ["APPLIED", "CANCELLED"])),
                name="routing_zone_change_end_outcome",
            ),
        ),
        migrations.RunSQL(FORWARD, REVERSE),
        # Last, so that on reverse it runs first and refuses before anything is undone.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
