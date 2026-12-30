"""The stored schedule of an asset's checklist, and the commands that change it (SPEC EQC-8).

A schedule is a line of revisions, each in force from its time until the next one's. A new revision
always takes effect later than the last one, so a change is refused while a later one still waits,
as for a checklist's versions. What a change does to checks that are already owed follows from the
history (``owed``); the page shows it first, and the command refuses when that is no longer so.
"""

from dataclasses import dataclass
from datetime import date, datetime, time
from itertools import islice, pairwise

from django.utils import timezone

from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandRefused, Plan
from cya.core.local_time import resolve_local
from cya.equipment_maintenance.changes import Change, effect_of, refuse_other_effect
from cya.equipment_maintenance.checklist_commands import _execute, _first, _lock_asset
from cya.equipment_maintenance.models import (
    FIRST_DATES,
    SCHEDULE_FIELDS,
    EquipmentChecklistOpen,
    EquipmentCheckSchedule,
)
from cya.equipment_maintenance.schedule_values import (
    ScheduleCommandRefused,
    build_schedule,
    schedule_columns,
    schedule_of,
)
from cya.maintenance.check_schedule import LAST_INSTANT, due_times

MAX_REASON = 2_000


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


@dataclass(frozen=True)
class _Revision:
    """The next revision of a schedule: valid now, but not written yet."""

    organization_id: str
    asset_id: str
    checklist_id: str
    latest: EquipmentCheckSchedule | None
    number: int
    effective: datetime | None  # None is at once
    event: str
    columns: dict

    def at(self, now, user):
        """The row, as from ``now``. Refuses a time that the history no longer allows."""
        at = self.effective or now
        if at < now:
            raise ScheduleCommandRefused("EFFECTIVE_TIME_IN_PAST", "effective_at")
        if self.latest is not None and at <= self.latest.effective_at:
            raise ScheduleCommandRefused("SCHEDULED_CHANGE_BLOCKS_EARLIER", "effective_at")
        return EquipmentCheckSchedule(
            organization_id=self.organization_id,
            checklist_id=self.checklist_id,
            asset_id=self.asset_id,
            revision=self.number,
            prior_id=self.latest.id if self.latest else None,
            event=self.event,
            effective_at=at,
            recorded_at=now,
            actor_user=user,
            **self.columns,
        )

    def change(self, row):
        """The Change that this row makes, whenever it is that the command runs."""
        asked = {
            "event": self.event,
            "revision": self.number,
            "effective_at": self.effective and self.effective.isoformat(),
            **_snapshot(self.columns),
        }
        return Change(self.asset_id, self.checklist_id, row.effective_at, schedule=row, asked=asked)


def _next_revision(
    organization_id, asset_id, checklist_id, expected_revision, effective_at, row, *, lock
):
    """The _Revision of these values, or a refusal. ``row(latest, zone)`` gives its event and
    columns."""
    asset, checklist = _reference(asset_id, checklist_id, expected_revision)
    _lock_asset(organization_id, asset, lock=lock)
    opened = _first(EquipmentChecklistOpen, lock, organization_id=organization_id, asset_id=asset)
    if opened is None or str(opened.checklist_id) != checklist:
        raise CommandRefused("CHECKLIST_ENDED_OR_CHANGED")
    rows = revisions(organization_id, checklist, lock=lock)
    if expected_revision != len(rows):
        raise CommandRefused("STALE_CHECK_SCHEDULE")
    latest = rows[-1] if rows else None
    zone = _first(Organization, lock, pk=organization_id).station_zone
    effective = _effective(effective_at, zone)
    event, columns = row(latest, zone)
    return _Revision(
        organization_id, asset, checklist, latest, len(rows) + 1, effective, event, columns
    )


def _change(
    *,
    command_type,
    intent,
    asset_id,
    checklist_id,
    expected_revision,
    effective_at,
    row,
    effect,
    preview,
    context,
):
    """Add one revision, or with ``preview`` only say what that would do to what is owed."""
    organization_id = str(context["organization_id"])
    values = (asset_id, checklist_id, expected_revision, effective_at, row)
    if preview:
        found = _next_revision(organization_id, *values, lock=False)
        now = timezone.now()
        change = found.change(found.at(now, context["user"]))
        return effect_of(organization_id, change, now)

    def build(_actor):
        found = _next_revision(organization_id, *values, lock=True)
        asset, checklist, latest = found.asset_id, found.checklist_id, found.latest
        revision, event, columns = found.number, found.event, found.columns
        effective = found.effective

        def apply(receipt, actor):
            new = found.at(receipt.recorded_at, actor.user)
            refuse_other_effect(organization_id, found.change(new), receipt.recorded_at, effect)
            new.command = receipt
            new.save(force_insert=True)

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
            "effect": effect,
            **intent,
        },
        build=build,
        changes_what_is_owed=True,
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
    effect=None,
    preview=False,
    **context,
):
    """Give the asset's checklist this schedule, at once or from a later local time.

    ``expected_revision`` is the last revision that the person saw, 0 for none. ``preview`` changes
    nothing and answers the effect on what is owed; ``effect`` is the digest of the one shown.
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
        effect=effect,
        preview=preview,
        context=context,
    )


def _whole_numbers(values):
    return isinstance(values, (list, tuple)) and all(type(value) is int for value in values)


def end_check_schedule(
    *,
    asset_id,
    checklist_id,
    expected_revision,
    reason,
    effective_at=None,
    effect=None,
    preview=False,
    **context,
):
    """End the schedule with a reason, at once or from a later local time. It may be set again.

    ``effect`` and ``preview`` are as for ``set_check_schedule``.
    """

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
        effect=effect,
        preview=preview,
        context=context,
    )
