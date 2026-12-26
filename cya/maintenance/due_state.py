"""Pure due-state calculation for maintenance rules (SPEC 19.0.0, §11.3–11.4).

Callers pass tenant-scoped, effective data. In particular, ``completed_work`` contains only
posted, non-voided work, and ``latest_readings`` contains the effective reading selected by the
meter-history owner for each unit. The caller converts instants to agency-local dates once.
This module has no persistence, authorization, module-gating, or Django dependencies.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from types import MappingProxyType
from typing import Literal

State = Literal["overdue", "due_soon", "unknown", "not_due"]
SubjectKind = Literal["vehicle", "equipment"]
TimeUnit = Literal["days", "weeks", "months", "years"]
UsageUnit = Literal["mi", "km", "engine_hours"]

DEFAULT_AGENCY_TIME_MARGIN_DAYS = 30
DEFAULT_AGENCY_USAGE_MARGINS: Mapping[UsageUnit, Decimal] = MappingProxyType(
    {
        "mi": Decimal("500"),
        "km": Decimal("800"),
        "engine_hours": Decimal("25"),
    }
)


@dataclass(frozen=True)
class TimeInterval:
    amount: int
    unit: TimeUnit
    warning_margin_days: int | None = None


@dataclass(frozen=True)
class UsageInterval:
    amount: Decimal
    unit: UsageUnit
    warning_margin: Decimal | None = None


Interval = TimeInterval | UsageInterval


@dataclass(frozen=True)
class MeterReading:
    value: Decimal
    unit: UsageUnit
    taken_on: date


@dataclass(frozen=True)
class StartingPoint:
    on: date
    readings: tuple[MeterReading, ...] = ()


@dataclass(frozen=True)
class CompletedWork:
    """One effective posted completion, ordered by performed date and stable caller key."""

    performed_on: date
    order_key: str
    readings: tuple[MeterReading, ...] = ()


@dataclass(frozen=True)
class MaintenanceRule:
    """The current rule version and its original or explicitly restarted starting point."""

    subject_kind: SubjectKind
    starting_point: StartingPoint
    intervals: tuple[Interval, ...]
    fixed_calendar: bool = False


@dataclass(frozen=True)
class PartResult:
    state: State
    kind: Literal["time", "usage"]
    unit: str
    due_on: date | None = None
    due_value: Decimal | None = None
    current_value: Decimal | None = None
    reading_on: date | None = None
    counted_from: date | None = None
    counted_from_value: Decimal | None = None
    warning_margin: Decimal | None = None
    unknown_reason: str | None = None
    next_action: str | None = None


@dataclass(frozen=True)
class RuleResult:
    state: State
    parts: tuple[PartResult, ...]


def calculate_due_state(
    rule: MaintenanceRule,
    completed_work: tuple[CompletedWork, ...] | list[CompletedWork],
    latest_readings: Mapping[UsageUnit, MeterReading | None],
    as_of: date,
    *,
    agency_time_margin_days: int = DEFAULT_AGENCY_TIME_MARGIN_DAYS,
    agency_usage_margins: Mapping[UsageUnit, Decimal] = DEFAULT_AGENCY_USAGE_MARGINS,
) -> RuleResult:
    """Return derived interval-part and aggregate states for one current rule version.

    Work before the starting point or after ``as_of`` is ignored. Same-day work is ordered by its
    unique ``order_key``. Fixed-calendar occurrences always derive from the original anchor,
    while rolling intervals use the latest applicable completion date. Callers must bound
    interval sizes to values the application's date fields permit before calling this function.
    """
    _validate_inputs(
        rule,
        completed_work,
        latest_readings,
        as_of,
        agency_time_margin_days,
        agency_usage_margins,
    )
    work = sorted(
        (item for item in completed_work if rule.starting_point.on <= item.performed_on <= as_of),
        key=lambda item: (item.performed_on, item.order_key),
    )

    parts = tuple(
        _calculate_time_part(
            interval,
            rule.starting_point.on,
            work,
            as_of,
            rule.fixed_calendar,
            agency_time_margin_days,
        )
        if isinstance(interval, TimeInterval)
        else _calculate_usage_part(
            interval,
            rule.starting_point,
            work,
            _latest_reading_for_unit(latest_readings, interval.unit),
            agency_usage_margins.get(interval.unit),
        )
        for interval in rule.intervals
    )
    priority: tuple[State, ...] = ("overdue", "due_soon", "unknown", "not_due")
    overall = next(state for state in priority if any(part.state == state for part in parts))
    return RuleResult(state=overall, parts=parts)


def validate_rule_warning_margin(interval: Interval) -> None:
    """Refuse a rule-owned margin that is not strictly shorter than its interval.

    Rule-write commands should call this function before saving a version. The calculator also
    calls it so invalid historical or imported rule data fails closed. Agency margins have a
    separate half-interval fallback and are not checked here.
    """
    if isinstance(interval, TimeInterval):
        if interval.warning_margin_days is None:
            return
        if (
            not isinstance(interval.amount, int)
            or isinstance(interval.amount, bool)
            or interval.amount < 1
        ):
            raise ValueError("time interval must be a positive whole number")
        if interval.unit not in {"days", "weeks", "months", "years"}:
            raise ValueError(f"unsupported time unit: {interval.unit}")
        if (
            not isinstance(interval.warning_margin_days, int)
            or isinstance(interval.warning_margin_days, bool)
            or interval.warning_margin_days < 0
        ):
            raise ValueError("rule time warning margin must be a non-negative whole number")
        shortest_days = _shortest_time_interval_days(interval)
        if interval.warning_margin_days >= shortest_days:
            raise ValueError("rule time warning margin must be shorter than its interval")
        return

    if isinstance(interval, UsageInterval):
        if interval.warning_margin is None:
            return
        if (
            not isinstance(interval.amount, Decimal)
            or not interval.amount.is_finite()
            or interval.amount <= 0
        ):
            raise ValueError("usage interval must be a positive finite decimal")
        if (
            not isinstance(interval.warning_margin, Decimal)
            or not interval.warning_margin.is_finite()
            or interval.warning_margin < 0
        ):
            raise ValueError("rule usage warning margin must be a finite non-negative decimal")
        if interval.warning_margin >= interval.amount:
            raise ValueError("rule usage warning margin must be shorter than its interval")
        return

    raise ValueError("unsupported maintenance interval")


def _shortest_time_interval_days(interval: TimeInterval) -> int:
    if interval.unit == "days":
        return interval.amount
    if interval.unit == "weeks":
        return interval.amount * 7
    months = interval.amount if interval.unit == "months" else interval.amount * 12
    return _shortest_calendar_month_span(months)


@lru_cache(maxsize=256)
def _shortest_calendar_month_span(months: int) -> int:
    """Find the shortest clamped interval over the Gregorian 400-year cycle."""
    cycle_days = 146_097
    month_prefix = [0]
    for offset in range(4_800):
        year, month_zero = divmod(2000 * 12 + offset, 12)
        month_prefix.append(month_prefix[-1] + monthrange(year, month_zero + 1)[1])

    shortest: int | None = None
    for source in range(4_800):
        target = source + months
        target_cycles, target_offset = divmod(target, 4_800)
        span = target_cycles * cycle_days + month_prefix[target_offset] - month_prefix[source]
        source_length = month_prefix[source + 1] - month_prefix[source]
        target_length = month_prefix[target_offset + 1] - month_prefix[target_offset]
        candidate = span - max(0, source_length - target_length)
        shortest = candidate if shortest is None else min(shortest, candidate)
    assert shortest is not None
    return shortest


def _calculate_time_part(
    interval: TimeInterval,
    start: date,
    work: list[CompletedWork],
    as_of: date,
    fixed_calendar: bool,
    agency_margin_days: int,
) -> PartResult:
    if fixed_calendar:
        consumed = 0
        for completion in work:
            if completion.performed_on <= start:
                continue
            due_through = _latest_occurrence_on_or_before(start, interval, completion.performed_on)
            consumed = max(consumed + 1, due_through)
        occurrence = consumed + 1
        counted_from = _time_occurrence(start, interval, occurrence - 1)
        due_on = _time_occurrence(start, interval, occurrence)
    else:
        counted_from = work[-1].performed_on if work else start
        due_on = _add_time(counted_from, interval)

    interval_days = (due_on - counted_from).days
    if interval.warning_margin_days is not None:
        margin_days = interval.warning_margin_days
    elif agency_margin_days < interval_days:
        margin_days = agency_margin_days
    else:
        # MRL-8: calendar intervals use their actual local-date span; round half down.
        margin_days = interval_days // 2

    if as_of > due_on:
        state: State = "overdue"
    elif (due_on - as_of).days <= margin_days:
        state = "due_soon"
    else:
        state = "not_due"
    return PartResult(
        state=state,
        kind="time",
        unit=interval.unit,
        due_on=due_on,
        counted_from=counted_from,
        warning_margin=Decimal(margin_days),
    )


def _calculate_usage_part(
    interval: UsageInterval,
    start: StartingPoint,
    work: list[CompletedWork],
    latest_reading: MeterReading | None,
    agency_margin: Decimal | None,
) -> PartResult:
    last_work = work[-1] if work else None
    counted_from = last_work.performed_on if last_work else start.on
    anchor_readings = last_work.readings if last_work else start.readings
    anchor = _reading_for_unit(anchor_readings, interval.unit)

    if anchor is None:
        if _has_distance_unit_mismatch(anchor_readings, interval.unit) or (
            latest_reading is not None
            and _has_distance_unit_mismatch((latest_reading,), interval.unit)
        ):
            return _unknown_usage(
                interval,
                "unit_mismatch",
                "Reconcile the rule and meter units.",
                current_value=latest_reading.value if latest_reading else None,
                reading_on=latest_reading.taken_on if latest_reading else None,
            )
        reason = "completion_reading_missing" if last_work else "starting_reading_missing"
        action = (
            "Enter a reading for the latest work."
            if last_work
            else "Enter a reading for the starting point."
        )
        return _unknown_usage(
            interval,
            reason,
            action,
            current_value=latest_reading.value if latest_reading else None,
            reading_on=latest_reading.taken_on if latest_reading else None,
        )
    if anchor.unit != interval.unit:
        return _unknown_usage(
            interval,
            "unit_mismatch",
            "Reconcile the rule and meter units.",
            current_value=latest_reading.value if latest_reading else None,
            reading_on=latest_reading.taken_on if latest_reading else None,
        )
    if latest_reading is None:
        return _unknown_usage(interval, "no_effective_reading", "Enter an effective meter reading.")
    if latest_reading.unit != interval.unit:
        return _unknown_usage(
            interval,
            "unit_mismatch",
            "Reconcile the rule and meter units.",
            current_value=latest_reading.value,
            reading_on=latest_reading.taken_on,
            counted_from=counted_from,
            counted_from_value=anchor.value,
        )
    if latest_reading.value < anchor.value:
        return _unknown_usage(
            interval,
            "reading_below_anchor",
            "Reconcile the meter replacement or enter a new starting point.",
            current_value=latest_reading.value,
            reading_on=latest_reading.taken_on,
            counted_from=counted_from,
            counted_from_value=anchor.value,
        )

    margin = interval.warning_margin if interval.warning_margin is not None else agency_margin
    if margin is None or margin < 0:
        raise ValueError(f"a non-negative warning margin is required for {interval.unit}")
    if interval.warning_margin is None and margin >= interval.amount:
        margin = interval.amount / Decimal(2)

    due_value = anchor.value + interval.amount
    if latest_reading.value >= due_value:
        state: State = "overdue"
    elif latest_reading.value >= due_value - margin:
        state = "due_soon"
    else:
        state = "not_due"
    return PartResult(
        state=state,
        kind="usage",
        unit=interval.unit,
        due_value=due_value,
        current_value=latest_reading.value,
        reading_on=latest_reading.taken_on,
        counted_from=counted_from,
        counted_from_value=anchor.value,
        warning_margin=margin,
    )


def _unknown_usage(
    interval: UsageInterval,
    reason: str,
    action: str,
    *,
    current_value: Decimal | None = None,
    reading_on: date | None = None,
    counted_from: date | None = None,
    counted_from_value: Decimal | None = None,
) -> PartResult:
    return PartResult(
        state="unknown",
        kind="usage",
        unit=interval.unit,
        current_value=current_value,
        reading_on=reading_on,
        counted_from=counted_from,
        counted_from_value=counted_from_value,
        unknown_reason=reason,
        next_action=action,
    )


def _reading_for_unit(readings: tuple[MeterReading, ...], unit: UsageUnit) -> MeterReading | None:
    return next((reading for reading in readings if reading.unit == unit), None)


def _latest_reading_for_unit(
    readings: Mapping[UsageUnit, MeterReading | None], unit: UsageUnit
) -> MeterReading | None:
    reading = readings.get(unit)
    if reading is not None:
        return reading
    if unit == "mi":
        return readings.get("km")
    if unit == "km":
        return readings.get("mi")
    return None


def _has_distance_unit_mismatch(readings: tuple[MeterReading, ...], unit: UsageUnit) -> bool:
    return unit in {"mi", "km"} and any(
        reading.unit in {"mi", "km"} and reading.unit != unit for reading in readings
    )


def _latest_occurrence_on_or_before(anchor: date, interval: TimeInterval, target: date) -> int:
    """Binary-search the last fixed-calendar occurrence on or before ``target``."""
    if not _occurrence_on_or_before(anchor, interval, 1, target):
        return 0
    low, high = 1, 2
    while _occurrence_on_or_before(anchor, interval, high, target):
        low, high = high, high * 2
    while low + 1 < high:
        middle = (low + high) // 2
        if _occurrence_on_or_before(anchor, interval, middle, target):
            low = middle
        else:
            high = middle
    return low


def _occurrence_on_or_before(
    anchor: date, interval: TimeInterval, occurrence: int, target: date
) -> bool:
    try:
        return _time_occurrence(anchor, interval, occurrence) <= target
    except (OverflowError, ValueError):
        return False


def _time_occurrence(anchor: date, interval: TimeInterval, occurrence: int) -> date:
    return _add_time(anchor, TimeInterval(interval.amount * occurrence, interval.unit))


def _add_time(anchor: date, interval: TimeInterval) -> date:
    amount = interval.amount
    if interval.unit == "days":
        return anchor + timedelta(days=amount)
    if interval.unit == "weeks":
        return anchor + timedelta(weeks=amount)
    if interval.unit == "months":
        month_index = anchor.year * 12 + (anchor.month - 1) + amount
        year, month_zero = divmod(month_index, 12)
        month = month_zero + 1
        day = min(anchor.day, monthrange(year, month)[1])
        return date(year, month, day)
    year = anchor.year + amount
    day = min(anchor.day, monthrange(year, anchor.month)[1])
    return date(year, anchor.month, day)


def _validate_inputs(
    rule: MaintenanceRule,
    completed_work: tuple[CompletedWork, ...] | list[CompletedWork],
    latest_readings: Mapping[UsageUnit, MeterReading | None],
    as_of: date,
    agency_time_margin_days: int,
    agency_usage_margins: Mapping[UsageUnit, Decimal],
) -> None:
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise ValueError("as_of must be a local calendar date")
    if not isinstance(rule.starting_point.on, date) or isinstance(rule.starting_point.on, datetime):
        raise ValueError("starting point must be a local calendar date")
    if not rule.intervals:
        raise ValueError("a maintenance rule needs at least one interval")
    if rule.subject_kind not in {"vehicle", "equipment"}:
        raise ValueError("unsupported maintenance subject kind")
    if agency_time_margin_days < 0:
        raise ValueError("agency time margin must be non-negative")
    if rule.subject_kind == "equipment" and any(
        isinstance(interval, UsageInterval) for interval in rule.intervals
    ):
        raise ValueError("equipment rules accept time intervals only")
    keys: set[tuple[date, str]] = set()
    for item in completed_work:
        if not isinstance(item.performed_on, date) or isinstance(item.performed_on, datetime):
            raise ValueError("work performed date must be a local calendar date")
        if not item.order_key:
            raise ValueError("work needs a stable order key")
        pair = (item.performed_on, item.order_key)
        if pair in keys:
            raise ValueError("same-day work requires unique stable order keys")
        keys.add(pair)
    all_readings = [
        *rule.starting_point.readings,
        *(reading for item in completed_work for reading in item.readings),
        *(reading for reading in latest_readings.values() if reading is not None),
    ]
    for reading in all_readings:
        if not isinstance(reading.taken_on, date) or isinstance(reading.taken_on, datetime):
            raise ValueError("meter reading date must be a local calendar date")
        if not isinstance(reading.value, Decimal) or not reading.value.is_finite():
            raise ValueError("meter reading value must be a finite decimal")
        if reading.value < 0:
            raise ValueError("meter reading value must be non-negative")
        if reading.unit not in DEFAULT_AGENCY_USAGE_MARGINS:
            raise ValueError(f"unsupported usage unit: {reading.unit}")
    for interval in rule.intervals:
        if isinstance(interval, TimeInterval):
            if interval.unit not in {"days", "weeks", "months", "years"}:
                raise ValueError(f"unsupported time unit: {interval.unit}")
            if not isinstance(interval.amount, int) or isinstance(interval.amount, bool):
                raise ValueError("time interval must be a whole number")
            if interval.amount < 1:
                raise ValueError("time interval must be positive")
            if interval.warning_margin_days is not None and (
                not isinstance(interval.warning_margin_days, int)
                or isinstance(interval.warning_margin_days, bool)
                or interval.warning_margin_days < 0
            ):
                raise ValueError("rule time warning margin must be a non-negative whole number")
            validate_rule_warning_margin(interval)
        else:
            if not isinstance(interval.amount, Decimal) or not interval.amount.is_finite():
                raise ValueError("usage interval must be a finite decimal")
            if interval.amount <= 0:
                raise ValueError("usage interval must be positive")
            if interval.warning_margin is not None and (
                not isinstance(interval.warning_margin, Decimal)
                or not interval.warning_margin.is_finite()
                or interval.warning_margin < 0
            ):
                raise ValueError("rule usage warning margin must be a finite non-negative decimal")
            if interval.unit not in DEFAULT_AGENCY_USAGE_MARGINS:
                raise ValueError(f"unsupported usage unit: {interval.unit}")
            validate_rule_warning_margin(interval)
            agency_margin = agency_usage_margins.get(interval.unit)
            if agency_margin is not None and (
                not isinstance(agency_margin, Decimal)
                or not agency_margin.is_finite()
                or agency_margin < 0
            ):
                raise ValueError(
                    f"agency usage margin for {interval.unit} must be a finite decimal"
                )
