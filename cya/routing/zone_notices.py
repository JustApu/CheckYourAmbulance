"""The email notice of an agency's zone change (SPEC 15.1.0 TIME-5 "Notice"; issue #481, part 2).

When a zone change is recorded, the agency's active Administrators are emailed the old and new
zones and the effective instant; a cancellation is emailed too. Each message goes through the
server relay (DEP-13), one per recipient, from the operator command right after it records or
cancels the change, and again from each run of the recurring job (apply_zone_changes) for any
recipient not yet reached.

- Each attempt is an AgencyZoneChangeNotice naming the recipient by a keyed digest only, so a
  rerun never sends twice to a recipient already reached. Each run sends to the agency's current
  active Administrators it has not reached, so a batch that stopped partway is completed and an
  Administrator added since is told too. A refused or failed recipient is retried at most once
  every RETRY_INTERVAL: a relay that refuses every message (a 5xx reply) looks like a refusal by
  each recipient, so no refusal counts as reached (PR #497 review).
- The recorded notice is not sent once the change was cancelled, and the cancellation notice only
  if a recorded notice reached someone: nobody is told of a cancelled change they never heard of.
- Each batch that tried at least one recipient is a routing audit event
  (ZONE_CHANGE_NOTICE_SENT, or ZONE_CHANGE_NOTICE_FAILED naming the failure codes), copied to the
  agency's audit log. Its action deliberately does not start with AGENCY_ZONE_: the notice is not
  part of the change itself.
- A failure never blocks the change: the command reports it and goes on, and the job reports it as
  an alert (its unit fails). The job retries a notice for NOTICE_RETRY_DAYS after the change was
  recorded or cancelled, then stops; the alerts of those days are the operations signal.

- A batch's attempts are written in the transaction of its audit event, so neither commits
  without the other (PR #497 review).

Only the schema owner writes the notice table; both callers run in that role. Callers hold the
zone job's lock (cya.routing.zone_changes.job_lock), so two senders never overlap; a cancellation
commits under the same lock (cancel_zone_change), so a change is never cancelled while its notice
is being sent.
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
# A recipient not reached is tried again at most this often (5-minute job runs).
RETRY_INTERVAL = timedelta(hours=1)

RECORDED_SUBJECT = "Check Your Ambulance: the time zone of {name} changes to {new_zone}"
RECORDED_BODY = (
    "The time zone of {name} in Check Your Ambulance changes from {old_zone} to "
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


def _history(change, event):
    """{digest: (reached, last attempt)} of the notice's attempts."""
    history = {}
    rows = (
        AgencyZoneChangeNotice.objects.using(ROUTING_ALIAS)
        .filter(change_id=change.pk, event=event)
        .values_list("recipient_digest", "outcome", "attempted_at")
    )
    for digest, outcome, attempted_at in rows:
        reached, last = history.get(digest, (False, None))
        history[digest] = (
            reached or outcome == "SENT",
            attempted_at if last is None else max(last, attempted_at),
        )
    return history


def _ended_as(change):
    end = AgencyZoneChangeEnd.objects.using(ROUTING_ALIAS).filter(change_id=change.pk).first()
    return end.outcome if end else None


def _recorded_reached_someone(change):
    return (
        AgencyZoneChangeNotice.objects.using(ROUTING_ALIAS)
        .filter(change_id=change.pk, event=AgencyZoneChangeNotice.RECORDED, outcome="SENT")
        .exists()
    )


def send_notice(change, event, now=None):
    """Send the change's notice to each current Administrator not yet reached.

    Returns a list of safe, address-free problem lines (empty once every recipient was reached).
    """
    now = now or timezone.now()
    if event == AgencyZoneChangeNotice.RECORDED:
        if _ended_as(change) == AgencyZoneChangeEnd.CANCELLED:
            return []
    elif not _recorded_reached_someone(change):
        return []
    agency = Agency.objects.using(ROUTING_ALIAS).get(pk=change.agency_id)
    history = _history(change, event)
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
    recipients, waiting = [], 0
    for address in addresses:
        digest = offboarding_jobs.recipient_digest(address)
        reached, last = history.get(digest, (False, None))
        if reached or digest in {d for d, _a in recipients}:
            continue
        if last is not None and now - last < RETRY_INTERVAL:
            waiting += 1
            continue
        recipients.append((digest, address))
    if not recipients:
        if waiting:
            return [f"{label} was not sent to every recipient ({waiting} to retry)"]
        if history:
            return []  # every current Administrator was reached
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
    codes = sorted({code for code in outcomes.values() if code != "SENT"})

    def apply():
        for digest, code in outcomes.items():
            AgencyZoneChangeNotice(
                change=change,
                event=event,
                recipient_digest=digest,
                outcome=code,
                attempted_at=now,
            ).save(using=ROUTING_ALIAS)

    # The attempts and the batch's audit event commit together (Codex, PR #497): if the event
    # cannot be written, no attempt is recorded either, so the next run sends to those recipients
    # again rather than counting them reached with no audit record. A recipient may then get the
    # message twice; it is never missed silently.
    with transaction.atomic(using=ROUTING_ALIAS):
        record_change(
            operation_id=str(uuid.uuid4()),
            actor=RoutingActor.operator("zone change notice"),
            action=NOTICE_FAILED if codes else NOTICE_SENT,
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
            outcome="FAILED" if codes else "SUCCEEDED",
            reason_code=codes[0] if codes else None,
            apply=apply,
        )
    if codes or waiting:
        return [f"{label} was not sent to every recipient ({', '.join(codes) or 'retry'})"]
    return []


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
        try:
            problems.extend(send_notice(change, event, now))
        except Exception as error:  # reported; the other notices still go out
            problems.append(
                f"agency {change.agency_id}: the zone change {change.operation_id} "
                f"{event.lower()} notice failed ({type(error).__name__})"
            )
    return problems
