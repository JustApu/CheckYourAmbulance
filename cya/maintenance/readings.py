"""Commands for readings entered in Vehicle maintenance (SPEC 19.0.0 MTR-1 to MTR-3, issue #808).

Each needs the module's *record work* permission and holds the vehicle's row, which every other
writer of readings takes first. What a reading is compared with, and the rows written, belong to
the module that keeps readings (cya.maintenance.vehicles).
"""

from datetime import UTC, datetime

from django.utils import timezone

from cya.authorization.backend import canonical_id
from cya.authorization.policy import Role
from cya.core.audit_commands import Plan
from cya.maintenance.models import DISTANCE_UNITS, FIRST_START
from cya.maintenance.rules import RuleRefused, _reason, _run, _snapshot, _tenths
from cya.maintenance.vehicles import (
    ReadingRefused,
    plan_correction,
    plan_invalidation,
    plan_readings,
    vehicles,
)
from cya.routing.modules import VEHICLE_MAINTENANCE

GROUP = "record_work"
KINDS = ("odometer", "hours")

READING_RECORD = "MAINTENANCE_READING_RECORD"
READING_CORRECT = "MAINTENANCE_READING_CORRECT"
READING_REPLACE = "MAINTENANCE_READING_REPLACE"
# The same event and receipt as on the inspection side (ODO-5); only the way in differs.
READING_INVALIDATE = "READING_INVALIDATION"


def _value(value, field):
    try:
        return _tenths(value, field)
    except RuleRefused:
        raise ReadingRefused("INVALID_READING", field) from None


def _explained(value):
    try:
        return _reason(value, required=True)
    except RuleRefused:
        raise ReadingRefused("REASON_REQUIRED", "reason") from None


def clean_readings(readings):
    """{"odometer": (value, unit), "hours": (value, "h")} from (value, unit) and a value."""
    if not isinstance(readings, dict) or not readings or not set(readings) <= set(KINDS):
        raise ReadingRefused("INVALID_READING")
    cleaned = {}
    if "odometer" in readings:
        entry = readings["odometer"]
        if not isinstance(entry, tuple) or len(entry) != 2 or entry[1] not in DISTANCE_UNITS:
            raise ReadingRefused("INVALID_READING", "odometer")
        cleaned["odometer"] = (_value(entry[0], "odometer"), entry[1])
    if "hours" in readings:
        cleaned["hours"] = (_value(readings["hours"], "hours"), "h")
    return cleaned


def clean_confirm(confirm):
    if not isinstance(confirm, (tuple, list)) or any(kind not in KINDS for kind in confirm):
        raise ReadingRefused("INVALID_READING", "confirm")
    return tuple(kind for kind in KINDS if kind in confirm)


def clean_instant(value, field):
    """A moment with a time zone, in UTC; whether it is past is decided under the lock."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.date() < FIRST_START:
        raise ReadingRefused("INVALID_TIME", field)
    return value.astimezone(UTC)


def hold_vehicle(organization_id, vehicle_id):
    """The vehicle with its row held, or a refusal; an inactive one may still get past records."""
    found = vehicles(organization_id, [vehicle_id], lock=True)
    if not found:
        raise ReadingRefused("VEHICLE_NOT_FOUND", "vehicle")
    return found[0]


def readings_text(readings):
    return {kind: [str(value), unit] for kind, (value, unit) in readings.items()}


def _instant_text(value):
    return None if value is None else value.isoformat()


def record_readings(*, vehicle_id, readings, taken_at=None, confirm=(), **context):
    """Add an odometer reading, engine hours, or both. Without ``taken_at`` it was taken now."""
    vehicle_id = str(canonical_id(vehicle_id))
    readings = clean_readings(readings)
    confirm = clean_confirm(confirm)
    taken_at = None if taken_at is None else clean_instant(taken_at, "taken_at")

    def prepare(actor):
        hold_vehicle(context["organization_id"], vehicle_id)
        now = timezone.now()
        plan = plan_readings(
            context["organization_id"],
            str(actor.user.pk),
            vehicle_id,
            readings,
            taken_at=taken_at or now,
            now=now,
            confirm=confirm,
        )
        return _plan("READING_RECORDED", vehicle_id, plan, now, readings, taken_at or now)

    request = {
        "vehicle_id": vehicle_id,
        "readings": readings_text(readings),
        "taken_at": _instant_text(taken_at),
        "confirm": list(confirm),
    }
    return _run(
        READING_RECORD,
        VEHICLE_MAINTENANCE,
        request,
        prepare,
        agency_lock=False,
        context=context,
        group=GROUP,
    )


def replace_readings(*, vehicle_id, replacing, readings, taken_at, reason, confirm=(), **context):
    """Give one's own reading the right time (MTR-3). ``replacing`` is {kind: reading id}.

    Odometer and engine hours entered together with the same wrong time are replaced together.
    """
    vehicle_id = str(canonical_id(vehicle_id))
    readings = clean_readings(readings)
    confirm = clean_confirm(confirm)
    taken_at = clean_instant(taken_at, "taken_at")
    reason = _explained(reason)
    if not isinstance(replacing, dict) or set(replacing) != set(readings):
        raise ReadingRefused("INVALID_READING", "replacing")
    replacing = {kind: str(canonical_id(root_id)) for kind, root_id in replacing.items()}

    def prepare(actor):
        hold_vehicle(context["organization_id"], vehicle_id)
        now = timezone.now()
        plan = plan_readings(
            context["organization_id"],
            str(actor.user.pk),
            vehicle_id,
            readings,
            taken_at=taken_at,
            now=now,
            confirm=confirm,
            replacing=replacing,
            reason=reason,
        )
        return _plan(
            "READING_REPLACED", vehicle_id, plan, now, readings, taken_at, replaced=replacing
        )

    request = {
        "vehicle_id": vehicle_id,
        "replacing": replacing,
        "readings": readings_text(readings),
        "taken_at": _instant_text(taken_at),
        "reason": reason,
        "confirm": list(confirm),
    }
    return _run(
        READING_REPLACE,
        VEHICLE_MAINTENANCE,
        request,
        prepare,
        agency_lock=False,
        context=context,
        group=GROUP,
    )


def correct_reading(
    *, vehicle_id, kind, reading_id, expected_tip_id, value, reason, confirm=False, **context
):
    """Correct the value of one's own maintenance reading. Its time and place stay (MTR-3)."""
    vehicle_id = str(canonical_id(vehicle_id))
    if not isinstance(kind, str) or kind not in KINDS or type(confirm) is not bool:
        raise ReadingRefused("INVALID_READING")
    reading_id, expected_tip_id = str(canonical_id(reading_id)), str(canonical_id(expected_tip_id))
    value = _value(value, kind)
    reason = _explained(reason)

    def prepare(actor):
        hold_vehicle(context["organization_id"], vehicle_id)
        now = timezone.now()
        plan = plan_correction(
            context["organization_id"],
            str(actor.user.pk),
            vehicle_id,
            kind,
            reading_id,
            expected_tip_id=expected_tip_id,
            value=value,
            confirm=(kind,) if confirm else (),
            reason=reason,
        )
        return _plan("READING_CORRECTED", vehicle_id, plan, now, {kind: (value, None)}, None)

    request = {
        "vehicle_id": vehicle_id,
        "kind": kind,
        "reading_id": reading_id,
        "expected_tip_id": expected_tip_id,
        "value": str(value),
        "reason": reason,
        "confirm": confirm,
    }
    return _run(
        READING_CORRECT,
        VEHICLE_MAINTENANCE,
        request,
        prepare,
        agency_lock=False,
        context=context,
        group=GROUP,
    )


def invalidate_reading(*, vehicle_id, kind, reading_id, reason, **context):
    """An Administrator ends another user's maintenance reading (ODO-5, MTR-3).

    The inspection-side command needs Ambulance checks, which the agency may not have.
    """
    vehicle_id, reading_id = str(canonical_id(vehicle_id)), str(canonical_id(reading_id))
    if not isinstance(kind, str) or kind not in KINDS:
        raise ReadingRefused("INVALID_READING")
    reason = _explained(reason)

    def prepare(actor):
        hold_vehicle(context["organization_id"], vehicle_id)
        plan = plan_invalidation(
            context["organization_id"],
            str(actor.user.pk),
            vehicle_id,
            kind,
            reading_id,
            reason=reason,
        )
        return _plan("READING_INVALIDATED", vehicle_id, plan, timezone.now(), {}, None)

    return _run(
        READING_INVALIDATE,
        VEHICLE_MAINTENANCE,
        {"vehicle_id": vehicle_id, "kind": kind, "reading_id": reading_id, "reason": reason},
        prepare,
        agency_lock=False,
        context=context,
        group="view",
        role=Role.ADMINISTRATOR,
    )


def _plan(code, vehicle_id, plan, now, readings, taken_at, *, replaced=None):
    values = {
        "vehicle_id": vehicle_id,
        "entries": plan.entries,
        "readings": {kind: str(value) for kind, (value, _unit) in readings.items()},
        "taken_at": _instant_text(taken_at),
        "confirmed": list(plan.confirmed),
        "replaced": replaced or {},
    }
    return Plan(
        response_body={"code": code, "vehicle_id": vehicle_id, "entries": plan.entries},
        apply=plan.apply,
        response_status=201,
        new_snapshot=_snapshot(values),
        recorded_at=now,
    )
