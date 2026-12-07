"""Offboarding part C (SPEC 14.0.0 TEN-14; issue #335): warnings, the drop and backup deletion.

New append-only routing tables:
- routing_agency_offboarding_notice: each attempt to send a warning to one recipient, who is named
  by a keyed digest of the address only;
- routing_agency_offboarding_warning: a warning (30, 14, 7 or 1 days) has been sent, once;
- routing_agency_drop: the drop has begun; committed before the database is dropped, its instant
  is the drop instant;
- routing_agency_drop_confirmed: the database is gone and the removal marker uploaded; only the
  schema owner writes it (the runtime login has no privilege on it);
- routing_backup_deletion_receipt and routing_backup_deletion_check: the backup-deletion receipts
  (issue #336) and the 31-day check;
- routing_audit_undeliverable: an outbox copy that can no longer reach the dropped agency.

The routing_agency state trigger of migration 0015 is replaced. It now also lets an agency leave
OFFBOARDING for CLOSED, only once its latest offboarding has a confirmed drop and a DROPPED end,
and it refuses a return to the prior state once the drop has begun. A BEFORE INSERT trigger on
routing_agency_offboarding_end refuses a cancellation once the drop has begun, and a DROPPED end
without a confirmed drop. The runtime login may insert ends (to cancel) and change the state, but
cannot confirm a drop, so it can neither end an offboarding as DROPPED nor close the agency.

Reversing is refused while any drop record, warning, notice, receipt or undeliverable record
exists.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.accounts.fields import UUID_PATTERN
from tools.audit_enforcement import append_only_triggers

START = "routing_agency_offboarding"
END = "routing_agency_offboarding_end"
DROP = "routing_agency_drop"
CONFIRMED = "routing_agency_drop_confirmed"
UUID_COLUMNS = {
    "routing_agency_offboarding_notice": ("id", "offboarding_id"),
    "routing_agency_offboarding_warning": ("id", "offboarding_id", "operation_id"),
    DROP: ("id", "offboarding_id", "operation_id"),
    CONFIRMED: ("id", "drop_id"),
    "routing_backup_deletion_receipt": ("id", "drop_id", "receipt_id"),
    "routing_backup_deletion_check": ("id", "drop_id", "receipt_id"),
    "routing_audit_undeliverable": ("id", "outbox_id"),
}
STATE_TRIGGER = "cya_routing_agency_state_bu"
END_TRIGGER = "cya_routing_agency_offboarding_end_bi"

# The 0015 trigger, as it was, for reversing.
OLD_STATE_TRIGGER_SQL = f"""CREATE TRIGGER `{STATE_TRIGGER}` BEFORE UPDATE ON `routing_agency`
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

# Leaving OFFBOARDING: for CLOSED once the latest offboarding was dropped, otherwise for its prior
# state once it was cancelled (which the end trigger allows only before the drop began).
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
    IF OLD.state = 'OFFBOARDING' AND NEW.state = 'CLOSED' AND NOT EXISTS (
      SELECT 1 FROM `{START}` o JOIN `{END}` e ON e.offboarding_id = o.id
        JOIN `{DROP}` d ON d.offboarding_id = o.id JOIN `{CONFIRMED}` c ON c.drop_id = d.id
      WHERE o.agency_id = NEW.id AND e.outcome = 'DROPPED'
        AND NOT EXISTS (
          SELECT 1 FROM `{START}` l WHERE l.agency_id = NEW.id
            AND (l.started_at > o.started_at OR (l.started_at = o.started_at AND l.id > o.id))
        )
    ) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'closing an offboarding agency needs its drop';
    END IF;
    IF OLD.state = 'OFFBOARDING' AND NEW.state <> 'CLOSED' AND NOT EXISTS (
      SELECT 1 FROM `{START}` o JOIN `{END}` e ON e.offboarding_id = o.id
      WHERE o.agency_id = NEW.id AND e.outcome = 'CANCELLED'
        AND BINARY o.prior_state = BINARY NEW.state
        AND NOT EXISTS (
          SELECT 1 FROM `{START}` l WHERE l.agency_id = NEW.id
            AND (l.started_at > o.started_at OR (l.started_at = o.started_at AND l.id > o.id))
        )
        AND NOT EXISTS (SELECT 1 FROM `{DROP}` d WHERE d.offboarding_id = o.id)
        AND NOT EXISTS (
          SELECT 1 FROM `{START}` p WHERE p.agency_id = NEW.id
            AND NOT EXISTS (SELECT 1 FROM `{END}` q WHERE q.offboarding_id = p.id)
        )
    ) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'leaving offboarding needs a cancellation record';
    END IF;
  END IF;
END"""

END_TRIGGER_SQL = f"""CREATE TRIGGER `{END_TRIGGER}` BEFORE INSERT ON `{END}`
FOR EACH ROW
BEGIN
  IF NEW.outcome = 'CANCELLED' AND EXISTS (
    SELECT 1 FROM `{DROP}` d WHERE d.offboarding_id = NEW.offboarding_id
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the drop has begun; offboarding cannot be cancelled';
  END IF;
  IF NEW.outcome = 'DROPPED' AND NOT EXISTS (
    SELECT 1 FROM `{DROP}` d JOIN `{CONFIRMED}` c ON c.drop_id = d.id
    WHERE d.offboarding_id = NEW.offboarding_id
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a drop end needs its confirmed drop';
  END IF;
END"""


def _uuid_check(table, column):
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{table}_{column}_uuid` "
        f"CHECK (BINARY `{column}` REGEXP '{UUID_PATTERN}')"
    )


FORWARD = [
    *(_uuid_check(table, column) for table, columns in UUID_COLUMNS.items() for column in columns),
    *(sql for table in UUID_COLUMNS for sql in append_only_triggers(table)),
    f"DROP TRIGGER `{STATE_TRIGGER}`",
    STATE_TRIGGER_SQL,
    END_TRIGGER_SQL,
]
REVERSE = [
    f"DROP TRIGGER `{END_TRIGGER}`",
    f"DROP TRIGGER `{STATE_TRIGGER}`",
    OLD_STATE_TRIGGER_SQL,
    *(
        f"DROP TRIGGER `cya_{table}_{suffix}`"
        for table in reversed(list(UUID_COLUMNS))
        for suffix in ("bd", "bu")
    ),
    *(
        f"ALTER TABLE `{table}` DROP CONSTRAINT `cya_{table}_{column}_uuid`"
        for table in reversed(list(UUID_COLUMNS))
        for column in reversed(UUID_COLUMNS[table])
    ),
]


def refuse_reverse_with_rows(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for table in UUID_COLUMNS:
            cursor.execute(f"SELECT COUNT(*) FROM `{table}`")
            if cursor.fetchone()[0]:
                raise RuntimeError("cannot reverse while offboarding drop records exist")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0016_agency_user_actor"),
    ]

    operations = [
        migrations.CreateModel(
            name="AgencyDrop",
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
                ("database_name", models.CharField(db_collation="ascii_bin", max_length=64)),
                ("dropped_at", models.DateTimeField()),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
                (
                    "offboarding",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="drop",
                        to="cya_routing.agencyoffboarding",
                    ),
                ),
            ],
            options={
                "db_table": "routing_agency_drop",
            },
        ),
        migrations.CreateModel(
            name="AgencyDropConfirmed",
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
                ("confirmed_at", models.DateTimeField()),
                (
                    "drop",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="confirmed",
                        to="cya_routing.agencydrop",
                    ),
                ),
            ],
            options={
                "db_table": "routing_agency_drop_confirmed",
            },
        ),
        migrations.CreateModel(
            name="AgencyOffboardingNotice",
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
                ("days", models.PositiveSmallIntegerField()),
                (
                    "recipient_kind",
                    models.CharField(
                        choices=[
                            ("AGENCY_ADMIN", "Agency Administrator"),
                            ("SYSTEM_ADMIN", "System administrator"),
                        ],
                        max_length=12,
                    ),
                ),
                ("recipient_digest", models.CharField(db_collation="ascii_bin", max_length=64)),
                ("outcome", models.CharField(max_length=16)),
                ("attempted_at", models.DateTimeField()),
                (
                    "offboarding",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.agencyoffboarding",
                    ),
                ),
            ],
            options={
                "db_table": "routing_agency_offboarding_notice",
            },
        ),
        migrations.CreateModel(
            name="AgencyOffboardingWarning",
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
                ("days", models.PositiveSmallIntegerField()),
                ("sent_at", models.DateTimeField()),
                ("recipients", models.PositiveIntegerField()),
                ("refused", models.PositiveIntegerField(default=0)),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
                (
                    "offboarding",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.agencyoffboarding",
                    ),
                ),
            ],
            options={
                "db_table": "routing_agency_offboarding_warning",
            },
        ),
        migrations.CreateModel(
            name="BackupDeletionReceipt",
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
                    "receipt_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
                ("complete", models.BooleanField()),
                ("deleted", models.PositiveIntegerField()),
                ("finished_at", models.DateTimeField()),
                ("document", models.JSONField()),
                ("digest", models.CharField(db_collation="ascii_bin", max_length=64)),
                ("recorded_at", models.DateTimeField()),
                (
                    "drop",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.agencydrop",
                    ),
                ),
            ],
            options={
                "db_table": "routing_backup_deletion_receipt",
            },
        ),
        migrations.CreateModel(
            name="BackupDeletionCheck",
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
                ("checked_at", models.DateTimeField()),
                ("late", models.BooleanField(default=False)),
                (
                    "drop",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="backup_check",
                        to="cya_routing.agencydrop",
                    ),
                ),
                (
                    "receipt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.backupdeletionreceipt",
                    ),
                ),
            ],
            options={
                "db_table": "routing_backup_deletion_check",
            },
        ),
        migrations.CreateModel(
            name="RoutingAuditUndeliverable",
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
                ("recorded_at", models.DateTimeField()),
                (
                    "outbox",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="undeliverable",
                        to="cya_routing.routingauditoutbox",
                    ),
                ),
            ],
            options={
                "db_table": "routing_audit_undeliverable",
            },
        ),
        migrations.AddConstraint(
            model_name="agencydrop",
            constraint=models.CheckConstraint(
                condition=models.Q(("database_name__regex", "^cyaa[0-9a-f]{32}$")),
                name="routing_drop_database_name",
            ),
        ),
        migrations.AddIndex(
            model_name="agencyoffboardingnotice",
            index=models.Index(fields=["offboarding", "days"], name="routing_offboarding_notice"),
        ),
        migrations.AddConstraint(
            model_name="agencyoffboardingnotice",
            constraint=models.CheckConstraint(
                condition=models.Q(("days__in", [30, 14, 7, 1])), name="routing_notice_days"
            ),
        ),
        migrations.AddConstraint(
            model_name="agencyoffboardingnotice",
            constraint=models.CheckConstraint(
                condition=models.Q(("recipient_kind__in", ["AGENCY_ADMIN", "SYSTEM_ADMIN"])),
                name="routing_notice_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencyoffboardingnotice",
            constraint=models.CheckConstraint(
                condition=models.Q(("recipient_digest__regex", "^[0-9a-f]{64}$")),
                name="routing_notice_digest",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencyoffboardingwarning",
            constraint=models.UniqueConstraint(
                fields=("offboarding", "days"), name="routing_warning_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="agencyoffboardingwarning",
            constraint=models.CheckConstraint(
                condition=models.Q(("days__in", [30, 14, 7, 1])), name="routing_warning_days"
            ),
        ),
        migrations.RunSQL(FORWARD, REVERSE),
        # Last, so that on reverse it runs first and refuses before anything is undone.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
