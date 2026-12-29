"""Who receives each notification event: documented defaults plus administrator overrides.

SPEC 13 NOT-1 and NOT-3, issue 14 (https://github.com/JustApu/CheckYourAmbulance/issues/14). The
default recipients are data, not code: default_recipients.json lists every event type, the
recipient kinds it can name ("available") and those on by default ("default"), as approved by the
owner on 2026-10-27 and 2026-11-01. An administrator turns any available kind on or off for one
event with a notification_recipient_rule row (commands.set_recipient_rule); without a row the
default applies. No event is mandatory here: mandatory delivery is notification_policy.

notify() is what a producing command calls from its Plan.apply. It resolves the effective kinds to
users and roles and hands them to enqueue, inside the command's transaction, so a failure to
resolve or write a notification rolls the command back (NOT-5: the outbox row is never the only
record, and a notification never changes operational data). Delivery happens after commit and its
failure never undoes the command. Named people who are no longer active users of the organization
are skipped rather than failing the command, and the person who caused the event is never told
about their own action.

Inventory events (SPEC IRP-1, issue #602) add two things, both flagged per event in the file:
"targets" lets an administrator name built-in roles, custom roles and users as further recipients
(notification_recipient_target, commands.set_recipient_target), and "digest" lets a user collect
the event's email into a daily or weekly digest. Their LOCATION_PERMISSION kind and the IAZ-5
visibility check every recipient must pass live with the producers, in cya.inventory.notices.
A named target that is inactive, or a custom role that was deleted, resolves to nobody but stays
listed so an administrator can see and remove it.
"""

import json
from functools import cache
from pathlib import Path

from cya.accounts.models import User
from cya.authorization.policy import Role
from cya.notifications import rules
from cya.notifications.enqueue import enqueue
from cya.notifications.models import (
    CHANNELS,
    RECIPIENT_KINDS,
    NotificationRecipientRule,
    NotificationRecipientTarget,
)
from cya.routing.registries import registered_hooks

DEFAULTS_FILE = Path(__file__).with_name("default_recipients.json")
ROLE_KINDS = {"SUPERVISORS": Role.SUPERVISOR.value, "ADMINISTRATORS": Role.ADMINISTRATOR.value}
PERSON_KINDS = ("ASSIGNEE", "REPORTER", "REQUESTER", "PARTICIPANTS", "PERSON", "VEHICLE_CREW")


@cache
def defaults():
    """{event_type: (available kinds, default kinds)} from the documented file, validated."""
    data = json.loads(DEFAULTS_FILE.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("events"), dict):
        raise ValueError("default_recipients.json is malformed")
    found = {}
    for event, entry in data["events"].items():
        rules.event_type(event)
        available, default = tuple(entry["available"]), tuple(entry["default"])
        if (
            not set(available) <= set(RECIPIENT_KINDS)
            or not set(default) <= set(available)
            or len(set(available)) != len(available)
        ):
            raise ValueError(f"default_recipients.json: bad recipients for {event}")
        found[event] = (available, default)
    return found


@cache
def _flags():
    """{event_type: (accepts named targets, may be collected into a digest, label)} (IRP-1,
    issue #602). An event without a label is named by its event type."""
    data = json.loads(DEFAULTS_FILE.read_text(encoding="utf-8"))
    found = {}
    for event, entry in data["events"].items():
        targets, digest = entry.get("targets", False), entry.get("digest", False)
        name = entry.get("label", event)
        if (
            not isinstance(targets, bool)
            or not isinstance(digest, bool)
            or not isinstance(name, str)
            or not name.strip()
        ):
            raise ValueError(f"default_recipients.json: bad flags for {event}")
        found[event] = (targets, digest, name)
    return found


def accepts_targets(event_type):
    """Whether an administrator may name roles, custom roles and users for this event."""
    return _flags().get(event_type, (False, False, event_type))[0]


@cache
def _channel_flags():
    """Per-event channels and fixed-daily email behavior, defaulting to SPEC 13 channels."""
    data = json.loads(DEFAULTS_FILE.read_text(encoding="utf-8"))
    found = {}
    for event, entry in data["events"].items():
        raw_channels = entry.get("channels", CHANNELS)
        available = tuple(raw_channels) if isinstance(raw_channels, (list, tuple)) else ()
        fixed_daily = entry.get("fixed_daily", False)
        raw_detail_fields = entry.get("digest_fields", [])
        detail_fields = tuple(raw_detail_fields) if isinstance(raw_detail_fields, list) else ()
        if (
            not available
            or not set(available) <= set(CHANNELS)
            or len(available) != len(set(available))
            or not isinstance(fixed_daily, bool)
            or (fixed_daily and available != ("EMAIL",))
            or not isinstance(raw_detail_fields, list)
            or (detail_fields and (not fixed_daily or "EMAIL" not in available))
            or any(
                not isinstance(field, str) or not field.isidentifier() for field in detail_fields
            )
        ):
            raise ValueError(f"default_recipients.json: bad channels for {event}")
        found[event] = (available, fixed_daily, detail_fields)
    return found


def available_channels(event_type):
    """The channels this event can use. Older event definitions allow both channels."""
    return _channel_flags().get(event_type, (CHANNELS, False, ()))[0]


def fixed_daily(event_type):
    """Whether email for this event always joins the next fixed daily digest."""
    return _channel_flags().get(event_type, (CHANNELS, False, ()))[1]


def digest_fields(event_type):
    """Safe, explicitly declared payload fields the digest may show for this event."""
    return _channel_flags().get(event_type, (CHANNELS, False, ()))[2]


def digestible(event_type):
    """Whether a user may collect this event's email into a daily or weekly digest."""
    return _flags().get(event_type, (False, False, event_type))[1] and not fixed_daily(event_type)


def label(event_type):
    """The event's name for people: its label, else its event type."""
    return _flags().get(event_type, (False, False, event_type))[2]


def known_event(event_type):
    event = rules.event_type(event_type)
    if event not in defaults():
        raise rules.NotificationError("unknown notification event", code="NOT_FOUND", status=404)
    return event


def available_kind(event_type, recipient):
    if recipient not in defaults()[event_type][0]:
        raise rules.NotificationError(
            "recipient is not available for this event", code="MALFORMED_REQUEST", status=400
        )
    return recipient


def effective_kinds(organization_id, event_type):
    """The recipient kinds on for this event: the default, then this organization's overrides."""
    available, default = defaults()[event_type]
    kinds = set(default)
    rows = NotificationRecipientRule.objects.filter(
        organization_id=organization_id, event_type=event_type
    ).values_list("recipient", "enabled")
    for recipient, enabled in rows:
        if recipient in available:
            (kinds.add if enabled else kinds.discard)(recipient)
    return kinds


def configuration(organization_id):
    """Every event with its available kinds, the default and the effective recipients."""
    from cya.routing.modules import notification_events

    visible_events = notification_events(organization_id)
    overrides = {}
    for event, recipient, enabled in NotificationRecipientRule.objects.filter(
        organization_id=organization_id
    ).values_list("event_type", "recipient", "enabled"):
        overrides.setdefault(event, {})[recipient] = enabled
    result = []
    for event, (available, default) in sorted(defaults().items()):
        if event not in visible_events:
            continue
        own = {k: v for k, v in overrides.get(event, {}).items() if k in available}
        on = (set(default) | {k for k, v in own.items() if v}) - {
            k for k, v in own.items() if not v
        }
        result.append(
            {
                "event_type": event,
                "available": list(available),
                "default": list(default),
                "overrides": [{"recipient": k, "enabled": v} for k, v in sorted(own.items())],
                "recipients": [k for k in available if k in on],
            }
        )
    return result


def target_user_ids(organization_id, event_type):
    """Active users named by this event's enabled targets (IRP-1, issue #602), as strings.

    A built-in role target names its current holders, a custom role target the current members
    of an active custom role, and a user target that user while active. A retired custom role
    or an inactive user names nobody; the target stays listed for the administrator.
    """
    from cya.authorization.persistence import current_custom_role_ids, current_role_codes

    rows = list(
        NotificationRecipientTarget.objects.filter(
            organization_id=organization_id, event_type=event_type, enabled=True
        ).select_related("custom_role")
    )
    roles = {row.built_in_role for row in rows if row.kind == "ROLE"}
    customs = {
        str(row.custom_role_id)
        for row in rows
        if row.kind == "CUSTOM_ROLE" and row.custom_role.active
    }
    named = {str(row.user_id) for row in rows if row.kind == "USER"}
    candidates = User.objects.filter(organization_id=organization_id, active=True)
    found = (
        {str(pk) for pk in candidates.filter(pk__in=named).values_list("pk", flat=True)}
        if named
        else set()
    )
    if roles or customs:
        for user in candidates.select_related("organization").order_by("id").iterator():
            if str(user.pk) in found:
                continue
            if (roles and roles & set(current_role_codes(user))) or (
                customs and customs & current_custom_role_ids(user)
            ):
                found.add(str(user.pk))
    return found


def _target_values(row):
    """One target as the administrator sees it; ``active`` is False for an inert target."""
    if row.kind == "ROLE":
        reference, name, active = row.built_in_role, row.built_in_role, True
    elif row.kind == "CUSTOM_ROLE":
        reference, name = str(row.custom_role_id), row.custom_role.name
        active = row.custom_role.active
    else:
        reference, name, active = str(row.user_id), row.user.display_name, row.user.active
    return {"kind": row.kind, "reference": reference, "name": name, "active": active}


def target_configuration(organization_id):
    """Every visible event that accepts targets, with its enabled targets, inert ones included."""
    from cya.routing.modules import notification_events

    visible = notification_events(organization_id)
    rows = (
        NotificationRecipientTarget.objects.filter(organization_id=organization_id, enabled=True)
        .select_related("custom_role", "user")
        .order_by("event_type", "kind", "id")
    )
    by_event = {}
    for row in rows:
        by_event.setdefault(row.event_type, []).append(_target_values(row))
    return [
        {"event_type": event, "targets": by_event.get(event, [])}
        for event in sorted(defaults())
        if event in visible and accepts_targets(event)
    ]


def _crew(receipt, vehicle_id):
    if not vehicle_id:
        return []
    return registered_hooks("NOTIFICATION_RECIPIENTS")["VEHICLE_CREW"](receipt, vehicle_id)


def notify(
    receipt,
    *,
    event_type,
    source_event_type,
    source_event_id,
    deep_link,
    payload,
    actor_user_id=None,
    assignee_id=None,
    reporter_id=None,
    requester_id=None,
    participant_ids=(),
    person_id=None,
    crew_vehicle_id=None,
    allowed=None,
):
    """Enqueue event_type for its effective recipients inside the causing command's transaction.

    The person arguments say who those kinds mean for this event; a kind left unset names nobody.
    VEHICLE_CREW is the current crew of crew_vehicle_id when the event is recorded (SPEC 15.4
    ASG-7), read after the causing command wrote its own changes.
    ``allowed`` is for an event whose audience a module decides by its own groups (NOT-9): it maps
    SUPERVISORS and ADMINISTRATORS to the people they are here, in place of the roles, and SEES to
    everyone who may be told. A named person who is not in SEES is skipped.
    Returns the outbox rows written (none when every recipient is off, inactive or the actor).
    """
    event = known_event(event_type)
    kinds = effective_kinds(receipt.organization_id, event)
    people = {
        "ASSIGNEE": [assignee_id],
        "REPORTER": [reporter_id],
        "REQUESTER": [requester_id],
        "PARTICIPANTS": list(participant_ids),
        "PERSON": [person_id],
        "VEHICLE_CREW": _crew(receipt, crew_vehicle_id) if "VEHICLE_CREW" in kinds else [],
    }
    named = {str(p) for kind in PERSON_KINDS if kind in kinds for p in people[kind] if p}
    active = {
        str(pk)
        for pk in User.objects.filter(
            organization_id=receipt.organization_id, pk__in=named, active=True
        ).values_list("pk", flat=True)
    }
    roles = sorted(ROLE_KINDS[k] for k in kinds if k in ROLE_KINDS)
    if allowed is not None:
        roles = []
        active = (active & allowed["SEES"]).union(*(allowed[k] for k in kinds if k in ROLE_KINDS))
    if not active and not roles:
        return []
    return enqueue(
        receipt,
        source_event_type=source_event_type,
        source_event_id=str(source_event_id),
        event_type=event,
        template_key=event,
        payload=payload,
        deep_link=deep_link,
        roles=roles,
        user_ids=sorted(active),
        exclude_user_ids={str(actor_user_id)} if actor_user_id else (),
    )
