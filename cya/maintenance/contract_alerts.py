"""Emails about contracts that enter a warning interval or expire (SPEC MAL-1 to MAL-4, #813).

One run per module and agency-local day. An event is a contract, the term its cover ends with, that
last day and the interval, 0 for expired; it is recorded once for each module, and a person who has
both modules is told once. Contracts have tables of their own because an event has no rule.

Not sent: what had already expired on the day it was entered, and what happened while the agency
did not have the module. The latter is recorded as a baseline when the module is back.
"""

import json
import logging
from dataclasses import dataclass
from datetime import date
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from django.db import DatabaseError
from django.urls import reverse
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.authorization.backend import AuthorizationUnavailable
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, CommandDenied, Plan, run_command
from cya.core.expiry_warnings import effective_days
from cya.core.models import CommandReceipt
from cya.maintenance.access import has_group
from cya.maintenance.contract_state import EXPIRED, EXPIRING, Term, contract_state
from cya.maintenance.contracts import GROUP, _covering, _newest, _Records
from cya.maintenance.models import MaintenanceContractAlert, MaintenanceContractAlertEvent
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.notifications.enqueue import MAX_RECIPIENTS, enqueue
from cya.routing.modules import module_is_subscribed
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
SERVICE = "worker.maintenance_alerts"
COMMAND = "MAINTENANCE_CONTRACT_ALERT_DAILY"
EVENTS = {
    VEHICLE_SCOPE: "maintenance.vehicle_contract_expiry",
    ASSET_SCOPE: "maintenance.equipment_contract_expiry",
}
SOURCE = "maintenance_contract_expiry"
PAGES = {
    VEHICLE_SCOPE: "vehicle-maintenance-contract",
    ASSET_SCOPE: "equipment-maintenance-contract",
}


@dataclass(frozen=True)
class Expiry:
    """What there is to say about one contract on one day."""

    contract_id: str
    name: str
    subject_ids: tuple[str, ...]
    number: int
    end_on: date
    # The warning interval in days; 0 once expired.
    days: int
    entered_late: bool

    @property
    def key(self):
        return (self.contract_id, self.number, self.end_on, self.days)


def expiries(organization, scope, *, at, contract_ids=None):
    """The contracts of this module that are expiring or expired at a moment, by what was then
    recorded."""
    organization_id = str(organization.pk)
    if contract_ids is None:
        contract_ids = _covering(organization_id, scope)
    zone = ZoneInfo(organization.station_zone)
    today = at.astimezone(zone).date()
    intervals = effective_days(organization_id, scope.module.upper())
    records, found = _Records(organization_id, contract_ids, at=at), []
    for contract_id in sorted(records.versions):
        versions = records.until(records.versions[contract_id])
        events = [event for event in records.events(contract_id) if event.recorded_at <= at]
        covered = {}
        for event in events:
            if event.kind == scope.kind:
                covered[event.subject_id] = event.added
        subject_ids = tuple(sorted(one for one, now in covered.items() if now))
        if not versions or versions[-1].event == "ENDED" or not subject_ids:
            continue
        rows = _newest(records.until(records.terms[contract_id]), "number").values()
        rows = [row for row in rows if not row.removed]
        terms = [Term(row.number, row.start_on, row.end_on) for row in rows]
        state = contract_state(terms, today, intervals)
        if state.name not in (EXPIRING, EXPIRED):
            continue
        last = next(row for row in rows if row.end_on == state.until)
        found.append(
            Expiry(
                contract_id,
                versions[-1].name,
                subject_ids,
                last.number,
                state.until,
                state.interval if state.name == EXPIRING else 0,
                state.name == EXPIRED and last.recorded_at.astimezone(zone).date() > last.end_on,
            )
        )
    return found


def _operation(organization_id, key):
    return str(worker_operation_id(organization_id, SERVICE, COMMAND, key))


def _recipients(organization_id, scope):
    """Everyone with *contracts* in this module (MAL-2, MAL-3)."""
    users = User.objects.filter(organization_id=organization_id, active=True)
    return [
        str(user.pk)
        for user in users.select_related("organization").order_by("id")
        if has_group(user, scope.module, GROUP)
    ]


def _subjects_text(organization_id, scope, subject_ids):
    """Names the module's own subjects only: the email says nothing of the other module."""
    names = sorted(
        subject.display_name for subject in scope.subjects(organization_id, set(subject_ids))
    )
    more = len(names) - 1
    return names[0] if not more else f"{names[0]} and {more} more"


def _job(organization_id, key, scope, *, baseline, at, report):
    operation_id = _operation(organization_id, key)
    request = {
        "code": "CONTRACT_ALERT_BASELINED" if baseline else "CONTRACT_ALERTS_CHECKED",
        "module": scope.module,
        "key": key,
    }

    def authorize(org):
        # The lock that every change of a contract takes too, so the states read below hold.
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=SERVICE, job_key=key)

    def prepare(_actor):
        organization = Organization.objects.get(pk=organization_id)
        found = expiries(organization, scope, at=at)
        known = {
            (str(row.contract_id), row.number, row.end_on, row.days)
            for row in MaintenanceContractAlertEvent.objects.filter(
                organization_id=organization_id, module=scope.module
            )
        }
        new = [item for item in found if item.key not in known]
        values = {**request, "contracts": len(found), "events": len(new)}

        def apply(receipt, _current):
            for item in new:
                outcome = "BASELINE" if baseline else "BACKDATED" if item.entered_late else "SENT"
                event = MaintenanceContractAlertEvent.objects.create(
                    organization_id=organization_id,
                    module=scope.module,
                    contract_id=item.contract_id,
                    number=item.number,
                    end_on=item.end_on,
                    days=item.days,
                    outcome=outcome,
                    command=receipt,
                    recorded_at=receipt.recorded_at,
                )
                if outcome == "BASELINE":
                    report.baselined += 1
                    continue
                report.transitions += 1
                if outcome == "BACKDATED":
                    report.backdated += 1
                    continue
                report.notifications += _send(receipt, organization_id, scope, item, event)

        return Plan(
            response_body=values,
            apply=apply,
            target_type="ORGANIZATION",
            target_id=organization_id,
            new_snapshot={"schema_version": 1, "values": values},
        )

    correlation = str(uuid5(NAMESPACE_URL, f"{operation_id}:attempt"))
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=COMMAND,
        request_digest=digest(request),
        correlation_id=correlation,
        request_attempt_id=correlation,
        authorize=authorize,
        prepare=prepare,
    )


def _send(receipt, organization_id, scope, item, event):
    """Hold one email line for each person who was not told of this through the other module."""
    told = set(
        MaintenanceContractAlert.objects.filter(
            organization_id=organization_id,
            event__contract_id=item.contract_id,
            event__number=item.number,
            event__end_on=item.end_on,
            event__days=item.days,
        ).values_list("recipient_user_id", flat=True)
    )
    told = {str(user_id) for user_id in told}
    people = [one for one in _recipients(organization_id, scope) if one not in told]
    if not people:
        return 0
    payload = {
        f"{scope.kind}_name": _subjects_text(organization_id, scope, item.subject_ids),
        "contract_name": item.name,
        "state": f"expires within {item.days} days" if item.days else "expired",
    }
    sent = 0
    for start in range(0, len(people), MAX_RECIPIENTS):
        rows = enqueue(
            receipt,
            source_event_type=SOURCE,
            source_event_id=event.pk,
            event_type=EVENTS[scope],
            template_key=EVENTS[scope],
            payload=payload,
            deep_link=reverse(PAGES[scope], args=[item.contract_id]),
            user_ids=people[start : start + MAX_RECIPIENTS],
            channels=("EMAIL",),
        )
        alerts = [
            MaintenanceContractAlert(
                organization_id=organization_id,
                event=event,
                recipient_user_id=row.recipient_user_id,
                outbox=row,
            )
            for row in rows
        ]
        MaintenanceContractAlert.objects.bulk_create(alerts)
        sent += len(alerts)
    return sent


def notify_contract_alerts(organization_id, scope, report, *, now=None, resumed_at=None):
    """Record and send what is new in one module today; a repeat on the same day does nothing."""
    now = now or timezone.now()
    organization = Organization.objects.get(pk=organization_id)
    if not module_is_subscribed(scope.module):
        return
    runs = []
    if resumed_at is not None:
        key = json.dumps(["BASELINE", scope.module, resumed_at.isoformat()], separators=(",", ":"))
        done = CommandReceipt.objects.filter(
            organization_id=organization_id, operation_id=_operation(organization_id, key)
        )
        if not done.exists():
            runs.append((key, True, resumed_at))
    day = now.astimezone(ZoneInfo(organization.station_zone)).date().isoformat()
    runs.append((json.dumps(["DAILY", scope.module, day], separators=(",", ":")), False, now))
    for key, baseline, at in runs:
        try:
            _job(organization_id, key, scope, baseline=baseline, at=at, report=report)
        except (AuthorizationUnavailable, DatabaseError, ValueError):
            logger.exception("maintenance contract alert pass failed")
            report.errors += 1
            return


def still_visible_many(rows, user):
    """{row id: whether to send it}: the person still has *contracts* and it is still so (NOT-5)."""
    result = {row.pk: False for row in rows}
    if not user.active or not user.organization.active:
        return result
    waiting = {
        row.pk: row
        for row in rows
        if row.source_event_type == SOURCE
        and row.recipient_user_id == user.pk
        and row.organization_id == user.organization_id
    }
    alerts = list(
        MaintenanceContractAlert.objects.filter(
            organization_id=user.organization_id,
            outbox_id__in=waiting,
            recipient_user_id=user.pk,
            event__outcome="SENT",
        ).select_related("event")
    )
    for scope, event_type in EVENTS.items():
        own = [
            alert
            for alert in alerts
            if alert.event.module == scope.module
            and waiting[alert.outbox_id].event_type == event_type
            and str(waiting[alert.outbox_id].source_event_id) == str(alert.event_id)
        ]
        if not own or not has_group(user, scope.module, GROUP):
            continue
        ids = {str(alert.event.contract_id) for alert in own}
        now = {
            item.key
            for item in expiries(user.organization, scope, at=timezone.now(), contract_ids=ids)
        }
        for alert in own:
            event = alert.event
            key = (str(event.contract_id), event.number, event.end_on, event.days)
            result[alert.outbox_id] = key in now
    return result
