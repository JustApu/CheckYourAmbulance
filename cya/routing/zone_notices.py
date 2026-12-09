"""The email notice of an agency's zone change (SPEC 15.1.0 TIME-5 "Notice"; issue #481, part 2).

When a zone change is recorded, the agency's active Administrators are emailed the old and new
zones and the effective instant; a cancellation is emailed too. Each message goes through the
server relay (DEP-13), one per recipient, from the operator command right after it records or
cancels the change, and again from each run of the recurring job (apply_zone_changes) for any
recipient not yet reached.

- Each attempt is an AgencyZoneChangeNotice naming the recipient by a keyed digest only, so a
  rerun never sends twice to a recipient already reached (or who refused the message for good).
  The first attempt fixes who the notice is for: a later run retries only those of them it has
  not reached, never an Administrator added since.
- Each batch that tried at least one recipient is a routing audit event
  (ZONE_CHANGE_NOTICE_SENT, or ZONE_CHANGE_NOTICE_FAILED naming the failure codes), copied to the
  agency's audit log. Its action deliberately does not start with AGENCY_ZONE_: the notice is not
  part of the change itself.
- A failure never blocks the change: the command reports it and goes on, and the job reports it as
  an alert (its unit fails). The job retries a notice for NOTICE_RETRY_DAYS after the change was
  recorded or cancelled, then stops; the alerts of those days are the operations signal.

Only the schema owner writes the notice table; both callers run in that role. Callers hold the
zone job's lock (cya.routing.zone_changes.job_lock), so two senders never overlap.
"""

import uuid
from datetime import UTC, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from cya.notifications import relay as relay_rules
from cya.routing import offboarding_jobs
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    AgencyZoneChange,
    AgencyZoneChangeEnd,
    AgencyZoneChangeNotice,
    ServerRelay,
)

NOTICE_SENT = "ZONE_CHANGE_NOTICE_SENT"
NOTICE_FAILED = "ZONE_CHANGE_NOTICE_FAILED"
TARGET = "agency_zone_change"
NOTICE_RETRY_DAYS = 7
# Refusals that a retry cannot change: that recipient counts as reached.
PERMANENT_CODES = offboarding_jobs.PERMANENT_CODES

RECORDED_SUBJECT = "Check Your Ambulance: {name} will show times in {new_zone}"
RECORDED_BODY = (
    "The time zone of {name} in Check Your Ambulance is changing from {old_zone} to "
    "{new_zone}, effective {old_local} {old_zone} time ({new_local} {new_zone} time; "
    "{utc} UTC).\n\n"
    "From then on, every page shows times in {new_zone}. Inspection schedules keep their local "
    "times, now in {new_zone}. Records already kept do not change; a time written on a paper "
    "sheet is shown as written, with the zone it was written in.\n\n"
    "If this is a mistake, contact CheckYour support before that time. No reply to this message "
    "is needed."
)
CANCELLED_SUBJECT = "Check Your Ambulance: the time zone change for {name} was cancelled"
CANCELLED_BODY = (
    "The change of the time zone of {name} in Check Your Ambulance from {old_zone} to "
    "{new_zone}, which was to take effect {old_local} {old_zone} time ({utc} UTC), was "
    "cancelled. The agency stays in {old_zone}.\n\n"
    "No reply to this message is needed."
)


def administrator_addresses(agency):
    """The agency's active Administrators' addresses (read-only, as for offboarding)."""
    return offboarding_jobs.agency_administrator_addresses(agency)


def _local(instant, zone):
    return instant.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M")


def message(agency, change, event):
    """(subject, body) of the notice: the old and new zones and the effective instant."""
    values = {
        "name": agency.name,
        "old_zone": change.old_zone,
        "new_zone": change.new_zone,
        "old_local": _local(change.effective_at, change.old_zone),
        "new_local": _local(change.effective_at, change.new_zone),
        "utc": change.effective_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M"),
    }
    if event == AgencyZoneChangeNotice.CANCELLED:
        return CANCELLED_SUBJECT.format(**values), CANCELLED_BODY.format(**values)
    return RECORDED_SUBJECT.format(**values), RECORDED_BODY.format(**values)


def _attempts(change, event):
    """(every recipient tried, those reached or refused for good), as digests."""
    rows = list(
        AgencyZoneChangeNotice.objects.using(ROUTING_ALIAS)
        .filter(change_id=change.pk, event=event)
        .values_list("recipient_digest", "outcome")
    )
    tried = {digest for digest, _outcome in rows}
    reached = {
        digest for digest, outcome in rows if outcome == "SENT" or outcome in PERMANENT_CODES
    }
    return tried, reached


def outstanding(change, event):
    """Whether the notice still has a recipient to reach (or was never tried)."""
    tried, reached = _attempts(change, event)
    return not tried or bool(tried - reached)


def send_notice(change, event):
    """Send the change's notice to each recipient not yet reached.

    Returns a list of safe, address-free problem lines (empty once every recipient was reached).
    """
    agency = Agency.objects.using(ROUTING_ALIAS).get(pk=change.agency_id)
    tried, reached = _attempts(change, event)
    if tried and not tried - reached:
        return []
    label = f"agency {agency.pk}: the zone change {change.operation_id} {event.lower()} notice"
    relay = ServerRelay.objects.using(ROUTING_ALIAS).filter(pk=1).first()
    if relay is None:
        return [f"{label} was not sent (SERVER_RELAY_NOT_SET)"]
    try:
        password = relay_rules.decrypt_password(relay.password_ciphertext)
    except Exception:
        return [f"{label} was not sent (KEY_MISSING)"]
    try:
        addresses = administrator_addresses(agency)
    except Exception:  # the agency database cannot be read now (fenced or failing)
        return [f"{label} was not sent (AGENCY_UNREADABLE)"]
    recipients = []
    for address in addresses:
        digest = offboarding_jobs.recipient_digest(address)
        # The first attempt fixes the recipients; later runs retry only those not reached.
        if digest in reached or (tried and digest not in tried):
            continue
        if digest not in {d for d, _a in recipients}:
            recipients.append((digest, address))
    if not recipients:
        if tried:
            # Those still to reach are no longer the agency's active Administrators.
            return []
        return [f"{label} was not sent (NO_RECIPIENTS)"]
    subject, body = message(agency, change, event)
    outcomes = {}
    for digest, address in recipients:
        try:
            relay_rules.transport().send(relay, password, [address], subject, body)
            code = "SENT"
        except relay_rules.SendFailure as failure:
            code = failure.code
        outcomes[digest] = code
        AgencyZoneChangeNotice(
            change=change,
            event=event,
            recipient_digest=digest,
            outcome=code,
            attempted_at=timezone.now(),
        ).save(using=ROUTING_ALIAS)
    retry = sorted({code for code in outcomes.values() if code != "SENT"} - PERMANENT_CODES)
    refused = sum(1 for code in outcomes.values() if code in PERMANENT_CODES)
    codes = sorted({code for code in outcomes.values() if code != "SENT"})
    with transaction.atomic(using=ROUTING_ALIAS):
        record_change(
            operation_id=str(uuid.uuid4()),
            actor=RoutingActor.operator("zone change notice"),
            action=NOTICE_FAILED if retry else NOTICE_SENT,
            target=(TARGET, str(change.pk)),
            agency=str(agency.pk),
            prior=None,
            new={
                "operation_id": str(change.operation_id),
                "event": event,
                "attempted": len(outcomes),
                "sent": sum(1 for code in outcomes.values() if code == "SENT"),
                "codes": codes,
            },
            outcome="FAILED" if retry else "SUCCEEDED",
            reason_code=retry[0] if retry else None,
        )
    problems = []
    if retry:
        problems.append(f"{label} was not sent to every recipient ({', '.join(retry)})")
    if refused:
        problems.append(f"{label} was refused by {refused} recipient(s)")
    return problems


def send_due(now=None):
    """The job's pass: every notice of the last NOTICE_RETRY_DAYS not yet sent to everyone.

    Returns the problem lines; one notice's failure never stops the others."""
    now = now or timezone.now()
    since = now - timedelta(days=NOTICE_RETRY_DAYS)
    work = [
        (change, AgencyZoneChangeNotice.RECORDED)
        for change in AgencyZoneChange.objects.using(ROUTING_ALIAS)
        .filter(recorded_at__gte=since)
        .exclude(agency__state=Agency.CLOSED)
        .order_by("recorded_at", "id")
    ]
    for end in (
        AgencyZoneChangeEnd.objects.using(ROUTING_ALIAS)
        .filter(outcome=AgencyZoneChangeEnd.CANCELLED, ended_at__gte=since)
        .exclude(change__agency__state=Agency.CLOSED)
        .select_related("change")
        .order_by("ended_at", "id")
    ):
        work.append((end.change, AgencyZoneChangeNotice.CANCELLED))
    problems = []
    for change, event in work:
        if not outstanding(change, event):
            continue
        try:
            problems.extend(send_notice(change, event))
        except Exception as error:  # reported; the other notices still go out
            problems.append(
                f"agency {change.agency_id}: the zone change {change.operation_id} "
                f"{event.lower()} notice failed ({type(error).__name__})"
            )
    return problems
