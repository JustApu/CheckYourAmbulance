"""Provisioning requests (SPEC 15.0.0 TEN-10; issue #478).

routing_provisioning_request holds a system administrator's request for a new agency and where it
stands. Its BEFORE UPDATE trigger keeps every column but the state, its time, its reason and
the operation id of its latest change fixed (the runtime host is set once, when a run starts),
and allows only the transitions TEN-10 describes; its BEFORE DELETE trigger refuses any delete.
The routing runtime login gains SELECT, INSERT and UPDATE on it, to submit, cancel and retry a
request; the provisioning job, which runs requests, is the schema owner.

Like the offboarding records (cya_routing 0015), a row is written only with its routing audit
event (Codex, PR #499): the services record the event first (cya.routing.audit.record_change),
then write the row in the same transaction, and the triggers refuse a row whose event is not
there. A new request needs the SUCCEEDED PROVISIONING_REQUEST_SUBMIT event of its operation id,
naming it and the active system administrator who requested it, and starts Queued. Each change of
state carries a new change_operation_id, whose event must name the request, the action and actor
kind of that transition (cancel and retry: an active system administrator; the job's start and
finish: an operator command, with the new state as its outcome), and be recorded no earlier than
the request's previous change, so an old event never authorizes a second change. A row written
any other way is refused, so the runtime login cannot queue or move a request around the
services.

The runtime login can still write routing audit events, so that evidence alone cannot tell a
forged request from a real one (Codex, PR #499). SPEC 15.3.0 therefore adds an operator's
approval: routing_provisioning_approval, written only by the schema owner with its routing audit
event (`manage.py approve_provisioning_request`), and read-only to the runtime login. The BEFORE
UPDATE trigger refuses Queued to Running without one, so the job never runs a request an operator
has not approved. An approval is append-only, and is recorded only for a queued request.

For the same reason the job's own transitions (start, its outcomes, and the operator's cleanup
marking Failed) need routing_provisioning_job_change, which the job writes in the schema-owner
role with each change, under the change's operation id (Codex, PR #499 review 6255396771). The
runtime login holds no privilege on it, so a forged operator event and a raw UPDATE never move a
request as the job would.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from tools.audit_enforcement import append_only_triggers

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
INSERT_TRIGGER = "cya_routing_provisioning_request_bi"
UPDATE_TRIGGER = "cya_routing_provisioning_request_bu"
DELETE_TRIGGER = "cya_routing_provisioning_request_bd"
APPROVAL_TABLE = "routing_provisioning_approval"
APPROVAL_INSERT_TRIGGER = "cya_routing_provisioning_approval_bi"
JOB_CHANGE_TABLE = "routing_provisioning_job_change"
JOB_CHANGE_INSERT_TRIGGER = "cya_routing_provisioning_job_change_bi"
# Each transition's audit event: its action, its actor kind, and its outcome (None: SUCCEEDED).
ADMIN_CHANGES = {
    ("QUEUED", "CANCELLED"): "PROVISIONING_REQUEST_CANCEL",
    ("FAILED", "QUEUED"): "PROVISIONING_REQUEST_RETRY",
}
# The job's own transitions (an operator command): only these; a cancel or retry is never one
# (Codex, PR #499).
JOB_CHANGES = {
    ("QUEUED", "RUNNING"): "PROVISIONING_REQUEST_START",
    ("RUNNING", "DONE"): "PROVISIONING_REQUEST_FINISH",
    ("RUNNING", "REFUSED"): "PROVISIONING_REQUEST_FINISH",
    ("RUNNING", "FAILED"): "PROVISIONING_REQUEST_FINISH",
    ("RUNNING", "NEEDS_OPERATOR"): "PROVISIONING_REQUEST_FINISH",
    ("NEEDS_OPERATOR", "FAILED"): "PROVISIONING_REQUEST_FINISH",
}


def _event(operation_id, where):
    return f"""EXISTS (
      SELECT 1 FROM `routing_audit_event` e
      WHERE e.operation_id = {operation_id}
        AND e.target_type = 'provisioning_request' AND e.target_id = NEW.id
        AND e.agency_id IS NULL AND {where}
    )"""


def _by_active_admin(actor_id):
    return (
        "e.actor_kind = 'SYSTEM_ADMIN' AND e.actor_id = "
        f"{actor_id} AND EXISTS (SELECT 1 FROM `routing_system_administrator` s "
        "WHERE s.id = e.actor_id AND s.active)"
    )


_submitted = _event(
    "NEW.operation_id",
    "e.action = 'PROVISIONING_REQUEST_SUBMIT' AND e.outcome = 'SUCCEEDED' AND "
    + _by_active_admin("NEW.requested_by_id"),
)
INSERT_TRIGGER_SQL = f"""CREATE TRIGGER `{INSERT_TRIGGER}` BEFORE INSERT ON `{TABLE}`
FOR EACH ROW
BEGIN
  IF NOT (NEW.state = 'QUEUED' AND NEW.runtime_host = '' AND NEW.reason = ''
          AND BINARY NEW.change_operation_id = BINARY NEW.operation_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request starts queued';
  END IF;
  IF NOT {_submitted} THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request needs its audit event';
  END IF;
END"""
_admin_change = " OR ".join(
    f"(OLD.state = '{old}' AND NEW.state = '{new}' AND e.action = '{action}' "
    "AND e.outcome = 'SUCCEEDED')"
    for (old, new), action in ADMIN_CHANGES.items()
)
# A job transition also needs the job's own record of it, which only the schema owner writes.
_job_change = (
    "(e.actor_kind = 'OPERATOR' AND e.outcome = NEW.state AND ("
    + " OR ".join(
        f"(OLD.state = '{old}' AND NEW.state = '{new}' AND e.action = '{action}')"
        for (old, new), action in JOB_CHANGES.items()
    )
    + f") AND EXISTS (SELECT 1 FROM `{JOB_CHANGE_TABLE}` j "
    "WHERE j.operation_id = NEW.change_operation_id AND j.request_id = NEW.id))"
)
_changed = _event(
    "NEW.change_operation_id",
    f"e.recorded_at >= OLD.state_changed_at AND (({_admin_change}) AND "
    f"{_by_active_admin('e.actor_id')} OR {_job_change})",
)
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
  IF OLD.state = 'QUEUED' AND NEW.state = 'RUNNING' AND NOT EXISTS (
      SELECT 1 FROM `{APPROVAL_TABLE}` a WHERE a.request_id = NEW.id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request runs only once approved';
  END IF;
  IF NOT (BINARY OLD.runtime_host <=> BINARY NEW.runtime_host)
     AND NOT (OLD.state = 'QUEUED' AND NEW.state = 'RUNNING') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the runtime host is set only when a run starts';
  END IF;
  IF BINARY OLD.change_operation_id = BINARY NEW.change_operation_id OR NOT {_changed} THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request change needs its audit event';
  END IF;
END"""
DELETE_TRIGGER_SQL = (
    f"CREATE TRIGGER `{DELETE_TRIGGER}` BEFORE DELETE ON `{TABLE}` FOR EACH ROW "
    "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request is never deleted'"
)

# An operator's approval (SPEC 15.3.0): only of a queued request, and only with its own routing
# audit event, recorded by an operator command. The runtime login cannot insert one at all.
APPROVAL_INSERT_TRIGGER_SQL = f"""CREATE TRIGGER `{APPROVAL_INSERT_TRIGGER}` BEFORE INSERT
ON `{APPROVAL_TABLE}` FOR EACH ROW
BEGIN
  IF NOT EXISTS (SELECT 1 FROM `{TABLE}` r WHERE r.id = NEW.request_id AND r.state = 'QUEUED') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a queued provisioning request is approved';
  END IF;
  IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
      WHERE e.operation_id = NEW.operation_id
        AND e.target_type = 'provisioning_request' AND e.target_id = NEW.request_id
        AND e.agency_id IS NULL AND e.action = 'PROVISIONING_REQUEST_APPROVE'
        AND e.outcome = 'SUCCEEDED' AND e.actor_kind = 'OPERATOR') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning approval needs its audit event';
  END IF;
END"""
APPROVAL_APPEND_ONLY_SQL = append_only_triggers(APPROVAL_TABLE)
# The job's record of a change it makes: only with that change's operator event.
JOB_CHANGE_INSERT_TRIGGER_SQL = f"""CREATE TRIGGER `{JOB_CHANGE_INSERT_TRIGGER}` BEFORE INSERT
ON `{JOB_CHANGE_TABLE}` FOR EACH ROW
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
      WHERE e.operation_id = NEW.operation_id
        AND e.target_type = 'provisioning_request' AND e.target_id = NEW.request_id
        AND e.agency_id IS NULL AND e.actor_kind = 'OPERATOR'
        AND e.action IN ('PROVISIONING_REQUEST_START', 'PROVISIONING_REQUEST_FINISH')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning job change needs its audit event';
  END IF;
END"""
JOB_CHANGE_APPEND_ONLY_SQL = append_only_triggers(JOB_CHANGE_TABLE)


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
                    "change_operation_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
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
                            (
                                "change_operation_id__regex",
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
        migrations.CreateModel(
            name="ProvisioningApproval",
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
                ("approved_at", models.DateTimeField()),
                (
                    "request",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="approval",
                        to="cya_routing.provisioningrequest",
                    ),
                ),
            ],
            options={
                "db_table": "routing_provisioning_approval",
                "constraints": [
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
                        ),
                        name="routing_prov_approval_ids_uuid",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ProvisioningJobChange",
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
                ("recorded_at", models.DateTimeField()),
                (
                    "request",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.provisioningrequest",
                    ),
                ),
            ],
            options={
                "db_table": "routing_provisioning_job_change",
                "constraints": [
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
                        ),
                        name="routing_prov_job_change_ids_uuid",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            [
                INSERT_TRIGGER_SQL,
                UPDATE_TRIGGER_SQL,
                DELETE_TRIGGER_SQL,
                APPROVAL_INSERT_TRIGGER_SQL,
                *APPROVAL_APPEND_ONLY_SQL,
                JOB_CHANGE_INSERT_TRIGGER_SQL,
                *JOB_CHANGE_APPEND_ONLY_SQL,
            ],
            [
                f"DROP TRIGGER `cya_{JOB_CHANGE_TABLE}_bd`",
                f"DROP TRIGGER `cya_{JOB_CHANGE_TABLE}_bu`",
                f"DROP TRIGGER `{JOB_CHANGE_INSERT_TRIGGER}`",
                f"DROP TRIGGER `cya_{APPROVAL_TABLE}_bd`",
                f"DROP TRIGGER `cya_{APPROVAL_TABLE}_bu`",
                f"DROP TRIGGER `{APPROVAL_INSERT_TRIGGER}`",
                f"DROP TRIGGER `{DELETE_TRIGGER}`",
                f"DROP TRIGGER `{UPDATE_TRIGGER}`",
                f"DROP TRIGGER `{INSERT_TRIGGER}`",
            ],
        ),
        # Last, so that a reverse refuses before it removes anything (it runs first in reverse).
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_requests),
    ]
