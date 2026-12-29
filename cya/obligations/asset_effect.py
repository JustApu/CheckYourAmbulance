"""What a change of an asset's schedule or checklist would do to what is owed (SPEC CFG-6, EQC-9).

The page shows it before the change is confirmed. The command works it out again under its lock and
refuses when it is no longer the same (issue #839). Both use the calculation of ``asset_due`` and of
the job, on the history with the change added, so none of them can disagree.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from cya.accounts.fields import new_id
from cya.authorization.persistence import digest
from cya.obligations.asset_due import (
    LEFT,
    SAME_DATE,
    already_checked,
    item_states,
    newest_states,
    tails,
)
from cya.obligations.generation import lookback_hours
from cya.obligations.models import Obligation
from cya.obligations.module_breaks import look_back, module_breaks, opening
from cya.obligations.state import State
from cya.routing.registries import registered_hooks

OWED, MISSED, DROPPED, NEW = "OWED", "MISSED", "DROPPED", "NEW"


@dataclass(frozen=True)
class Outcome:
    """What becomes of the check of these items for one due time.

    OWED until ``until`` (None: no later window is known), MISSED, no longer owed (DROPPED), or
    owed at once under the new schedule (NEW). ``changed`` is False when it is as without the change.
    """

    due_at: datetime
    kind: str
    until: datetime | None
    changed: bool
    items: tuple[str, ...]


@dataclass(frozen=True)
class Effect:
    """The effect of one change at ``at``, when it applies, as known ``now``."""

    change: object
    now: datetime
    at: datetime
    outcomes: tuple[Outcome, ...]
    checked: dict[date, int]  # by local date, how many items are done for it

    @property
    def changes(self):
        """Whether anything that is open now becomes something else."""
        return any(outcome.changed for outcome in self.outcomes)

    @property
    def digest(self):
        """Of all that the page shows: what was asked for, what it does, and the next due times."""
        return digest(
            [
                [self.change.asset_id, self.change.checklist_id, self.change.asked],
                [
                    [due.due_at.isoformat(), due.opens_at.isoformat(), due.grace_until.isoformat()]
                    for due, _day in self.change.due_times
                ],
                [
                    [each.due_at.isoformat(), each.kind, each.until and each.until.isoformat()]
                    + sorted(each.items)
                    for each in self.outcomes
                ],
                sorted((day.isoformat(), count) for day, count in self.checked.items()),
            ]
        )


def _not_stored(organization_id, asset_id, known, at, start, breaks, change):
    """The obligations that are owed at ``at`` and open, but that no run has written yet."""
    owed = registered_hooks("ASSET_PROBLEMS")["owed"](
        organization_id,
        asset_id,
        now=at,
        start=start,
        end=at,
        opening=lambda opens_at, due_at: opening(opens_at, due_at, breaks),
        change=change,
    )
    return [
        Obligation(
            id=new_id(),
            organization_id=organization_id,
            asset_id=asset_id,
            asset_item_id=row.item_id,
            check_schedule_id=row.schedule_id,
            due_at=row.due_at,
            early_at=row.early_at,
            grace_at=row.grace_at,
            recorded_at=at,
        )
        for row in owed
        if (row.item_id, row.due_at) not in known
    ]


def _by_key(states):
    return {(str(each.row.asset_item_id), each.row.due_at): each for each in states}


def change_effect(organization_id, asset_id, change, now):
    """The Effect of a ``Change`` that nobody has made yet; reads only."""
    organization_id, asset_id = str(organization_id), str(asset_id)
    at = max(now, change.effective_at)
    breaks = [each for each in module_breaks() if each[0] <= at]
    start = look_back(at - timedelta(hours=lookback_hours()), breaks)
    # One that is due at a long interval stays open for longer than the job looks back.
    newest = [each.row.due_at for each in newest_states(organization_id, asset_id, at)]
    stored = tails(organization_id, asset_id, at, min([start, *newest]) - SAME_DATE, None)
    rows = [row for row in stored if row.early_at <= at]
    # Only what is open: another schedule may open the window of a stored due time earlier.
    known = {(str(row.asset_item_id), row.due_at) for row in rows}
    rows += _not_stored(organization_id, asset_id, known, at, start, breaks, None)
    before = _by_key(item_states(organization_id, asset_id, rows, at, breaks))
    known |= {(str(row.asset_item_id), row.due_at) for row in rows}
    rows += _not_stored(organization_id, asset_id, known, at, start, breaks, change)
    states = item_states(organization_id, asset_id, rows, at, breaks, change)
    after = _by_key(states)

    found = defaultdict(list)
    for key in {**before, **after}:
        item_id, due_at = key
        old, new = before.get(key), after.get(key)
        if old is not None and old.state.state not in {*LEFT, State.SUSPENDED}:
            continue  # Done or missed whatever happens now.
        if new is None:
            outcome = (DROPPED, None, True)
        elif new.state.state == State.MISSED:
            outcome = (MISSED, None, True)
        elif new.state.state not in LEFT:
            continue  # Suspended before and after.
        elif old is None:
            outcome = (NEW, None, True)
        else:
            until = new.limits.closed_at
            outcome = (OWED, until, until != old.limits.closed_at)
        found[due_at, *outcome].append(item_id)
    outcomes = [
        Outcome(due_at, kind, until, changed, tuple(sorted(items)))
        for (due_at, kind, until, changed), items in found.items()
    ]
    outcomes.sort(key=lambda each: (each.due_at, each.kind, str(each.until)))
    checked = defaultdict(int)
    for _item_id, day in already_checked(states):
        checked[day] += 1
    return Effect(change, now, at, tuple(outcomes), dict(checked))
