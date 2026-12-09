"""Provisioning requests (SPEC 15.0.0 TEN-10; issue #478).

routing_provisioning_request holds a system administrator's request for a new agency and where it
stands. Its BEFORE UPDATE trigger keeps every column but the state, its time and its reason fixed
(the runtime host is set once, when a run starts), and allows only the transitions TEN-10
describes; its BEFORE DELETE trigger refuses any delete. The routing runtime login gains SELECT,
INSERT and UPDATE on it, to submit, cancel and retry a request; the provisioning job, which runs
requests, is the schema owner.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

# Only the state, its time and its reason change, and only along these transitions; a request is
# never deleted (SPEC 15.0.0 TEN-10). One statement per trigger; MariaDB takes a BEGIN ... END
# body through the driver as it is.
TABLE = "routing_provisioning_request"
TRANSITIONS = (
    ("QUEUED", "RUNNING"),
    ("QUEUED", "CANCELLED"),
    ("RUNNING", "DONE"),
    ("RUNNING", "REFUSED"),
    ("RUNNING", "FAILED"),
    ("RUNNING", "NEEDS_OPERATOR"),
    ("FAILED", "QUEUED"),
    ("NEEDS_OPERATOR", "FAILED"),
)
FIXED = (
    "id",
    "operation_id",
    "agency_id",
    "name",
    "time_zone",
    "admin_email",
    "synthetic",
    "requested_by_id",
    "requested_at",
)
UPDATE_TRIGGER = "cya_routing_provisioning_request_bu"
DELETE_TRIGGER = "cya_routing_provisioning_request_bd"
_fixed = " OR ".join(f"NOT (BINARY OLD.`{c}` <=> BINARY NEW.`{c}`)" for c in FIXED)
_allowed = " OR ".join(f"(OLD.state = '{old}' AND NEW.state = '{new}')" for old, new in TRANSITIONS)
UPDATE_TRIGGER_SQL = f"""CREATE TRIGGER `{UPDATE_TRIGGER}` BEFORE UPDATE ON `{TABLE}`
FOR EACH ROW
BEGIN
  IF {_fixed} THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request is fixed once made';
  END IF;
  IF NOT ({_allowed}) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'not an allowed provisioning request transition';
  END IF;
  IF NOT (BINARY OLD.runtime_host <=> BINARY NEW.runtime_host)
     AND NOT (OLD.state = 'QUEUED' AND NEW.state = 'RUNNING') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the runtime host is set only when a run starts';
  END IF;
END"""
DELETE_TRIGGER_SQL = (
    f"CREATE TRIGGER `{DELETE_TRIGGER}` BEFORE DELETE ON `{TABLE}` FOR EACH ROW "
    "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request is never deleted'"
)


def refuse_reverse_with_requests(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*) FROM `{TABLE}`")
        (count,) = cursor.fetchone()
    if count:
        raise RuntimeError(
            "provisioning requests exist; reversing would lose their record (SPEC TEN-10)"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0018_agency_station_zone"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProvisioningRequest",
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
                (
                    "agency_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
                ("name", models.CharField(max_length=200)),
                ("time_zone", models.CharField(max_length=64)),
                ("admin_email", models.EmailField(max_length=254)),
                ("synthetic", models.BooleanField()),
                ("requested_at", models.DateTimeField()),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("QUEUED", "Queued"),
                            ("RUNNING", "Running"),
                            ("DONE", "Done"),
                            ("REFUSED", "Refused"),
                            ("FAILED", "Failed"),
                            ("NEEDS_OPERATOR", "Needs operator"),
                            ("CANCELLED", "Cancelled"),
                        ],
                        max_length=16,
                    ),
                ),
                ("state_changed_at", models.DateTimeField()),
                ("reason", models.CharField(blank=True, default="", max_length=200)),
                ("runtime_host", models.CharField(blank=True, default="", max_length=255)),
                (
                    "requested_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.systemadministrator",
                    ),
                ),
            ],
            options={
                "db_table": "routing_provisioning_request",
                "indexes": [
                    models.Index(fields=["state", "requested_at"], name="routing_prov_state")
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "state__in",
                                [
                                    "QUEUED",
                                    "RUNNING",
                                    "DONE",
                                    "REFUSED",
                                    "FAILED",
                                    "NEEDS_OPERATOR",
                                    "CANCELLED",
                                ],
                            )
                        ),
                        name="routing_prov_state_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "id__regex",
                                "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                            ),
                            (
                                "operation_id__regex",
                                "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                            ),
                            (
                                "agency_id__regex",
                                "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                            ),
                        ),
                        name="routing_prov_ids_uuid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("state", "RUNNING"), _negated=True),
                            models.Q(("runtime_host", ""), _negated=True),
                            _connector="OR",
                        ),
                        name="routing_prov_running_host",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            [UPDATE_TRIGGER_SQL, DELETE_TRIGGER_SQL],
            [f"DROP TRIGGER `{DELETE_TRIGGER}`", f"DROP TRIGGER `{UPDATE_TRIGGER}`"],
        ),
        # Last, so that a reverse refuses before it removes anything (it runs first in reverse).
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_requests),
    ]
