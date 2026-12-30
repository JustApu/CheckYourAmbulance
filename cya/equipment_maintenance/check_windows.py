"""When a schedule's windows open, over all its revisions (SPEC §11.12 EQC-8, EQC-9, #838, #839).

One definition serves what is owed, until when a check counts as late, and what is Missed:

    A window of a revision opens at the later of its calculated opening and the moment that the
    revision takes effect. It counts only if that is before the next revision takes effect.

Nothing here reads the database or the clock: ``rows`` are the checklist's revisions, in order.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from itertools import pairwise
from zoneinfo import ZoneInfo

from cya.equipment_maintenance.schedule_values import schedule_of
from cya.maintenance.check_schedule import LAST_INSTANT, DueTime, due_times


@dataclass(frozen=True)
class Window:
    """One due time under one revision, open from ``opens_at``.

    ``until`` is when another revision takes effect at or before the due time, or None. From then
    on it is not owed; its opening still ended the due time before it.
    """

    schedule_id: str
    due: DueTime
    opens_at: datetime
    until: datetime | None


@dataclass(frozen=True)
class Limit:
    """Until when an unmet due time can be completed late; ``ended`` when its schedule ended then."""

    at: datetime
    ended: bool


def _from(row, following, start) -> Iterator[Window]:
    """The windows of one revision whose due times are at ``start`` or later."""
    if row.event != "SET":
        return
    until = following.effective_at if following else LAST_INSTANT
    for due in due_times(schedule_of(row), row.zone, row.effective_at, start, LAST_INSTANT):
        opens_at = max(due.opens_at, row.effective_at)
        if opens_at >= until:
            return
        yield Window(str(row.pk), due, opens_at, None if due.due_at < until else until)


def windows(rows, start: datetime, end: datetime) -> Iterator[Window]:
    """Every window that is due at ``start`` or later and opens at ``end`` or earlier, in order."""
    for row, following in pairwise([*rows, None]):
        for window in _from(row, following, start):
            if window.opens_at > end:
                break
            yield window


def _following(rows, schedule_id):
    """The revision with this id and those after it."""
    rows = list(rows)
    return rows[next(i for i, row in enumerate(rows) if str(row.pk) == str(schedule_id)) :]


def local_date(row, due_at: datetime) -> date:
    """The date of a due time of this revision, in the agency's zone at the time."""
    return due_at.astimezone(ZoneInfo(row.zone)).date()


def replaced_at(rows, schedule_id, due_at: datetime, *, checked=False) -> datetime | None:
    """When another schedule took the place of this due time, or None (EQC-9).

    That is when one takes effect at or before it. The same schedule in the agency's new time zone
    leaves a due time that has a check (``checked``) as it is (TIME-5). A schedule with the very
    same due time takes it over without a gap: until a run of the job has replaced the row, the row
    of the schedule before stands for it.
    """
    for row in _following(rows, schedule_id)[1:]:
        if row.effective_at > due_at or row.event != "SET":
            return None
        if checked and row.actor_user_id is None:
            continue
        same = due_times(schedule_of(row), row.zone, row.effective_at, due_at, due_at)
        if next(iter(same), None) is None:
            return row.effective_at
    return None


def late_limit(rows, schedule_id, due_at: datetime, opened_at: datetime) -> Limit | None:
    """When a due time that opened at ``opened_at`` can no longer be completed.

    That is the opening of the next window, under its own revision or a later one, or an earlier
    end of the schedule. None when neither is known: no later window is in the calendar. A due time
    that a change of time zone left as it was takes the place of the one of that date (TIME-5).
    """
    rows = _following(rows, schedule_id)
    date_of = local_date(rows[0], due_at)
    for row, following in pairwise([*rows, None]):
        if row.event != "SET":
            return Limit(row.effective_at, ended=True)
        own = str(row.pk) == str(schedule_id)
        for window in _from(row, following, due_at if own else row.effective_at):
            if own and window.due.due_at <= due_at:
                continue
            if row.effective_at <= due_at and local_date(row, window.due.due_at) == date_of:
                continue
            return Limit(max(window.opens_at, opened_at), ended=False)
    return None
