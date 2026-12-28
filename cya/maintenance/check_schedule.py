"""Pure due times of an asset's checklist schedule (SPEC 22.0.0, §11.12 EQC-8; TIME-2, TIME-3).

A schedule repeats every day, on chosen days of the week, or every set number of days or months
counted from its first date. This module turns it into due instants with their windows. It has no
persistence, authorization, module-gating, or Django dependencies.

Callers bound the first date and ``every`` to values the application's fields permit, and pass the
agency's zone: a schedule keeps its local time when the zone changes (TIME-5). What is owed for a
due time, and what a change of schedule does to it, is decided elsewhere (EQC-9).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from itertools import pairwise
from math import gcd
from typing import Literal
from zoneinfo import ZoneInfo

from cya.maintenance.due_state import TimeInterval, _add_time

Repeat = Literal["daily", "days_of_week", "days", "months"]

HOUR, DAY = 3600, 86_400
MAX_SECONDS = 2_147_483_647
# The Gregorian calendar repeats exactly after 400 years.
CYCLE_MONTHS, CYCLE_DAYS = 4_800, 146_097
FIRST_INSTANT = datetime.min.replace(tzinfo=UTC)
LAST_INSTANT = datetime.max.replace(tzinfo=UTC)


class ScheduleRefused(ValueError):
    """A schedule that EQC-8 does not allow; ``code`` names the rule for the page's message."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Repetition:
    """The dates of a schedule: on ``first_date`` or after it, never before.

    ``weekdays`` (Monday is 0) belongs to *days_of_week*, and ``every`` to *days* and *months*.
    """

    first_date: date
    repeat: Repeat
    weekdays: tuple[int, ...] = ()
    every: int | None = None

    def __post_init__(self):
        if type(self.first_date) is not date:
            raise ScheduleRefused("first_date", "A schedule needs a first date")
        if self.repeat not in ("daily", "days_of_week", "days", "months"):
            raise ScheduleRefused("repeat", "Unknown repetition")
        days = self.weekdays
        if not isinstance(days, tuple) or any(type(d) is not int or not 0 <= d <= 6 for d in days):
            raise ScheduleRefused("weekdays", "Days of the week are whole numbers from 0 to 6")
        if bool(days) != (self.repeat == "days_of_week") or len(set(days)) != len(days):
            raise ScheduleRefused("weekdays", "Only chosen days of the week take days, each once")
        if self.repeat in {"days", "months"}:
            if type(self.every) is not int or self.every < 1:
                raise ScheduleRefused("every", "The number of days or months must be 1 or more")
        elif self.every is not None:
            raise ScheduleRefused("every", "Only a number of days or months takes a number")


@dataclass(frozen=True)
class CheckSchedule:
    """One schedule: its dates, the local time that a check is due, its window and its grace."""

    repetition: Repetition
    due_time: time
    window_seconds: int
    grace_seconds: int

    def __post_init__(self):
        if not isinstance(self.repetition, Repetition):
            raise ScheduleRefused("repetition", "A schedule needs its dates")
        if not isinstance(self.due_time, time) or self.due_time.tzinfo is not None:
            raise ScheduleRefused("due_time", "The due time is a local time of day")
        for code in ("window_seconds", "grace_seconds"):
            seconds = getattr(self, code)
            if type(seconds) is not int or not 0 <= seconds <= MAX_SECONDS:
                raise ScheduleRefused(code, "The window and the grace are whole seconds, 0 or more")
        gap = fewest_days(self.repetition) * DAY
        # Both ends of a window count as on time (SCH-1), so touching is already an overlap.
        if self.window_seconds + self.grace_seconds >= gap:
            raise ScheduleRefused("overlap", "The grace would reach the next window")


@dataclass(frozen=True)
class DueTime:
    """One due time, in UTC. A check is on time from ``opens_at`` to ``grace_until``, inclusive.

    ``next_opens_at`` is when this schedule's next window opens: a check made then or later counts
    for the next due time (EQC-9). It is None only at the end of the calendar.

    ``grace_until`` is before ``due_at`` in one case: a clock change brings the next window forward
    past this due time, which needs a window almost as long as the time between two due times.
    """

    due_date: date
    due_at: datetime
    opens_at: datetime
    grace_until: datetime
    next_opens_at: datetime | None


def fewest_days(repetition: Repetition) -> int:
    """The fewest calendar days between two due dates that follow each other."""
    if repetition.repeat == "daily":
        return 1
    if repetition.repeat == "days":
        return repetition.every
    if repetition.repeat == "months":
        first = repetition.first_date
        return _fewest_days_of_months(
            first.year * 12 + first.month - 1, first.day, repetition.every
        )
    days = sorted(repetition.weekdays)
    return min(later - earlier for earlier, later in pairwise([*days, days[0] + 7]))


def starting_window(repetition: Repetition) -> int:
    """The seconds that the window and the grace each start with; the user may change them."""
    days = fewest_days(repetition)
    if days <= 2:
        return HOUR
    return DAY if days <= 13 else 3 * DAY


def due_times(
    schedule: CheckSchedule, zone: str, effective_at: datetime, start: datetime, end: datetime
) -> Iterator[DueTime]:
    """Yield the due times from ``start`` to ``end``, inclusive, in order.

    None is before ``effective_at``: a schedule owes nothing for earlier times.
    """
    start, end = max(_utc(start), _utc(effective_at)), _utc(end)
    for due in _from(schedule, ZoneInfo(zone), start):
        if due.due_at > end:
            return
        yield due


def first_due_time(schedule: CheckSchedule, zone: str, at: datetime) -> DueTime | None:
    """The first due time at or after ``at``, or None at the end of the calendar."""
    return next(_from(schedule, ZoneInfo(zone), _utc(at)), None)


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("An aware datetime is required")
    return value.astimezone(UTC)


def _from(schedule: CheckSchedule, zone: ZoneInfo, start: datetime) -> Iterator[DueTime]:
    window = timedelta(seconds=schedule.window_seconds)
    grace = timedelta(seconds=schedule.grace_seconds)
    current = None
    for day, due_at in _instants(schedule, zone, start):
        if current is not None:
            opens = _earlier(due_at, window)
            until = min(_later(current[1], grace), opens - timedelta.resolution)
            yield DueTime(*current, _earlier(current[1], window), until, opens)
        current = (day, due_at)
    if current is not None:
        opens = _earlier(current[1], window)
        yield DueTime(*current, opens, _later(current[1], grace), None)


def _earlier(instant: datetime, by: timedelta) -> datetime:
    """``instant`` moved earlier, but not past the first instant that a datetime can hold."""
    return instant - min(by, instant - FIRST_INSTANT)


def _later(instant: datetime, by: timedelta) -> datetime:
    """``instant`` moved later, but not past the last instant that a datetime can hold."""
    return instant + min(by, LAST_INSTANT - instant)


def _instants(
    schedule: CheckSchedule, zone: ZoneInfo, start: datetime
) -> Iterator[tuple[date, datetime]]:
    """Yield each due date with its instant, from ``start`` on, each instant once."""
    # Three days before the UTC date covers every offset, and a date that a zone skipped
    # (Pacific/Apia, 2011).
    earliest = start.toordinal() - 3
    previous = None
    for day in _dates(schedule.repetition, earliest):
        try:
            due_at = _instant(day, schedule.due_time, zone)
        except OverflowError:
            # The first morning of the calendar, east of UTC, has no instant, and neither has its
            # last evening, west of UTC.
            continue
        # A skipped date's due time falls on the next date's first instant, which may be due too.
        if due_at >= start and due_at != previous:
            previous = due_at
            yield day, due_at


def _dates(repetition: Repetition, earliest: int) -> Iterator[date]:
    """Yield the due dates in order, from the ordinal ``earliest`` on."""
    first = repetition.first_date.toordinal()
    earliest = max(earliest, first)
    if repetition.repeat == "months":
        yield from _month_dates(repetition, date.fromordinal(earliest))
        return
    step = repetition.every if repetition.repeat == "days" else 1
    begin = earliest + (first - earliest) % step
    for ordinal in range(begin, date.max.toordinal() + 1, step):
        day = date.fromordinal(ordinal)
        if repetition.repeat != "days_of_week" or day.weekday() in repetition.weekdays:
            yield day


def _month_dates(repetition: Repetition, earliest: date) -> Iterator[date]:
    """Each date counts from the first one, so a short month never shifts later dates (MRL-6)."""
    first, every = repetition.first_date, repetition.every
    months = (earliest.year - first.year) * 12 + earliest.month - first.month
    last = (date.max.year - first.year) * 12 + date.max.month - first.month
    for passed in range(months // every * every, last + 1, every):
        day = _add_time(first, TimeInterval(passed, "months"))
        if day >= earliest:
            yield day


def _instant(day: date, due_time: time, zone: ZoneInfo) -> datetime:
    """The UTC instant of a local time (TIME-3).

    A time that occurs twice is its first occurrence. One that a clock change skips is the first
    instant after the gap: its two readings (PEP 495) are on either side of the change.
    """
    local = datetime.combine(day, due_time)
    readings = sorted(local.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1))
    for instant in readings:
        if instant.astimezone(zone).replace(tzinfo=None) == local:
            return instant
    before, after = readings
    while after - before > timedelta.resolution:
        middle = before + (after - before) // 2
        if middle.astimezone(zone).replace(tzinfo=None) >= local:
            after = middle
        else:
            before = middle
    return after


@lru_cache(maxsize=256)
def _fewest_days_of_months(first_month: int, day: int, every: int) -> int:
    """The shortest step of a fixed calendar, over the whole cycle in which its dates repeat."""
    steps = CYCLE_MONTHS // gcd(CYCLE_MONTHS, every)
    dates = [_month_ordinal(first_month + step * every, day) for step in range(steps + 1)]
    return min(later - earlier for earlier, later in pairwise(dates))


def _month_ordinal(month: int, day: int) -> int:
    """The ordinal of ``day``, or of the month's last day, ``month`` months after January of year 0.

    It also works beyond the last year that a date can hold. Year 2000 stands for year 0.
    """
    cycles, months = divmod(month, CYCLE_MONTHS)
    in_cycle = _add_time(date(2000, 1, day), TimeInterval(months, "months"))
    return in_cycle.toordinal() + cycles * CYCLE_DAYS
