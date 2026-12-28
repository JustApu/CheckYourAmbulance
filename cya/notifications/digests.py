"""Daily and weekly email digests (SPEC 13, IRP-1, MAL-3; issues #602 and #810).

enqueue holds an email for a recipient whose preference is DAILY or WEEKLY: the row
gets ``digest_due_at`` (the next 07:00, or the next Monday at 07:00, in the agency's time zone)
and immediate delivery skips it. ``send_digests`` is the shared hourly job
(``send_inventory_digests``). For each recipient and due instant it takes the held
rows that are due and not yet resolved, and looks at each again:

- GAVE_UP ``PREFERENCE_DISABLED`` when the recipient has since switched that optional email off
  (never for a pair that was, or now is, mandatory);
- GAVE_UP ``NOT_VISIBLE`` when the recipient may no longer see the event (IAZ-5): its
  visibility check runs again through the event owner's registered hook.

The rest go out as **one email**: a fixed subject, explicitly declared event details where
available (otherwise counts), and a link to the recipient's notifications page. Only the event's
allowlisted digest fields are rendered, never arbitrary payload text (NOT-4). Each row it covers
gets a delivery event written by the delivery worker's own command (delivery._record), so the
attempt rows, their job keys and the database's attribution checks are those of immediate delivery.
Delivery is at-least-once, as there: a crash after the transport accepted the email but before
its rows commit sends it again on the next run. A rerun finds the rows resolved and sends
nothing (idempotent). A failed send is retried on the next run until the attempts run out.
A digest never changes operational data (NOT-5).
"""

import logging
from dataclasses import dataclass

from django.conf import settings
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from cya.accounts.models import User
from cya.notifications import delivery, recipients, senders
from cya.notifications.models import NotificationOutbox, NotificationPolicy, NotificationPref
from cya.routing.registries import merged_set, registered_hooks

logger = logging.getLogger(__name__)
SUBJECT = "Check Your Ambulance: notification summary"
INBOX_LINK = "/notifications/"
MAX_ROWS = 500  # maximum held rows whose event details are listed in one digest email


@dataclass
class DigestReport:
    emails: int = 0
    sent: int = 0
    dropped: int = 0
    retrying: int = 0
    gave_up: int = 0
    collisions: int = 0
    errors: int = 0


def _due(organization_id, now):
    """Held EMAIL rows of visible events that are due and not yet resolved."""
    from cya.routing.modules import notification_events

    final = delivery._final_events().filter(outbox=OuterRef("pk"))
    return NotificationOutbox.objects.filter(
        organization_id=organization_id,
        channel="EMAIL",
        event_type__in=notification_events(organization_id),
        digest_due_at__isnull=False,
        digest_due_at__lte=now,
    ).filter(~Exists(final))


def _visibility_results(rows, user):
    """Resolve batch-capable event-owner visibility hooks once per digest chunk."""
    results = {}
    grouped = {}
    hooks = registered_hooks("NOTIFICATION_VISIBILITY")
    batch_hooks = registered_hooks("NOTIFICATION_VISIBILITY_BATCH")
    events = merged_set("NOTIFICATION_EVENTS")
    for row in rows:
        grouped.setdefault(events.get(row.event_type), []).append(row)
    for owner, group in grouped.items():
        visible = hooks.get(owner)
        if visible is None:
            results.update({row.pk: False for row in group})
            continue
        batch = batch_hooks.get(owner)
        if batch is None:
            results.update({row.pk: bool(visible(row, user)) for row in group})
        else:
            results.update(batch(group, user))
    return results


def _drop_code(row, user, off, mandatory_now, visibility=None):
    """PREFERENCE_DISABLED, NOT_VISIBLE or None for one held row of an active recipient."""
    optional = not row.mandatory and row.event_type not in mandatory_now
    if optional and row.event_type in off:
        return "PREFERENCE_DISABLED"
    owner = merged_set("NOTIFICATION_EVENTS").get(row.event_type)
    visible = registered_hooks("NOTIFICATION_VISIBILITY").get(owner)
    is_visible = (
        visibility.get(row.pk, False)
        if visibility is not None
        else visible is not None and visible(row, user)
    )
    if not is_visible:
        return "NOT_VISIBLE"
    return None


def render(user, rows, base_url, *, overflow=0, overflow_link=None):
    """The digest email: safe event counts, declared maintenance details and links."""
    counts = {}
    details = []
    for row in rows:
        fields = recipients.digest_fields(row.event_type)
        values = [row.payload.get(field) for field in fields]
        if fields and all(isinstance(value, str) for value in values):
            values = [" ".join(value.split()) for value in values]
        if fields and all(values):
            link = f"{base_url.rstrip('/')}{row.deep_link}" if base_url else row.deep_link
            details.append(f"- {' — '.join(values)}: {link}")
        else:
            counts[row.event_type] = counts.get(row.event_type, 0) + 1
    lines = "\n".join(
        f"- {recipients.label(event)}: {count}"
        for event, count in sorted(counts.items(), key=lambda item: recipients.label(item[0]))
    )
    if details:
        lines = "\n".join(part for part in (lines, "Maintenance alerts:", *details) if part)
    if overflow:
        target = f"{base_url.rstrip('/')}{overflow_link}" if base_url else overflow_link
        lines = "\n".join(part for part in (lines, f"- and {overflow} more: {target}") if part)
    link = f"{base_url.rstrip('/')}{INBOX_LINK}" if base_url else INBOX_LINK
    body = (
        "Here is your notification summary in Check Your Ambulance.\n\n"
        f"{lines}\n\n"
        f"Open your notifications here: {link}\n\n"
        "Sign in to see the details. This message contains no inspection or patient information."
    )
    return senders.OutgoingEmail(
        to=user.email, subject=SUBJECT, body=body, reference=f"digest-{rows[0].pk}"
    )


def _send(sender, user, rows, base_url, *, overflow=0, overflow_link=None):
    """None on success, else a safe error code; never raises."""
    if user is None or not user.active or not user.email:
        return "INVALID_ADDRESS"
    try:
        sender.send(render(user, rows, base_url, overflow=overflow, overflow_link=overflow_link))
    except senders.SenderError as error:
        return error.code
    except Exception as error:
        logger.error("digest sender failed (%s)", type(error).__name__)
        return "UNKNOWN"
    return None


def _record(organization_id, row, attempt, outcome, error_code, report):
    try:
        result = delivery._record(organization_id, row, attempt, outcome, error_code)
    except Exception as error:
        logger.error("digest attempt not recorded (%s)", type(error).__name__)
        report.errors += 1
        return
    if result.operation_reused:
        logger.error("digest job collision: attempt already recorded differently")
        report.collisions += 1
    elif outcome == "SENT":
        report.sent += 1
    elif outcome == "RETRY":
        report.retrying += 1
    elif error_code in ("NOT_VISIBLE", "PREFERENCE_DISABLED"):
        report.dropped += 1
    else:
        report.gave_up += 1


def _attempt_group_rows(organization_id, rows, history, reopened, error_code, max_attempts, report):
    """Record one digest attempt for each row in a bounded chunk."""
    for row in rows:
        events_of = history.get(row.pk, [])
        current = [event for event in events_of if event.attempt_number > reopened.get(row.pk, 0)]
        outcome = delivery._outcome(error_code, len(current) + 1, max_attempts)
        _record(organization_id, row, len(events_of) + 1, outcome, error_code, report)


def _chunks(queryset):
    """Iterate rows in bounded batches without OFFSET shifting as rows are resolved."""
    after = None
    ordered = queryset.order_by("recorded_at", "id")
    while True:
        page = ordered
        if after is not None:
            page = page.filter(
                Q(recorded_at__gt=after[0]) | Q(recorded_at=after[0], id__gt=after[1])
            )
        chunk = list(page[:MAX_ROWS])
        if not chunk:
            return
        yield chunk
        last = chunk[-1]
        after = (last.recorded_at, last.pk)


def _fixed_daily_group(
    organization_id, sender, user, due, user_id, due_at, base_url, max_attempts, report
):
    """Send one fixed-daily email while resolving every row in this recipient/day group."""
    group = due.filter(recipient_user_id=user_id, digest_due_at=due_at).order_by(
        "recorded_at", "id"
    )
    if user is None or not user.active or not user.email:
        error_code = "INVALID_ADDRESS"
        for chunk in _chunks(group):
            history, reopened = delivery._attempts(chunk), delivery._reopened(chunk)
            _attempt_group_rows(
                organization_id, chunk, history, reopened, error_code, max_attempts, report
            )
        return

    event_types = set(group.values_list("event_type", flat=True).distinct())
    off = set(
        NotificationPref.objects.filter(
            organization_id=organization_id,
            user_id=user_id,
            channel="EMAIL",
            event_type__in=event_types,
            enabled=False,
        ).values_list("event_type", flat=True)
    )
    mandatory_now = set(
        NotificationPolicy.objects.filter(
            organization_id=organization_id,
            channel="EMAIL",
            event_type__in=event_types,
            mandatory=True,
        ).values_list("event_type", flat=True)
    )
    detail_rows = []
    visible_count = 0
    for chunk in _chunks(group):
        visibility = _visibility_results(chunk, user)
        dropped = []
        for row in chunk:
            code = _drop_code(row, user, off, mandatory_now, visibility)
            if code is not None:
                dropped.append((row, code))
                continue
            visible_count += 1
            if len(detail_rows) < MAX_ROWS:
                detail_rows.append(row)
        if dropped:
            rows = [row for row, _code in dropped]
            history = delivery._attempts(rows)
            for row, code in dropped:
                _record(
                    organization_id,
                    row,
                    len(history.get(row.pk, [])) + 1,
                    "GAVE_UP",
                    code,
                    report,
                )
    if not detail_rows:
        return

    overflow = visible_count - len(detail_rows)
    error_code = _send(
        sender,
        user,
        detail_rows,
        base_url,
        overflow=overflow,
        overflow_link=INBOX_LINK if overflow else None,
    )
    if error_code is None:
        report.emails += 1

    # Dropped rows now have a final event and fall out of _due. The remaining rows are the
    # complete visible group, including entries omitted from the bounded email detail list.
    remaining = due.filter(recipient_user_id=user_id, digest_due_at=due_at).order_by(
        "recorded_at", "id"
    )
    for chunk in _chunks(remaining):
        history, reopened = delivery._attempts(chunk), delivery._reopened(chunk)
        _attempt_group_rows(
            organization_id, chunk, history, reopened, error_code, max_attempts, report
        )


def send_digests(organization_id, sender, *, now=None, limit=50, max_attempts=None, base_url=None):
    """Send at most ``limit`` due digests, one per recipient and due instant; returns a report."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
        raise ValueError("limit must be an integer from 1 to 500")
    now = now or timezone.now()
    max_attempts = max_attempts or settings.CYA_NOTIFICATION_MAX_ATTEMPTS
    base_url = settings.CYA_PUBLIC_BASE_URL if base_url is None else base_url
    report = DigestReport()
    due = _due(organization_id, now)
    groups = list(
        due.values_list("recipient_user_id", "digest_due_at")
        .order_by("digest_due_at", "recipient_user_id")
        .distinct()[:limit]
    )
    for user_id, due_at in groups:
        event_types = set(
            due.filter(recipient_user_id=user_id, digest_due_at=due_at).values_list(
                "event_type", flat=True
            )
        )
        if any(recipients.fixed_daily(event_type) for event_type in event_types):
            user = (
                User.objects.filter(organization_id=organization_id, pk=user_id)
                .select_related("organization")
                .first()
            )
            _fixed_daily_group(
                organization_id,
                sender,
                user,
                due,
                user_id,
                due_at,
                base_url,
                max_attempts,
                report,
            )
            continue
        rows = list(
            due.filter(recipient_user_id=user_id, digest_due_at=due_at).order_by(
                "recorded_at", "id"
            )[:MAX_ROWS]
        )
        if not rows:
            continue
        history, reopened = delivery._attempts(rows), delivery._reopened(rows)
        user = (
            User.objects.filter(organization_id=organization_id, pk=user_id)
            .select_related("organization")
            .first()
        )
        events = {row.event_type for row in rows}
        keep = rows
        if user is not None and user.active:
            off = set(
                NotificationPref.objects.filter(
                    organization_id=organization_id,
                    user_id=user_id,
                    channel="EMAIL",
                    event_type__in=events,
                    enabled=False,
                ).values_list("event_type", flat=True)
            )
            mandatory_now = set(
                NotificationPolicy.objects.filter(
                    organization_id=organization_id,
                    channel="EMAIL",
                    event_type__in=events,
                    mandatory=True,
                ).values_list("event_type", flat=True)
            )
            visibility = _visibility_results(rows, user)
            keep = []
            for row in rows:
                code = _drop_code(row, user, off, mandatory_now, visibility)
                if code is None:
                    keep.append(row)
                    continue
                attempt = len(history.get(row.pk, [])) + 1
                _record(organization_id, row, attempt, "GAVE_UP", code, report)
        if not keep:
            continue
        error_code = _send(sender, user, keep, base_url)
        if error_code is None:
            report.emails += 1
        for row in keep:
            events_of = history.get(row.pk, [])
            current = [e for e in events_of if e.attempt_number > reopened.get(row.pk, 0)]
            outcome = delivery._outcome(error_code, len(current) + 1, max_attempts)
            _record(organization_id, row, len(events_of) + 1, outcome, error_code, report)
    return report
