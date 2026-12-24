"""The in-app inbox and the administrator's failure view: bounded reads, scoped server-side.

Every read filters on the caller's own user and organization; a caller never names another user.
Read marks live in the append-only notification_read table, so "unread" is the absence of a mark.
"""

from django.db.models import Exists, OuterRef

from cya.notifications.models import (
    NotificationOutbox,
    NotificationPolicy,
    NotificationPref,
    NotificationRead,
)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_SCAN = 1000  # rows looked at, newest first, when owners must re-check visibility


def _own(user):
    from cya.routing.modules import notification_events

    events = notification_events(user.organization_id)
    return NotificationOutbox.objects.filter(
        organization_id=user.organization_id, recipient_user_id=user.pk, channel="IN_APP"
    ).filter(event_type__in=events)


def _checks():
    """Event type to the owner's visibility check, for events whose owner registered one (IAZ-5)."""
    from cya.routing.registries import merged_set, registered_hooks

    hooks = registered_hooks("NOTIFICATION_VISIBILITY")
    return {
        event: hooks[owner]
        for event, owner in merged_set("NOTIFICATION_EVENTS").items()
        if owner in hooks
    }


def _visible(rows, user, limit):
    """Up to ``limit`` rows, newest first, that their owner still lets this user see, and whether
    more were left unread because ``MAX_SCAN`` rows had been looked at.

    A grant revoked after a notice was queued must expose nothing on a later read, so rows whose
    event has an owner check are re-checked now; the rest are returned as before.
    """
    checks = _checks()
    kept, scanned = [], 0
    for row in rows.order_by("-recorded_at", "-id").iterator(chunk_size=200):
        scanned += 1
        check = checks.get(row.event_type)
        if check is None or check(row, user):
            kept.append(row)
            if len(kept) == limit:
                return kept, False
        if scanned >= MAX_SCAN:
            return kept, True
    return kept, False


def inbox(user, *, limit=DEFAULT_LIMIT, unread_only=False):
    """The user's newest in-app items, newest first, with a read flag and a deep link."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be an integer from 1 to {MAX_LIMIT}")
    rows = _own(user).annotate(
        is_read=Exists(NotificationRead.objects.filter(outbox=OuterRef("pk")))
    )
    if unread_only:
        rows = rows.filter(is_read=False)
    found, capped = _visible(rows, user, limit + 1)
    return {
        "items": [
            {
                "id": str(row.pk),
                "event_type": row.event_type,
                "template_key": row.template_key,
                "payload": row.payload,
                "deep_link": row.deep_link,
                "mandatory": row.mandatory,
                "recorded_at": row.recorded_at,
                "read": row.is_read,
            }
            for row in found[:limit]
        ],
        "truncated": capped or len(found) > limit,
    }


def unread_summary(user):
    """(count, capped): the unread items the user may still see among the newest ``MAX_SCAN`` rows.

    When ``capped`` is true the count is a lower bound (the user has at least this many, and
    possibly more); a caller must show it as "N or more", never as exact.
    """
    read = NotificationRead.objects.filter(outbox=OuterRef("pk"))
    found, capped = _visible(_own(user).filter(~Exists(read)), user, MAX_SCAN)
    # Reaching the bound is itself the signal: at least this many, possibly more.
    return len(found), capped or len(found) >= MAX_SCAN


def unread_count(user):
    """Unread items the user may still see; a lower bound when ``unread_summary`` says capped."""
    return unread_summary(user)[0]


def preferences(user):
    """The caller's own optional switches; nothing about anyone else's."""
    from cya.routing.modules import notification_events

    rows = NotificationPref.objects.filter(
        organization_id=user.organization_id,
        user_id=user.pk,
        event_type__in=notification_events(user.organization_id),
    ).order_by("event_type", "channel")[: MAX_LIMIT + 1]
    return [
        {
            "event_type": row.event_type,
            "channel": row.channel,
            "enabled": row.enabled,
            "frequency": row.frequency,
        }
        for row in rows[:MAX_LIMIT]
    ]


def policies(organization_id):
    """Mandatory event/channel policy for the organization (administrator view)."""
    from cya.routing.modules import notification_events

    rows = NotificationPolicy.objects.filter(
        organization_id=organization_id,
        event_type__in=notification_events(organization_id),
    ).order_by("event_type", "channel")[:MAX_LIMIT]
    return [
        {"event_type": row.event_type, "channel": row.channel, "mandatory": row.mandatory}
        for row in rows
    ]
