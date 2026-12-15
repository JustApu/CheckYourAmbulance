"""Scheduled Ambulance expiration warning notices (SPEC 18.0.0 AEX-4, NOT-6; issue #609).

A seal coming close to its expiration has no event of its own, so a bounded daily job reads the
current warnings (cya.seals.expiry) and sends **one notice per seal, marked expiration and
interval**: a seal crossing into 30 days and later into 7 days gets one notice each. Each
notice is a worker command (service worker.expiration_warning, command
EXPIRATION_WARNING_NOTICE, job key ["<seal event id>","<expiration>","<days>"]) whose operation id
is derived from the key, so a repeat or a second worker replays without writing. A reseal is a
new seal event, so its warnings start again.

Recipients follow §13 (event vehicle.expiration_warning in
cya/notifications/default_recipients.json): by default the vehicle's current crew and the
Supervisors; Administrators can be switched on. The seal's items are not notified one by one:
the seal's marked date is the earliest of them, and Home lists each item.

With not_before (the instant the agency subscribed to Ambulance checks again), an interval the
seal entered before that instant gets no notice: nothing for the time the module was off (TEN-7).
A seal enters an interval at the later of the interval's start (station midnight of its first
day) and the instant the seal was recorded, so a seal made after the module came back gets every
notice, and an interval that began earlier the same day does not. Home still shows the warning.

A cabinet seal's marked date includes its nested kit seals' (SEAL-8, CAB-6), so one expiring
item inside a sealed kit in a sealed cabinet gives a notice for each seal: both seals need a
reseal by that date.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db import DatabaseError
from django.utils import timezone

from cya.accounts.models import Organization
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, CommandDenied, Plan, run_command
from cya.core.models import CommandReceipt
from cya.notifications.recipients import notify
from cya.seals.expiry import warnings
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
SERVICE = "worker.expiration_warning"
COMMAND = "EXPIRATION_WARNING_NOTICE"
EVENT = "vehicle.expiration_warning"
SOURCE = "vehicle_expiration_warning"


@dataclass
class ExpiryNoticeReport:
    notified: int = 0
    already: int = 0
    skipped: int = 0
    errors: int = 0
    notices: list = field(default_factory=list)


def _key(entry):
    return json.dumps(
        [entry["seal_id"], entry["expires_on"].isoformat(), str(entry["interval"])],
        separators=(",", ":"),
    )


def _operation(organization_id, key):
    return str(worker_operation_id(str(organization_id), SERVICE, COMMAND, key))


def _notify_one(organization_id, entry):
    key = _key(entry)
    correlation = str(uuid4())
    values = {
        "vehicle_id": entry["vehicle_id"],
        "seal_id": entry["seal_id"],
        "subject_kind": entry["subject_kind"],
        "subject_id": entry["subject_id"],
        "expires_on": entry["expires_on"].isoformat(),
        "interval_days": entry["interval"],
    }

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=SERVICE, job_key=key)

    def prepare(actor):
        def apply(receipt, current):
            notify(
                receipt,
                event_type=EVENT,
                source_event_type=SOURCE,
                source_event_id=receipt.pk,
                deep_link=f"/inspection/vehicles/{entry['vehicle_id']}/seals/",
                payload=values,
                crew_vehicle_id=entry["vehicle_id"],
            )

        return Plan(
            response_body={"code": "EXPIRATION_WARNING_NOTIFIED", **values},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=str(organization_id),
            new_snapshot={"schema_version": 1, "values": values},
        )

    return run_command(
        organization_id=str(organization_id),
        operation_id=_operation(organization_id, key),
        command_type=COMMAND,
        request_digest=digest(values),
        correlation_id=correlation,
        request_attempt_id=correlation,
        authorize=authorize,
        prepare=prepare,
    )


def _entered_before(entry, not_before, zone):
    """Whether the seal entered this interval before the instant not_before.

    A seal entered the interval when both held: the interval had begun (station midnight of its
    first day) and the seal was recorded. Instants are compared, not days, so an interval that
    began at midnight while the module was off gets no notice after a same-day return, and a
    seal made after the module came back always gets its notices.
    """
    first_day = entry["expires_on"] - timedelta(days=entry["interval"])
    begun = datetime.combine(first_day, time.min, tzinfo=zone)
    return max(begun, entry["sealed_at"]) < not_before


def notify_expiration_warnings(organization_id, *, now=None, limit=50, not_before=None):
    """One pass: at most `limit` new notices, soonest expiration first; returns a report."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
        raise ValueError("limit must be an integer from 1 to 500")
    now = now or timezone.now()
    report = ExpiryNoticeReport()
    org = Organization.objects.get(pk=organization_id)
    zone = ZoneInfo(org.station_zone)
    entries = [e for e in warnings(str(organization_id), at=now) if e["what"] == "seal"]
    operations = {_key(e): _operation(organization_id, _key(e)) for e in entries}
    done = {
        str(op)
        for op in CommandReceipt.objects.filter(
            organization_id=organization_id, operation_id__in=list(operations.values())
        ).values_list("operation_id", flat=True)
    }
    for entry in entries:
        if report.notified >= limit:
            break
        if operations[_key(entry)] in done:
            report.already += 1
            continue
        if not_before is not None and _entered_before(entry, not_before, zone):
            report.skipped += 1
            continue
        try:
            result = _notify_one(organization_id, entry)
        except DatabaseError:
            # One seal's failure never blocks the others; its notice stays due.
            logger.error("expiration warning notice unavailable for one seal")
            report.errors += 1
            continue
        if result.replayed:
            report.already += 1
        else:
            report.notified += 1
            report.notices.append(_key(entry))
    return report
