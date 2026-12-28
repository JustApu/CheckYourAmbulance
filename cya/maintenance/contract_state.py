"""What a contract's terms and covered subjects mean on a day (SPEC MCO-2, MCO-3 and MCO-6, #813).

Nothing here reads the database. The projection of a contract and its commands both decide from
these functions, so that a page, a report and an alert cannot disagree.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import groupby

from cya.core.expiry_warnings import classify

NOT_STARTED, ACTIVE, EXPIRING = "not_started", "active", "expiring"
EXPIRED, ENDED = "expired", "ended"
STATES = (EXPIRING, EXPIRED, ACTIVE, NOT_STARTED, ENDED)


@dataclass(frozen=True)
class Term:
    """In force from its start through its end date; without an end it never expires."""

    number: int
    start_on: date
    end_on: date | None = None

    def covers(self, day):
        return self.start_on <= day and (self.end_on is None or day <= self.end_on)


@dataclass(frozen=True)
class State:
    name: str
    # The last day of cover, when there is one, and the warning interval that it is within.
    until: date | None = None
    interval: int | None = None


def overlap(terms):
    """The numbers of the first two terms that share a day, or None (MCO-2)."""
    ordered = sorted(terms, key=lambda term: (term.start_on, term.number))
    for earlier, later in zip(ordered, ordered[1:], strict=False):
        if earlier.end_on is None or later.start_on <= earlier.end_on:
            return earlier.number, later.number
    return None


def _run_end(terms, day):
    """(whether a term covers the day, the last day of cover without a gap after it)."""
    current = next((term for term in terms if term.covers(day)), None)
    if current is None:
        return False, None
    until = current.end_on
    for term in sorted(terms, key=lambda term: term.start_on):
        if until is not None and term.start_on == until + timedelta(days=1):
            until = term.end_on
    return True, until


def contract_state(terms, today, intervals, *, ended_on=None):
    """The state on the agency's date. A renewal that follows without a gap prevents a warning.

    ``intervals`` are those of the module that asks (EXW-4), so the answer may differ by module.
    """
    if ended_on is not None:
        return State(ENDED, until=ended_on)
    covered, until = _run_end(terms, today)
    if covered:
        interval = None if until is None else classify((until - today).days, intervals)
        return State(ACTIVE if interval is None else EXPIRING, until, interval)
    if any(term.start_on > today for term in terms):
        return State(NOT_STARTED)
    return State(EXPIRED, until=max(term.end_on for term in terms))


def in_force(terms, day, *, ended_on=None):
    """Whether the contract covers work of this day (MCO-5). The day it ended still counts."""
    return (ended_on is None or day <= ended_on) and any(term.covers(day) for term in terms)


@dataclass(frozen=True)
class SubjectEvent:
    """A vehicle or asset that was added to a contract or removed from it."""

    recorded_at: datetime
    kind: str
    subject_id: str
    added: bool


def shared_periods(events):
    """[(from, until)] in which the contract covered subjects of both modules; until None = now.

    What one command recorded counts together: exchanging the only vehicle for an asset is no
    shared period.
    """
    covered = {"vehicle": set(), "asset": set()}
    periods, since = [], None
    ordered = sorted(events, key=lambda event: event.recorded_at)
    for at, group in groupby(ordered, key=lambda event: event.recorded_at):
        for event in group:
            if event.added:
                covered[event.kind].add(event.subject_id)
            else:
                covered[event.kind].discard(event.subject_id)
        both = bool(covered["vehicle"] and covered["asset"])
        if both and since is None:
            since = at
        elif not both and since is not None:
            periods.append((since, at))
            since = None
    if since is not None:
        periods.append((since, None))
    return periods


def needs_both_modules(periods, effective_from, replaced_at=None):
    """Whether a cost, a file about both or a reason stays withheld from one module (MCO-6).

    It does while the contract covers both. After that it still does when both were covered at any
    moment while this version was in effect, from its recording until it was replaced.
    """
    return any(
        until is None or ((replaced_at is None or since < replaced_at) and effective_from < until)
        for since, until in periods
    )
