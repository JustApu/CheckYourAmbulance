"""Emails about checks that became overdue and dates that expire (SPEC MAL-1 to MAL-4, #843).

One run for each agency-local day, with the other maintenance alerts. An event is an asset and the
due time that became overdue, or an asset, an item, its date and the warning interval, 0 once it
passed. Each is recorded once, and told to those who have *manage checks* at that moment. What
happened while the agency did not have the module is recorded as a baseline and not told.
"""

import json
import logging
from collections import defaultdict
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from django.db import DatabaseError
from django.db.models import Max
from django.urls import reverse
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.authorization.backend import AuthorizationUnavailable
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, CommandDenied, Plan, run_command
from cya.core.models import CommandReceipt
from cya.equipment_maintenance.asset_states import StatesUnavailable, asset_states
from cya.equipment_maintenance.models import (
    EquipmentCheckAlert,
    EquipmentCheckAlertEvent,
    EquipmentCheckSchedule,
)
from cya.maintenance import assets
from cya.maintenance.check_gate import equipment_checks_open
from cya.maintenance.check_policy import check_access
from cya.notifications.enqueue import MAX_RECIPIENTS, enqueue
from cya.routing.modules import EQUIPMENT_MAINTENANCE, module_is_subscribed
from cya.shell.templatetags.station_time import local_strftime
from cya.vehicle_checks import facade as checks
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
SERVICE = "worker.maintenance_alerts"
COMMAND = "EQUIPMENT_CHECK_ALERT_DAILY"
EVENT = "maintenance.equipment_check_alert"
SOURCE = "equipment_check_alert"
PAUSED = ("OUT_OF_SERVICE", "PERMANENTLY_ISSUED")
# A run looks a little further back than the last one: an event is recorded only once anyway. After
# a longer stop of the job, older checks are only in the reports.
OVERLAP, LOOK_BACK = timedelta(hours=1), timedelta(days=7)
KEY = ("asset_id", "due_at", "item_id", "observed_date", "days")


def _key(event):
    """What makes an event the same one, from its row."""
    return tuple(
        str(value) if name.endswith("_id") and value is not None else value
        for name in KEY
        for value in [getattr(event, name)]
    )


def _overdue(subject, due_at, zone, text):
    when = local_strftime(due_at.astimezone(zone), "%Y-%m-%d %H:%M")
    return (subject.pk, due_at, None, None, None), {
        "asset_name": subject.display_name,
        "check_name": f"check due {when}",
        "state": text,
    }


def _items(count):
    return f"{count} item" + ("" if count == 1 else "s")


def alerts_now(organization, at, *, after=None, held=None):
    """{key: (checklist id, the text of the email)} of everything there is to tell at a moment.

    A check that became overdue becomes missed when the window of its next due time opens (EQC-9),
    for a daily check often before the email goes out. Nobody did it, so it is still told: with
    ``after``, all that became overdue since then; with ``held``, {asset id: due times}, those.
    """
    organization_id = str(organization.pk)
    zone = ZoneInfo(organization.station_zone)
    subjects = assets.asset_subjects(organization_id, held, active_only=True)
    states = asset_states(organization_id, subjects, at)
    # Nothing is said of the checks of an asset that is out of service or permanently issued.
    checked = [
        subject.pk
        for subject in subjects
        if states[subject.pk].checklist_id and subject.status not in PAUSED
    ]
    not_done = {}
    if held is not None:
        times = {asset_id: held[asset_id] for asset_id in checked}
        not_done = checks.assets_still_not_done(organization_id, times, at)
    elif after is not None:
        grace = EquipmentCheckSchedule.objects.filter(
            organization_id=organization_id, asset_id__in=checked
        ).aggregate(longest=Max("grace_seconds"))["longest"]
        grace = timedelta(seconds=grace or 0)
        not_done = checks.assets_became_overdue(organization_id, checked, after, at, grace)
    found = {}
    for subject in subjects:
        state, told = states[subject.pk], {}
        for each in not_done.get(subject.pk, ()):
            text = "missed, {} not checked" if each.missed else "overdue, {} left"
            told[each.due_at] = text.format(_items(each.count))
        for due in state.due:
            if due.overdue:
                told[due.due_at] = f"overdue, {_items(due.left)} left"
        for due_at, text in told.items():
            key, payload = _overdue(subject, due_at, zone, text)
            found[key] = (state.checklist_id, payload)
        for each in state.dates:
            days = 0 if each.expired else each.interval
            found[(subject.pk, None, each.item_id, each.on, days)] = (
                state.checklist_id,
                {
                    "asset_name": subject.display_name,
                    "check_name": each.name,
                    "state": f"{'expired' if each.expired else 'expires'} {each.on.isoformat()}",
                },
            )
    return found


def _after(organization_id, at, resumed_at):
    """From when to look for what became overdue: the last daily run, or the module's return."""
    last = (
        CommandReceipt.objects.filter(
            organization_id=organization_id,
            command_type=COMMAND,
            job_key__startswith='["DAILY"',
        )
        .order_by("-recorded_at")
        .values_list("recorded_at", flat=True)
        .first()
    )
    known = [moment for moment in (last and last - OVERLAP, resumed_at) if moment is not None]
    return max(*known, at - LOOK_BACK) if known else None


def _operation(organization_id, key):
    return str(worker_operation_id(organization_id, SERVICE, COMMAND, key))


def _may_be_told(user):
    return check_access(user).may("set_up_equipment_checks")


def _recipients(organization_id):
    """Everyone with *manage checks* (EQC-16, MAL-3)."""
    users = User.objects.filter(organization_id=organization_id, active=True)
    return [
        str(user.pk)
        for user in users.select_related("organization").order_by("id")
        if _may_be_told(user)
    ]


def _job(organization_id, key, *, baseline, at, after, report):
    operation_id = _operation(organization_id, key)
    request = {
        "code": "EQUIPMENT_CHECK_ALERT_BASELINED" if baseline else "EQUIPMENT_CHECK_ALERTS_CHECKED",
        "key": key,
    }

    def authorize(org):
        # Every command about an asset or its checks holds this row too, so what is read holds.
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=SERVICE, job_key=key)

    def prepare(_actor):
        found = alerts_now(Organization.objects.get(pk=organization_id), at, after=after)
        known = {
            _key(row)
            for row in EquipmentCheckAlertEvent.objects.filter(
                organization_id=organization_id, asset_id__in={key[0] for key in found}
            )
        }
        new = {key: told for key, told in found.items() if key not in known}
        values = {**request, "current": len(found), "events": len(new)}

        def apply(receipt, _current):
            people = _recipients(organization_id) if new and not baseline else []
            for key, (checklist_id, payload) in new.items():
                event = EquipmentCheckAlertEvent.objects.create(
                    organization_id=organization_id,
                    checklist_id=checklist_id,
                    outcome="BASELINE" if baseline else "SENT",
                    command=receipt,
                    recorded_at=receipt.recorded_at,
                    **dict(zip(KEY, key, strict=True)),
                )
                if baseline:
                    report.baselined += 1
                    continue
                report.transitions += 1
                report.notifications += _send(receipt, organization_id, event, payload, people)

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


def _send(receipt, organization_id, event, payload, people):
    sent = 0
    for start in range(0, len(people), MAX_RECIPIENTS):
        rows = enqueue(
            receipt,
            source_event_type=SOURCE,
            source_event_id=event.pk,
            event_type=EVENT,
            template_key=EVENT,
            payload=payload,
            deep_link=reverse("equipment-asset", args=[event.asset_id]),
            user_ids=people[start : start + MAX_RECIPIENTS],
            channels=("EMAIL",),
        )
        EquipmentCheckAlert.objects.bulk_create(
            EquipmentCheckAlert(
                organization_id=organization_id,
                event=event,
                recipient_user_id=row.recipient_user_id,
                outbox=row,
            )
            for row in rows
        )
        sent += len(rows)
    return sent


def notify_check_alerts(organization_id, report, *, now=None, resumed_at=None):
    """Record and hold what is new today; a repeat on the same day does nothing."""
    now = now or timezone.now()
    if not equipment_checks_open() or not module_is_subscribed(EQUIPMENT_MAINTENANCE):
        return
    organization = Organization.objects.get(pk=organization_id)
    runs = []
    if resumed_at is not None:
        key = json.dumps(["BASELINE", resumed_at.isoformat()], separators=(",", ":"))
        done = CommandReceipt.objects.filter(
            organization_id=organization_id, operation_id=_operation(organization_id, key)
        )
        if not done.exists():
            runs.append((key, True, resumed_at))
    day = now.astimezone(ZoneInfo(organization.station_zone)).date().isoformat()
    runs.append((json.dumps(["DAILY", day], separators=(",", ":")), False, now))
    for key, baseline, at in runs:
        try:
            after = None if baseline else _after(organization_id, at, resumed_at)
            _job(organization_id, key, baseline=baseline, at=at, after=after, report=report)
        except (AuthorizationUnavailable, DatabaseError, ValueError):
            logger.exception("equipment check alert pass failed")
            report.errors += 1
            return


def still_visible_many(rows, user):
    """{row id: whether to send it}: the person still has *manage checks* and it is still so.

    What is sent says how many items are left now, so it leaves out what was done since (EQC-16).
    That is set on the rows in memory only; the held rows keep what they were written with.
    """
    result = {row.pk: False for row in rows}
    if not rows or not user.active or not user.organization.active or not _may_be_told(user):
        return result
    waiting = {
        row.pk: row
        for row in rows
        if row.source_event_type == SOURCE
        and row.recipient_user_id == user.pk
        and row.organization_id == user.organization_id
    }
    alerts = [
        alert
        for alert in EquipmentCheckAlert.objects.filter(
            organization_id=user.organization_id,
            outbox_id__in=waiting,
            recipient_user_id=user.pk,
            event__outcome="SENT",
        ).select_related("event")
        if str(waiting[alert.outbox_id].source_event_id) == str(alert.event_id)
    ]
    if not alerts:
        return result
    held = defaultdict(set)
    for alert in alerts:
        due_at = alert.event.due_at
        held[str(alert.event.asset_id)] |= set() if due_at is None else {due_at}
    try:
        now = alerts_now(user.organization, timezone.now(), held=held)
    except StatesUnavailable:
        # The other alerts of the same email go out.
        logger.exception("equipment check alerts could not be checked again")
        return result
    for alert in alerts:
        told = now.get(_key(alert.event))
        if told is not None:
            result[alert.outbox_id] = True
            waiting[alert.outbox_id].payload = told[1]
    return result
