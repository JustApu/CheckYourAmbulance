"""An equipment check schedule as the values that a form, a row or a draft gives (SPEC EQC-8).

A template and the draft of a first checklist keep a schedule as JSON, checked by the same
function as a revision's columns. A template's has no first date: it is chosen when the template
is applied (EQC-6).
"""

from datetime import date, time
from types import SimpleNamespace

from cya.core.audit_commands import CommandRefused
from cya.equipment_maintenance.models import FIRST_DATES, MAX_EVERY
from cya.maintenance.check_schedule import CheckSchedule, Repetition, ScheduleRefused

# A template's months are checked as if they counted from this date. How few days can lie between two
# due dates depends a little on the real one, so applying checks the schedule again.
NO_FIRST_DATE = date(2001, 1, 1)


class ScheduleCommandRefused(CommandRefused):
    """A refusal that the page can place: ``field`` is the calculator's name for what is wrong."""

    def __init__(self, reason_code, field=None, message=""):
        super().__init__(reason_code, message)
        self.field = field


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
    """The columns of a revision that sets this schedule."""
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


def schedule_json(schedule, *, first_date=True):
    """The schedule for a JSON column; a template's leaves out the first date."""
    repetition = schedule.repetition
    values = {
        "repeat": repetition.repeat,
        "weekdays": sorted(repetition.weekdays),
        "every": repetition.every,
        "due_time": schedule.due_time.isoformat(),
        "window_seconds": schedule.window_seconds,
        "grace_seconds": schedule.grace_seconds,
    }
    return {**values, "first_date": repetition.first_date.isoformat()} if first_date else values


def schedule_from_json(values, first_date=None):
    """The schedule of a JSON column, with this first date in place of its own if one is given."""
    own = values.get("first_date")
    return build_schedule(
        **{
            **values,
            "first_date": first_date or (date.fromisoformat(own) if own else NO_FIRST_DATE),
            "due_time": time.fromisoformat(values["due_time"]),
        }
    )


def as_row(schedule):
    """The schedule with the columns of a revision, for the pages that describe one."""
    return SimpleNamespace(event="SET", **schedule_columns(schedule, None))
