"""The stored schedule of an asset's checklist, and the commands that change it (SPEC EQC-8).

A schedule is a line of revisions, each in force from its time until the next one's. A new revision
always takes effect later than the last one, so a change is refused while a later one still waits,
as for a checklist's versions. What a change does to checks that are already owed is issue #839.
"""

from datetime import date, datetime, time
from itertools import islice, pairwise

from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandRefused, Plan
from cya.core.local_time import resolve_local
from cya.equipment_maintenance.checklist_commands import _execute, _lock_asset
from cya.equipment_maintenance.models import (
    FIRST_DATES,
    MAX_EVERY,
    SCHEDULE_FIELDS,
    EquipmentChecklistOpen,
    EquipmentCheckSchedule,
)
from cya.maintenance.check_schedule import (
    LAST_INSTANT,
    CheckSchedule,
    Repetition,
    ScheduleRefused,
    due_times,
)

MAX_REASON = 2_000


class ScheduleCommandRefused(CommandRefused):
    """A refusal that the page can place: ``field`` is the calculator's name for what is wrong."""

    def __init__(self, reason_code, field=None, message=""):
        super().__init__(reason_code, message)
        self.field = field


# Between a schedule and its row


def build_schedule(
    *, repeat, first_date, due_time, window_seconds, grace_seconds, weekdays=(), every=None
):
    """The schedule that EQC-8 allows with these values, or a refusal that names the field."""
    if type(first_date) is not date or not FIRST_DATES[0] <= first_date <= FIRST_DATES[1]:
        raise ScheduleCommandRefused("INVALID_CHECK_SCHEDULE", "first_date")
    if type(due_time) is not time or due_time.second or due_time.microsecond or due_time.fold:
        raise ScheduleCommandRefused("INVALID_CHECK_SCHEDULE", "due_time")
    if type(every) is int and every > max(MAX_EVERY.values()):
        raise ScheduleCommandRefused("INVALID_CHECK_SCHEDULE", "every")
    try:
        schedule = CheckSchedule(
            Repetition(first_date, repeat, tuple(weekdays), every),
            due_time,
            window_seconds,
            grace_seconds,
        )
    except ScheduleRefused as refusal:
        code = "SCHEDULE_OVERLAP" if refusal.code == "overlap" else "INVALID_CHECK_SCHEDULE"
        raise ScheduleCommandRefused(code, refusal.code, str(refusal)) from None
    except TypeError:
        raise ScheduleCommandRefused("INVALID_CHECK_SCHEDULE", "repeat") from None
    if every is not None and every > MAX_EVERY[repeat]:
        raise ScheduleCommandRefused("INVALID_CHECK_SCHEDULE", "every")
    return schedule


def schedule_columns(schedule, zone):
    """The columns of a revision that sets this schedule; issue #835 copies one with it."""
    repetition = schedule.repetition
    return {
        "repeat": repetition.repeat,
        "weekdays": sum(1 << day for day in repetition.weekdays) or None,
        "every": repetition.every,
        "first_date": repetition.first_date,
        "due_time": schedule.due_time,
        "window_seconds": schedule.window_seconds,
        "grace_seconds": schedule.grace_seconds,
        "zone": zone,
    }


def schedule_of(row):
    """The schedule that a revision sets, for the calculator."""
    days = tuple(day for day in range(7) if (row.weekdays or 0) >> day & 1)
    return CheckSchedule(
        Repetition(row.first_date, row.repeat, days, row.every),
        row.due_time,
        row.window_seconds,
        row.grace_seconds,
    )


# Reading


def revisions(organization_id, checklist_id, *, lock=False):
    """The checklist's revisions, the first one first."""
    rows = EquipmentCheckSchedule.objects.filter(
        organization_id=organization_id, checklist_id=checklist_id
    ).order_by("revision")
    return list(rows.select_for_update() if lock else rows)


def in_force(rows, at):
    """The revision in force at an instant: a set schedule, an end, or None before the first."""
    return next((row for row in reversed(rows) if row.effective_at <= at), None)


def next_due_times(rows, at, count):
    """The next due times from ``at`` on: at most ``count``, each one under its own revision.

    A revision owes nothing from the moment that the next one takes effect.
    """

    def every_due_time():
        for row, following in pairwise([*rows, None]):
            if row.event != "SET" or (following and following.effective_at <= at):
                continue
            until = following.effective_at if following else LAST_INSTANT
            for due in due_times(schedule_of(row), row.zone, row.effective_at, at, LAST_INSTANT):
                if due.due_at >= until:
                    break
                yield due

    return list(islice(every_due_time(), count))


# Changing


def _local_text(value):
    return value.isoformat() if isinstance(value, (date, time)) else value


def _snapshot(row_values):
    return {name: _local_text(value) for name, value in row_values.items()}


def _reference(asset_id, checklist_id, expected_revision):
    try:
        asset_id, checklist_id = canonical_id(asset_id), canonical_id(checklist_id)
    except (TypeError, ValueError):
        raise CommandRefused("INVALID_CHECKLIST_REFERENCE") from None
    if type(expected_revision) is not int or expected_revision < 0:
        raise CommandRefused("INVALID_SCHEDULE_REVISION")
    return asset_id, checklist_id


def _change(
    *, command_type, intent, asset_id, checklist_id, expected_revision, effective_at, row, context
):
    """Add one revision. ``row(latest, zone)`` gives its event and columns, or refuses."""
    organization_id = str(context["organization_id"])

    def build(_actor):
        asset, checklist = _reference(asset_id, checklist_id, expected_revision)
        _lock_asset(organization_id, asset)
        opened = (
            EquipmentChecklistOpen.objects.select_for_update()
            .filter(organization_id=organization_id, asset_id=asset)
            .first()
        )
        if opened is None or str(opened.checklist_id) != checklist:
            raise CommandRefused("CHECKLIST_ENDED_OR_CHANGED")
        rows = revisions(organization_id, checklist, lock=True)
        latest = rows[-1] if rows else None
        if expected_revision != len(rows):
            raise CommandRefused("STALE_CHECK_SCHEDULE")
        zone = Organization.objects.select_for_update().get(pk=organization_id).station_zone
        effective = _effective(effective_at, zone)
        event, columns = row(latest, zone)
        revision = len(rows) + 1

        def apply(receipt, actor):
            at = effective or receipt.recorded_at
            if at < receipt.recorded_at:
                raise ScheduleCommandRefused("EFFECTIVE_TIME_IN_PAST", "effective_at")
            if latest is not None and at <= latest.effective_at:
                raise ScheduleCommandRefused("SCHEDULED_CHANGE_BLOCKS_EARLIER", "effective_at")
            EquipmentCheckSchedule.objects.create(
                organization_id=organization_id,
                checklist_id=checklist,
                asset_id=asset,
                revision=revision,
                prior_id=latest.id if latest else None,
                event=event,
                effective_at=at,
                recorded_at=receipt.recorded_at,
                command=receipt,
                actor_user=actor.user,
                **columns,
            )

        about = {"asset_id": asset, "checklist_id": checklist}
        return Plan(
            response_body={"code": event, "checklist_id": checklist, "revision": revision},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=organization_id,
            prior_snapshot=latest
            and {
                "schema_version": 1,
                "values": {
                    **about,
                    "revision": latest.revision,
                    "event": latest.event,
                    **_snapshot({name: getattr(latest, name) for name in SCHEDULE_FIELDS}),
                },
            },
            new_snapshot={
                "schema_version": 1,
                "values": {
                    **about,
                    "revision": revision,
                    "event": event,
                    "effective_at": effective.isoformat() if effective else None,
                    **_snapshot(columns),
                },
            },
        )

    return _execute(
        user=context["user"],
        operation_id=context["operation_id"],
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        command_type=command_type,
        intent={
            "asset_id": asset_id,
            "checklist_id": checklist_id,
            "expected_revision": expected_revision,
            "effective_at": _local_text(effective_at),
            **intent,
        },
        build=build,
    )


def _effective(value, zone):
    """The instant of a local date and time in the agency's zone (TIME-3); None is at once."""
    if value is None:
        return None
    if (
        not isinstance(value, datetime)
        or value.tzinfo is not None
        or not FIRST_DATES[0] <= value.date() <= FIRST_DATES[1]
    ):
        raise ScheduleCommandRefused("INVALID_EFFECTIVE_TIME", "effective_at")
    return resolve_local(value.date(), value.time(), zone)


def set_check_schedule(
    *,
    asset_id,
    checklist_id,
    expected_revision,
    repeat,
    first_date,
    due_time,
    window_seconds,
    grace_seconds,
    weekdays=(),
    every=None,
    effective_at=None,
    **context,
):
    """Give the asset's checklist this schedule, at once or from a later local time.

    ``expected_revision`` is the last revision that the person saw, 0 for none.
    """
    values = {
        "repeat": repeat,
        "weekdays": sorted(weekdays) if _whole_numbers(weekdays) else weekdays,
        "every": every,
        "first_date": first_date,
        "due_time": due_time,
        "window_seconds": window_seconds,
        "grace_seconds": grace_seconds,
    }

    def row(latest, zone):
        columns = schedule_columns(build_schedule(**values), zone)
        if latest and latest.event == "SET":
            if all(getattr(latest, name) == value for name, value in columns.items()):
                raise CommandRefused("NO_CHANGE")
        return "SET", columns

    return _change(
        command_type="EQUIPMENT_CHECK_SCHEDULE_SET",
        intent=_snapshot(values),
        asset_id=asset_id,
        checklist_id=checklist_id,
        expected_revision=expected_revision,
        effective_at=effective_at,
        row=row,
        context=context,
    )


def _whole_numbers(values):
    return isinstance(values, (list, tuple)) and all(type(value) is int for value in values)


def end_check_schedule(
    *, asset_id, checklist_id, expected_revision, reason, effective_at=None, **context
):
    """End the schedule with a reason, at once or from a later local time. It may be set again."""

    def row(latest, _zone):
        text = reason.strip() if isinstance(reason, str) else ""
        if not text or len(text) > MAX_REASON or "\x00" in text:
            raise ScheduleCommandRefused("INVALID_REASON", "reason")
        if latest is None or latest.event != "SET":
            raise CommandRefused("NO_CHECK_SCHEDULE")
        return "ENDED", {"reason": text}

    return _change(
        command_type="EQUIPMENT_CHECK_SCHEDULE_END",
        intent={"reason": reason},
        asset_id=asset_id,
        checklist_id=checklist_id,
        expected_revision=expected_revision,
        effective_at=effective_at,
        row=row,
        context=context,
    )
