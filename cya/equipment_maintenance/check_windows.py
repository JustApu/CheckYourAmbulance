"""When a schedule's windows open, over all its revisions (SPEC §11.12 EQC-8, EQC-9, issue #838).

One definition serves what is owed, until when a check counts as late, and what is Missed:

    A window of a revision opens at the later of its calculated opening and the moment that the
    revision takes effect. It counts only if that is before the next revision takes effect.

Nothing here reads the database or the clock: ``rows`` are the checklist's revisions, in order.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise

from cya.equipment_maintenance.schedule_values import schedule_of
from cya.maintenance.check_schedule import LAST_INSTANT, DueTime, due_times


@dataclass(frozen=True)
class Window:
    """One due time under one revision, open from ``opens_at``.

    ``owed`` is False when another revision takes effect before the due time. Its opening still
    ended the due time before it.
    """

    schedule_id: str
    due: DueTime
    opens_at: datetime
    owed: bool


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
        yield Window(str(row.pk), due, opens_at, due.due_at < until)


def windows(rows, start: datetime, end: datetime) -> Iterator[Window]:
    """Every window that is due at ``start`` or later and opens at ``end`` or earlier, in order."""
    for row, following in pairwise([*rows, None]):
        for window in _from(row, following, start):
            if window.opens_at > end:
                break
            yield window


def late_limit(rows, schedule_id, due_at: datetime, opened_at: datetime) -> Limit | None:
    """When a due time that opened at ``opened_at`` can no longer be completed.

    That is the opening of the next window, under its own revision or a later one, or an earlier
    end of the schedule. None when neither is known: no later window is in the calendar.
    """
    rows = list(rows)
    index = next(i for i, row in enumerate(rows) if str(row.pk) == str(schedule_id))
    for row, following in pairwise([*rows[index:], None]):
        if row.event != "SET":
            return Limit(row.effective_at, ended=True)
        own = str(row.pk) == str(schedule_id)
        for window in _from(row, following, due_at if own else row.effective_at):
            if own and window.due.due_at <= due_at:
                continue
            return Limit(max(window.opens_at, opened_at), ended=False)
    return None
