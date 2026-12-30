"""What an asset owes and what was done for it, from its records (SPEC EQC-7, EQC-9, issue #838).

An authoritative read for a page that has checked who asks. The state of each obligation comes from
``cya.obligations.state``, the one calculation of vehicles and assets. Nothing is stored: one asset
has few obligations in the range that a page shows.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db.models import Exists, Min, OuterRef, Q
from django.utils import timezone

from cya.checks.asset_links import made_before
from cya.checks.models import (
    CheckEvent,
    CheckObligationLink,
    CheckRecord,
    DeterminationCheck,
)
from cya.checks.state import CheckDecision, CheckSnapshot, effective_checks
from cya.conditions.models import ObligationDetermination
from cya.core.row_budget import RowBudget, TooManyRows
from cya.deficiencies.models import CheckSuspension
from cya.inspections.models import InspectionSession
from cya.maintenance import asset_status
from cya.obligations.models import Obligation, ObligationSelection
from cya.obligations.module_breaks import module_breaks, opening
from cya.obligations.state import (
    CheckEvidence,
    DeterminationEvidence,
    ObligationEvidence,
    ObligationState,
    PauseEvidence,
    State,
    SuspensionEvidence,
    evaluate_obligation,
)
from cya.routing.registries import registered_hooks

# Two due times on one local date are never further apart, also where a clock change adds an hour.
SAME_DATE = timedelta(days=2)
SPANS = tuple(8 * 4**step for step in range(6))  # days, up to 22 years
LEFT = frozenset({State.UPCOMING, State.CURRENT, State.DUE, State.OVERDUE})


@dataclass(frozen=True)
class DueTime:
    """One due time of an asset with the state of each item that owes it.

    ``paused``: the asset is out of service or permanently issued at the moment asked for. What was
    due before that and is ``left`` can still be done late, and is not listed as due or overdue
    meanwhile (EQC-12).
    """

    due_at: datetime
    states: dict[str, ObligationState]  # by item id
    paused: bool = False

    def _items(self, wanted):
        return tuple(item for item, state in self.states.items() if wanted(state))

    @property
    def left(self):
        """Items still to check."""
        return self._items(lambda state: state.state in LEFT)

    def open_at(self, at):
        """(the items left whose window had opened, whether one of them is overdue)."""
        items = [item for item in self.left if self.states[item].obligation.early_at <= at]
        return items, any(self.states[item].state == State.OVERDUE for item in items)

    @property
    def missed(self):
        return self._items(lambda state: state.state == State.MISSED)

    @property
    def exempt(self):
        """Items that are never Passed for it: the asset was out of service or issued (EQC-12)."""
        return self._items(lambda state: state.state == State.EXEMPT)

    @property
    def suspended(self):
        return self._items(lambda state: state.state == State.SUSPENDED)

    @property
    def completed_unable(self):
        """Unable to Inspect, and completed by someone with *manage checks* (UTI-2)."""
        return self._items(lambda state: state.outcome == "SUPERVISOR_COMPLETED")

    @property
    def checked(self):
        """Every item that owes it has been checked (EQC-9, PRN-1)."""
        return not self.left and not self.missed and not self.exempt


@dataclass(frozen=True)
class SessionItem:
    """Whether the item is done in a session, and what it owes for the newest open due time."""

    done: bool
    state: ObligationState | None


def _stored(organization_id, asset_ids, at, since, until, item_id=None):
    """The stored rows of ``tails``, as a queryset."""
    rows = ObligationSelection.all_subjects.filter(
        organization_id=organization_id, asset_id__isnull=False, recorded_at__lte=at
    )
    if isinstance(since, dict):
        wanted = Q(asset_id__in=[pk for pk in asset_ids if since[pk] is None])
        some = {pk: since[pk] for pk in asset_ids if since[pk] is not None}
        for start, ids in asset_status.shared_starts(some).items():
            wanted |= Q(asset_id__in=ids, due_at__gte=start)
        rows = rows.filter(wanted)
    else:
        if asset_ids is not None:
            rows = rows.filter(asset_id__in=asset_ids)
        if since is not None:
            rows = rows.filter(due_at__gte=since)
    if item_id is not None:
        rows = rows.filter(asset_item_id=item_id)
    if until is not None:
        rows = rows.filter(due_at__lte=until)
    return rows


def _left_of(limit, rows):
    """What is left of ``limit`` after these stored rows; they are counted before they are read."""
    if limit is None:
        return None
    if (count := rows.count()) > limit:
        raise TooManyRows
    return limit - count


def _applying(rows, budget=None):
    """The obligations that the stored rows select, the last one for each item and due time."""
    applying = {
        (row.asset_item_id, row.due_at): row.selected_obligation
        for row in (budget or RowBudget()).take(
            rows.select_related("selected_obligation").order_by("sequence")
        )
    }
    return sorted(
        (row for row in applying.values() if row is not None),
        key=lambda row: (row.due_at, str(row.asset_item_id)),
    )


def tails(organization_id, asset_ids, at, since, until, item_id=None, budget=None):
    """The obligations of these assets that applied at ``at``, by due time; of all with None.

    ``since`` is a moment, or {asset id: its moment or None}; then some may be from a little earlier.
    """
    return _applying(_stored(organization_id, asset_ids, at, since, until, item_id), budget)


def _checks(organization_id, obligations, before, supports, at, budget):
    """Evidence of the checks that counted at ``at``, each with the time of its first check."""
    links = budget.take(
        CheckObligationLink.objects.filter(
            organization_id=organization_id, obligation_id__in=obligations, recorded_at__lte=at
        ).values_list("check_record_id", "check_record__root_check_id", "obligation_id")
    )
    roots = {root_id for _check_id, root_id, _obligation_id in links} | set(before)
    rows = {
        str(row.pk): row
        for row in budget.take(
            CheckRecord.all_subjects.filter(
                organization_id=organization_id,
                asset_id__in={row.asset_id for row in obligations.values()},
                root_check_id__in=roots,
                recorded_at__lte=at,
            )
        )
    }
    decisions = budget.take(
        CheckEvent.objects.filter(
            organization_id=organization_id, root_check_id__in=roots, recorded_at__lte=at
        )
    )
    tips = {
        tip.check_id: tip
        for tip in effective_checks(
            [
                CheckSnapshot(
                    pk,
                    str(row.root_check_id),
                    str(row.predecessor_check_id) if row.predecessor_check_id else None,
                    row.recorded_at,
                    row.outcome,
                )
                for pk, row in rows.items()
            ],
            [
                CheckDecision(
                    str(row.root_check_id),
                    str(row.selected_check_id),
                    row.event_type,
                    row.recorded_at,
                    str(row.replacement_check_id) if row.replacement_check_id else None,
                )
                for row in decisions
            ],
            as_of=at,
        )
        if not tip.invalidated
    }
    links += [
        (tip.check_id, root_id, before[root_id])
        for tip in tips.values()
        if (root_id := rows[tip.check_id].root_check_id) in before
    ]
    found = []
    for check_id, root_id, obligation_id in links:
        tip = tips.get(str(check_id))
        if tip is None:
            continue
        root, obligation = rows[str(root_id)], obligations[obligation_id]
        found.append(
            CheckEvidence(
                tip.check_id,
                organization_id,
                None,
                str(obligation.asset_item_id),
                str(obligation_id),
                root.recorded_at,
                tip.outcome,
                # A check is linked only while it still counts, so also when it is late.
                late_eligible=root.recorded_at > obligation.grace_at,
                supervisor_determination_id=supports.get((tip.check_id, str(obligation_id))),
                author_user_id=str(root.actor_user_id),
                asset_id=str(obligation.asset_id),
            )
        )
    return found


def _suspensions(organization_id, rows, at, budget):
    of = defaultdict(list)
    for obligation in rows:
        of[obligation.asset_item_id].append(obligation)
    events = budget.take(
        CheckSuspension.objects.filter(
            organization_id=organization_id,
            asset_id__in={row.asset_id for row in rows},
            recorded_at__lte=at,
        ).order_by("recorded_at", "id")
    )
    ended = {row.prior_suspension_id: row.recorded_at for row in events if row.action == "END"}
    return [
        SuspensionEvidence(
            str(obligation.pk),
            row.recorded_at,
            ended.get(row.pk),
            str(row.pk),
            str(row.deficiency_id),
        )
        for row in events
        if row.action == "START"
        for obligation in of[row.asset_item_id]
    ]


@dataclass(frozen=True)
class ItemState:
    """One obligation that the asset owed, or that was satisfied, with the limits of its item."""

    row: Obligation
    state: ObligationState
    limits: object
    checks: tuple = ()  # evidence of those that count for it, the corrected result of each

    @property
    def opened_at(self):
        return self.state.obligation.early_at


def item_states(organization_id, rows, at, breaks, change=None, budget=None):
    """[ItemState] of these obligations at ``at``, without what was not owed then.

    ``change`` is one that nobody has made yet; see ``cya.equipment_maintenance.changes.Change``.
    What was recorded about the obligations is taken from ``budget``.
    """
    budget = budget or RowBudget()
    opened = {row.pk: opening(row.early_at, row.due_at, breaks) for row in rows}
    rows = [row for row in rows if opened[row.pk] is not None]
    if not rows:
        return []
    obligations = {row.pk: row for row in rows}
    determinations = [
        DeterminationEvidence(
            str(row.pk),
            str(row.obligation_id),
            row.recorded_at,
            row.determination_type,
            str(row.prior_determination_id) if row.prior_determination_id else None,
            actor_user_id=str(row.actor_user_id) if row.actor_user_id else None,
        )
        for row in budget.take(
            ObligationDetermination.objects.filter(
                organization_id=organization_id, obligation_id__in=obligations, recorded_at__lte=at
            )
        )
    ]
    supports = {
        (str(check_id), str(obligation_id)): str(determination_id)
        for check_id, obligation_id, determination_id in budget.take(
            DeterminationCheck.objects.filter(
                organization_id=organization_id,
                determination_id__in=[row.id for row in determinations],
                recorded_at__lte=at,
            )
            .order_by("recorded_at", "determination_id")
            .values_list("check_record_id", "determination__obligation_id", "determination_id")
        )
    }
    limits = registered_hooks("ASSET_PROBLEMS")["limits"](
        organization_id, rows, change=change, at=at
    )
    before = made_before(organization_id, rows, limits, at=at, budget=budget)
    checks = _checks(organization_id, obligations, before, supports, at, budget)
    checked = {check.obligation_id for check in checks}
    if any(limits[pk].replaced_at for pk in checked):
        limits = registered_hooks("ASSET_PROBLEMS")["limits"](
            organization_id, rows, checked=checked, change=change, at=at
        )
    evidence = {
        "determinations": determinations,
        "checks": checks,
        "suspensions": _suspensions(organization_id, rows, at, budget),
    }
    of = {name: defaultdict(list) for name in evidence}
    for name, found in evidence.items():
        for row in found:
            of[name][row.obligation_id].append(row)
    since = asset_status.earliest((row.asset_id, min(row.due_at, at)) for row in rows)
    pauses = {
        asset_id: [
            PauseEvidence(each.id, each.status, each.recorded_at, each.ended_at, each.began_at)
            for each in asset_status.pauses(changes)
        ]
        for asset_id, changes in asset_status.histories(organization_id, since).items()
    }
    found = []
    for row in rows:
        pk = str(row.pk)
        limit = limits[pk]
        state = evaluate_obligation(
            ObligationEvidence(
                pk,
                organization_id,
                None,
                str(row.asset_item_id),
                None,
                None,
                None,
                None,
                row.recorded_at,
                opened[row.pk],
                row.due_at,
                row.grace_at,
                asset_id=str(row.asset_id),
                missed_at=limit.missed_at,
                ended_at=limit.ended_at,
                replaced_at=limit.replaced_at,
            ),
            at,
            asset_pauses=pauses.get(str(row.asset_id), ()),
            **{name: found_of[pk] for name, found_of in of.items()},
        )
        found.append(ItemState(row, state, limit, tuple(of["checks"][pk])))
    done = already_checked(found)
    return [
        each
        for each in found
        if each.state.state != State.NO_LONGER_OWED
        and (
            each.state.state == State.SATISFIED
            or not is_done(done, each.row.asset_item_id, each.limits)
        )
    ]


def already_checked(states):
    """{(item id, date): the revision} for which the item was checked on that date (EQC-9).

    A due time of a later schedule on the same date is not owed then. It is as long as the check
    counts: the calculation is made each time, and nothing of it is stored.
    """
    found = {}
    for each in states:
        if each.state.state == State.SATISFIED or each.limits.kept:
            key = str(each.row.asset_item_id), each.limits.date
            found[key] = min(each.limits.revision, found.get(key, each.limits.revision))
    return found


def is_done(done, item_id, due):
    """Whether the item was checked for the date of ``due`` under an earlier schedule."""
    return due.revision > done.get((str(item_id), due.date), due.revision)


def _reaches(organization_id, asset_ids, at, count, item_id=None):
    """{asset id: its ``count``-th newest stored due time up to ``at``}, for those with so many.

    Only a first guess at how far back to read: what was replaced or never owed is among them. The
    index is read for a few days first, and further back only for the assets that need it, so that
    neither years of history nor one old asset make it slow.
    """
    rows = Obligation.all_subjects.filter(organization_id=organization_id, due_at__lte=at)
    if item_id is not None:
        rows = rows.filter(asset_item_id=item_id)
    left, found = set(asset_ids), {}
    for days in SPANS:
        if not left:
            break
        times = defaultdict(list)
        near = rows.filter(asset_id__in=left, due_at__gte=at - timedelta(days=days))
        for asset_id, due_at in near.values_list("asset_id", "due_at").distinct():
            times[str(asset_id)].append(due_at)
        found |= {
            pk: sorted(due, reverse=True)[count - 1]
            for pk, due in times.items()
            if len(due) >= count
        }
        left -= found.keys()
    return found


def _known_breaks(at):
    """A later break was not known yet: what is due in it was still to come."""
    return [each for each in module_breaks() if each[0] <= at]


def newest_of(organization_id, asset_ids, at, *, until=None, item_id=None, limit=None):
    """{asset id: [ItemState]} from its newest due time that was open and owed or done.

    With it comes everything else that was due on the same date: after a change of schedule, some
    items were checked under the old one and others are owed under the new one. All that is known of
    an asset if none was open.

    The number of queries does not grow with the assets. An asset whose newest due times were all
    replaced or already checked is read again, further back, however often that happened. More than
    ``limit`` stored rows in all these reads together raise ``TooManyRows``.
    """
    organization_id = str(organization_id)
    breaks, count = _known_breaks(at), 4
    left, found = {str(asset_id) for asset_id in asset_ids}, {}
    while left:
        reaches = _reaches(organization_id, left, at, count, item_id)
        since = {pk: reaches[pk] - SAME_DATE if pk in reaches else None for pk in left}
        rows = _stored(organization_id, left, at, since, until and until + SAME_DATE, item_id)
        limit = _left_of(limit, rows)
        states = defaultdict(list)
        for each in item_states(organization_id, _applying(rows), at, breaks):
            states[str(each.row.asset_id)].append(each)
        for asset_id in left:
            newest = max(
                (each for each in states[asset_id] if each.opened_at <= at),
                key=lambda each: (each.opened_at, each.row.due_at),
                default=None,
            )
            # What was not read was due before ``reach``, so it had opened before that as well.
            if (reach := reaches.get(asset_id)) is None or (newest and newest.opened_at >= reach):
                found[asset_id] = _from(newest, states[asset_id], at)
        left -= found.keys()
        count *= 4
    return found


def _from(newest, states, at):
    if newest is None:
        return states
    first = min(
        each.row.due_at
        for each in states
        if each.opened_at <= at and each.limits.date == newest.limits.date
    )
    return [each for each in states if each.row.due_at >= first]


def newest_states(organization_id, asset_id, at, *, until=None, item_id=None):
    """``newest_of`` for one asset."""
    found = newest_of(organization_id, [asset_id], at, until=until, item_id=item_id)
    return found[str(asset_id)]


def due_times(organization_id, asset_id, at=None, *, since=None, until=None):
    """[DueTime] of what the asset owed at ``at``, for due times from ``since`` to ``until``.

    Without ``since`` it starts with the newest due time whose window had opened. What was no
    longer owed is left out. Only what was recorded by ``at`` counts (§19.3).

    Nothing opened while the agency did not have the module, whatever the stored rows say: a due time
    after the return opens with it, and one before it was never owed (EQC-17).
    """
    organization_id, asset_id = str(organization_id), str(asset_id)
    at = timezone.now() if at is None else at
    if since is None:
        found = newest_states(organization_id, asset_id, at, until=until)
    else:
        found = states_of(organization_id, [asset_id], at, since=since, until=until)
    found = [each for each in found if until is None or each.row.due_at <= until]
    changes = asset_status.history(organization_id, asset_id, at) if found else ()
    return _by_due_time(found, changes, at)


def _by_due_time(states, changes, at):
    by_time = defaultdict(dict)
    for each in states:
        by_time[each.row.due_at][str(each.row.asset_item_id)] = each.state
    paused = asset_status.paused_at(changes, at) is not None
    return [DueTime(due_at, items, paused) for due_at, items in by_time.items()]


def newest_due_times(organization_id, asset_ids, at, *, limit=None):
    """{asset id: what ``due_times`` answers for it without a range}, for many assets at once.

    The number of queries does not grow with the assets. ``limit`` is that of ``newest_of``.
    """
    organization_id = str(organization_id)
    found = newest_of(organization_id, asset_ids, at, limit=limit)
    since = {asset_id: at for asset_id, states in found.items() if states}
    changes = asset_status.histories(organization_id, since) if since else {}
    return {
        asset_id: _by_due_time(states, changes.get(asset_id, ()), at)
        for asset_id, states in found.items()
    }


def states_of(organization_id, asset_ids, at, *, since, until=None, budget=None):
    """[ItemState] of what these assets, or all with None, owed at ``at`` for a range of due times.

    By due time. The number of queries is the same for one asset and for many. All that is
    read of what was owed and done is taken from ``budget``.
    """
    organization_id = str(organization_id)
    rows = tails(
        organization_id,
        asset_ids,
        at,
        since - SAME_DATE,
        until and until + SAME_DATE,
        budget=budget,
    )
    return [
        each
        for each in item_states(organization_id, rows, at, _known_breaks(at), budget=budget)
        if each.row.due_at >= since and (until is None or each.row.due_at <= until)
    ]


def open_state(organization_id, asset_id, item_id, now):
    """The ItemState of the newest window that is open for the item, or None once it closed."""
    found = [
        each
        for each in newest_states(organization_id, asset_id, now, item_id=item_id)
        if each.opened_at <= now
    ]
    if not found:
        return None
    newest = max(found, key=lambda each: (each.opened_at, each.row.due_at))
    closed_at = newest.limits.closed_at
    return newest if closed_at is None or now < closed_at else None


def _owed_at(state, instant):
    """Whether the item still owed its check at this earlier instant, from its state now."""
    if state.state == State.SATISFIED:
        return state.completed_at > instant
    if state.state == State.MISSED:
        ends = (state.obligation.missed_at, state.obligation.ended_at)
        return min(end for end in ends if end is not None) > instant
    return state.state in LEFT


@dataclass(frozen=True)
class NotDone:
    """A due time whose grace ended with items that nobody checked."""

    due_at: datetime
    count: int
    missed: bool  # the next due time's window opened since, so they can no longer be done for it


def _not_done(organization_id, starts, at, wanted):
    """{asset id: [NotDone]} of the due times from each asset's start whose row is ``wanted``."""
    if not starts:
        return {}
    since = {asset_id: start - SAME_DATE for asset_id, start in starts.items()}
    rows = tails(organization_id, list(since), at, since, at)
    counts = defaultdict(lambda: defaultdict(list))
    for each in item_states(organization_id, rows, at, _known_breaks(at)):
        state = each.state
        if not wanted(each.row):
            continue
        # What was ended by a change of the set-up is asked of no one any more.
        missed = state.state == State.MISSED and state.obligation.ended_at is None
        if state.state == State.OVERDUE or (missed and _owed_at(state, each.row.grace_at)):
            counts[str(each.row.asset_id)][each.row.due_at].append(missed)
    return {
        asset_id: [
            NotDone(due_at, len(items), all(items)) for due_at, items in sorted(times.items())
        ]
        for asset_id, times in counts.items()
    }


def became_overdue(organization_id, asset_ids, after, at, longest_grace):
    """{asset id: [NotDone]} whose grace ended from ``after`` to ``at``, also when missed since.

    ``longest_grace`` is that of the assets' schedules: it says how early such a due time can be.
    """
    organization_id = str(organization_id)
    starts = {
        str(row["asset_id"]): row["first"]
        for row in Obligation.all_subjects.filter(
            organization_id=organization_id,
            asset_id__in=asset_ids,
            due_at__gte=after - longest_grace - SAME_DATE,
            due_at__lte=at,
            grace_at__gte=after,
            grace_at__lte=at,
        )
        .values("asset_id")
        .annotate(first=Min("due_at"))
        .order_by()
    }
    return _not_done(organization_id, starts, at, lambda row: after <= row.grace_at <= at)


def still_not_done(organization_id, times, at):
    """{asset id: [NotDone]} of {asset id: these due times}: what nobody has checked since."""
    times = {str(asset_id): set(dues) for asset_id, dues in times.items() if dues}
    starts = {asset_id: min(dues) for asset_id, dues in times.items()}
    return _not_done(
        str(organization_id), starts, at, lambda row: row.due_at in times[str(row.asset_id)]
    )


def session_items(organization_id, session_id, at=None):
    """{item id: SessionItem} of the version that the session shows (EQC-7).

    An item is done once its open due time is satisfied, also from another session, if that was so
    during this session while the grace lasted or another item still owed it. It then stays done
    until its next window opens. An item that owes nothing is done once it was checked here. Empty
    for a session that is not about an asset.
    """
    organization_id = str(organization_id)
    at = timezone.now() if at is None else at
    session = InspectionSession.all_subjects.filter(
        organization_id=organization_id, pk=session_id, asset_id__isnull=False
    ).first()
    if session is None:
        return {}
    opened = [
        {i: s for i, s in due.states.items() if s.obligation.early_at <= at}
        for due in due_times(organization_id, session.asset_id, at)
    ]
    newest = {item_id: state for states in opened for item_id, state in states.items()}
    checked = {
        str(pk)
        for pk in CheckRecord.all_subjects.filter(
            organization_id=organization_id,
            asset_id=session.asset_id,
            session_id=session.pk,
            recorded_at__lte=at,
        )
        .exclude(
            Exists(
                CheckEvent.objects.filter(
                    root_check_id=OuterRef("root_check_id"),
                    event_type="INVALIDATION",
                    recorded_at__lte=at,
                )
            )
        )
        .values_list("asset_item_id", flat=True)
    }

    def done(item_id):
        state = newest.get(item_id)
        if state is not None and state.state in LEFT:
            return False
        if state is not None and state.state == State.SATISFIED:
            shown_from = max(session.opened_at, state.completed_at)
            if shown_from <= state.obligation.grace_at or any(
                _owed_at(other, shown_from)
                for other_id, other in newest.items()
                if other_id != item_id
            ):
                return True
        return item_id in checked

    pinned = registered_hooks("ASSET_PROBLEMS")["pinned_items"](
        organization_id, session.equipment_version_id
    )
    return {item_id: SessionItem(done(item_id), newest.get(item_id)) for item_id in pinned}
