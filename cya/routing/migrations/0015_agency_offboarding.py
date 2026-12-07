"""Agency offboarding (SPEC 14.0.0 TEN-14; issue #335, part A). Routing only.

routing_agency gains the OFFBOARDING state (the column grows to 12 characters for it).
routing_agency_offboarding records each start of an offboarding period and
routing_agency_offboarding_end how it ended (cancelled, or the database dropped). Both are
append-only like the other routing audit tables: BEFORE UPDATE and BEFORE DELETE triggers refuse
every change, and verify_audit_schema checks them.

The runtime login gets no privilege to change routing_agency: a system administrator starts and
cancels offboarding in the console by inserting these records, and AFTER INSERT triggers (which
run with the schema owner's privileges, as their definer) move the agency's state: a start to
OFFBOARDING, a cancellation back to the start's prior state. Each refuses its record unless the
routing audit event of the same operation id (with its outbox copy for the agency) is already
there, naming this record and an active system administrator: the service records the event and
its outbox copy first (cya.routing.audit.record_change), so a record inserted any other way changes
nothing. Every other state change (active,
suspended, closed) stays an operator command in the schema-owner role. A BEFORE UPDATE trigger on
routing_agency keeps every state change consistent with those records, whoever makes it:
- a CLOSED agency's state never changes;
- an agency enters OFFBOARDING only while an offboarding record of it is open (has no end) and
  names its current state as the prior state;
- an agency leaves OFFBOARDING only for the prior state of its latest offboarding (by started_at,
  then id, as the service orders them), once that offboarding is CANCELLED and none is open. Leaving it for CLOSED (the drop, part C) is refused
  until a later migration allows it.

Reversing is refused while any offboarding record exists or any agency is OFFBOARDING.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.accounts.fields import UUID_PATTERN
from tools.audit_enforcement import append_only_triggers

START = "routing_agency_offboarding"
END = "routing_agency_offboarding_end"
UUID_COLUMNS = {
    START: ("id", "agency_id", "administrator_id", "operation_id"),
    END: ("id", "offboarding_id", "administrator_id", "operation_id"),
}
STATE_TRIGGER = "cya_routing_agency_state_bu"
START_TRIGGER = "cya_routing_agency_offboarding_ai"
CANCEL_TRIGGER = "cya_routing_agency_offboarding_end_ai"
# One statement per trigger; MariaDB takes a BEGIN ... END body through the driver as it is.
STATE_TRIGGER_SQL = f"""CREATE TRIGGER `{STATE_TRIGGER}` BEFORE UPDATE ON `routing_agency`
FOR EACH ROW
BEGIN
  IF NOT (BINARY OLD.state <=> BINARY NEW.state) THEN
    IF OLD.state = 'CLOSED' THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a closed agency state is final';
    END IF;
    IF NEW.state = 'OFFBOARDING' AND NOT EXISTS (
      SELECT 1 FROM `{START}` o
      WHERE o.agency_id = NEW.id AND BINARY o.prior_state = BINARY OLD.state
        AND NOT EXISTS (SELECT 1 FROM `{END}` e WHERE e.offboarding_id = o.id)
    ) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'offboarding needs an open offboarding record';
    END IF;
    IF OLD.state = 'OFFBOARDING' AND NOT EXISTS (
      SELECT 1 FROM `{START}` o JOIN `{END}` e ON e.offboarding_id = o.id
      WHERE o.agency_id = NEW.id AND e.outcome = 'CANCELLED'
        AND BINARY o.prior_state = BINARY NEW.state
        AND NOT EXISTS (
          SELECT 1 FROM `{START}` l WHERE l.agency_id = NEW.id
            AND (l.started_at > o.started_at OR (l.started_at = o.started_at AND l.id > o.id))
        )
        AND NOT EXISTS (
          SELECT 1 FROM `{START}` p WHERE p.agency_id = NEW.id
            AND NOT EXISTS (SELECT 1 FROM `{END}` q WHERE q.offboarding_id = p.id)
        )
    ) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'leaving offboarding needs a cancellation record';
    END IF;
  END IF;
END"""


# The routing audit event of a system administrator's offboarding action, with its outbox copy.
def _audited(action, target_id, agency_id):
    return f"""EXISTS (
      SELECT 1 FROM `routing_audit_event` e
        JOIN `routing_audit_outbox` x ON x.event_id = e.id AND x.agency_id = e.agency_id
        JOIN `routing_system_administrator` s ON s.id = e.actor_id
      WHERE e.operation_id = NEW.operation_id AND e.action = '{action}'
        AND e.outcome = 'SUCCEEDED' AND e.actor_kind = 'SYSTEM_ADMIN'
        AND e.actor_id = NEW.administrator_id AND s.active
        AND e.target_type = 'agency_offboarding' AND e.target_id = {target_id}
        AND e.agency_id = {agency_id}
    )"""


# A start moves the agency to OFFBOARDING; the state trigger checks it names the current state.
START_TRIGGER_SQL = f"""CREATE TRIGGER `{START_TRIGGER}` AFTER INSERT ON `{START}`
FOR EACH ROW
BEGIN
  IF NOT {_audited("AGENCY_OFFBOARDING_START", "NEW.id", "NEW.agency_id")} THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an offboarding start needs its audit event';
  END IF;
  UPDATE `routing_agency` SET state = 'OFFBOARDING' WHERE id = NEW.agency_id;
END"""

# A cancellation returns the agency to the start's prior state; the state trigger checks it. The
# drop's DROPPED end (part C) is the schema owner's, which closes the agency itself.
CANCEL_TRIGGER_SQL = f"""CREATE TRIGGER `{CANCEL_TRIGGER}` AFTER INSERT ON `{END}`
FOR EACH ROW
BEGIN
  IF NEW.outcome = 'CANCELLED' THEN
    IF NOT {
    _audited(
        "AGENCY_OFFBOARDING_CANCEL",
        "NEW.offboarding_id",
        f"(SELECT o.agency_id FROM `{START}` o WHERE o.id = NEW.offboarding_id)",
    )
} THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an offboarding cancellation needs its audit event';
    END IF;
    UPDATE `routing_agency` a JOIN `{START}` o ON o.agency_id = a.id
    SET a.state = o.prior_state
    WHERE o.id = NEW.offboarding_id;
  END IF;
END"""


def _uuid_check(table, column):
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{table}_{column}_uuid` "
        f"CHECK (BINARY `{column}` REGEXP '{UUID_PATTERN}')"
    )


FORWARD = [
    *(_uuid_check(table, column) for table, columns in UUID_COLUMNS.items() for column in columns),
    *append_only_triggers(START),
    *append_only_triggers(END),
    STATE_TRIGGER_SQL,
    START_TRIGGER_SQL,
    CANCEL_TRIGGER_SQL,
]
REVERSE = [
    f"DROP TRIGGER `{CANCEL_TRIGGER}`",
    f"DROP TRIGGER `{START_TRIGGER}`",
    f"DROP TRIGGER `{STATE_TRIGGER}`",
    *(f"DROP TRIGGER `cya_{table}_{suffix}`" for table in (END, START) for suffix in ("bd", "bu")),
    *(
        f"ALTER TABLE `{table}` DROP CONSTRAINT `cya_{table}_{column}_uuid`"
        for table in (END, START)
        for column in reversed(UUID_COLUMNS[table])
    ),
]


def refuse_reverse_with_rows(apps, schema_editor):
    queries = (
        f"SELECT COUNT(*) FROM `{START}`",
        "SELECT COUNT(*) FROM `routing_agency` WHERE state = 'OFFBOARDING'",
    )
    with schema_editor.connection.cursor() as cursor:
        for query in queries:
            cursor.execute(query)
            if cursor.fetchone()[0]:
                raise RuntimeError("cannot reverse while agency offboarding records exist")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0014_order_routing_audit_outbox"),
    ]

    operations = [
        migrations.CreateModel(
            name="AgencyOffboarding",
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
                ("prior_state", models.CharField(max_length=12)),
                ("reason", models.CharField(max_length=500)),
                ("started_at", models.DateTimeField()),
                ("drop_due_at", models.DateTimeField()),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
            ],
            options={
                "db_table": "routing_agency_offboarding",
            },
        ),
        migrations.CreateModel(
            name="AgencyOffboardingEnd",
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
                        choices=[("CANCELLED", "Cancelled"), ("DROPPED", "Database dropped")],
                        max_length=9,
                    ),
                ),
                ("reason", models.CharField(blank=True, default="", max_length=500)),
                ("ended_at", models.DateTimeField()),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
            ],
            options={
                "db_table": "routing_agency_offboarding_end",
            },
        ),
        migrations.RemoveConstraint(
            model_name="agency",
            name="routing_agency_state",
        ),
        migrations.AlterField(
            model_name="agency",
            name="state",
            field=models.CharField(
                choices=[
                    ("ACTIVE", "Active"),
                    ("SUSPENDED", "Suspended"),
                    ("OFFBOARDING", "Offboarding"),
                    ("CLOSED", "Closed"),
                ],
                default="ACTIVE",
                max_length=12,
            ),
        ),
        migrations.AddConstraint(
            model_name="agency",
            constraint=models.CheckConstraint(
                condition=models.Q(("state__in", ["ACTIVE", "SUSPENDED", "OFFBOARDING", "CLOSED"])),
                name="routing_agency_state",
            ),
        ),
        migrations.AddField(
            model_name="agencyoffboarding",
            name="administrator",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_routing.systemadministrator",
            ),
        ),
        migrations.AddField(
            model_name="agencyoffboarding",
            name="agency",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_routing.agency",
            ),
        ),
        migrations.AddField(
            model_name="agencyoffboardingend",
            name="administrator",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_routing.systemadministrator",
            ),
        ),
        migrations.AddField(
            model_name="agencyoffboardingend",
            name="offboarding",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="end",
                to="cya_routing.agencyoffboarding",
            ),
        ),
        migrations.AddIndex(
            model_name="agencyoffboarding",
            index=models.Index(fields=["agency", "started_at"], name="routing_offboarding_agency"),
        ),
        migrations.AddIndex(
            model_name="agencyoffboarding",
            index=models.Index(fields=["drop_due_at"], name="routing_offboarding_due"),
        ),
        migrations.AddConstraint(
            model_name="agencyoffboarding",
            constraint=models.CheckConstraint(
                condition=models.Q(("prior_state__in", ["ACTIVE", "SUSPENDED"])),
                name="routing_offboarding_prior_state",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencyoffboarding",
            constraint=models.CheckConstraint(
                condition=models.Q(("drop_due_at__gt", models.F("started_at"))),
                name="routing_offboarding_due_after_start",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencyoffboardingend",
            constraint=models.CheckConstraint(
                condition=models.Q(("outcome__in", ["CANCELLED", "DROPPED"])),
                name="routing_offboarding_end_outcome",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencyoffboardingend",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("administrator__isnull", False), ("outcome", "CANCELLED")),
                    models.Q(("administrator__isnull", True), ("outcome", "DROPPED")),
                    _connector="OR",
                ),
                name="routing_offboarding_end_actor",
            ),
        ),
        migrations.RunSQL(FORWARD, REVERSE),
        # Last, so that on reverse it runs first and refuses before anything is undone.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
