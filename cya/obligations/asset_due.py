"""What an asset owes and what was done for it, from its records (SPEC EQC-7, EQC-9, issue #838).

An authoritative read for a page that has checked who asks. The state of each obligation comes from
``cya.obligations.state``, the one calculation of vehicles and assets. Nothing is stored: one asset
has few obligations in the range that a page shows.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from cya.checks.models import (
    CheckEvent,
    CheckObligationLink,
    CheckRecord,
    DeterminationCheck,
)
from cya.checks.state import CheckDecision, CheckSnapshot, effective_checks
from cya.conditions.models import ObligationDetermination
from cya.deficiencies.models import CheckSuspension
from cya.inspections.models import InspectionSession
from cya.obligations.models import Obligation, ObligationSelection
from cya.obligations.state import (
    CheckEvidence,
    DeterminationEvidence,
    ObligationEvidence,
    ObligationState,
    State,
    SuspensionEvidence,
    evaluate_obligation,
)
from cya.routing.modules import EQUIPMENT_MAINTENANCE, current_break
from cya.routing.registries import registered_hooks

LEFT = frozenset({State.UPCOMING, State.CURRENT, State.DUE, State.OVERDUE})


@dataclass(frozen=True)
class DueTime:
    """One due time of an asset with the state of each item that owes it."""

    due_at: datetime
    states: dict[str, ObligationState]  # by item id

    def _items(self, wanted):
        return tuple(item for item, state in self.states.items() if wanted(state))

    @property
    def left(self):
        """Items still to check."""
        return self._items(lambda state: state.state in LEFT)

    @property
    def missed(self):
        return self._items(lambda state: state.state == State.MISSED)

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
        return not self.left and not self.missed


@dataclass(frozen=True)
class SessionItem:
    """Whether the item is done in a session, and what it owes for the newest open due time."""

    done: bool
    state: ObligationState | None


def _tails(organization_id, asset_id, at, since, until):
    """The obligations that applied at ``at``, by due time."""
    rows = ObligationSelection.all_subjects.filter(
        organization_id=organization_id, asset_id=asset_id, recorded_at__lte=at
    )
    if since is not None:
        rows = rows.filter(due_at__gte=since)
    if until is not None:
        rows = rows.filter(due_at__lte=until)
    tails = {
        (row.asset_item_id, row.due_at): row.selected_obligation
        for row in rows.select_related("selected_obligation").order_by("sequence")
    }
    return sorted(
        (row for row in tails.values() if row is not None),
        key=lambda row: (row.due_at, str(row.asset_item_id)),
    )


def _linked_checks(organization_id, asset_id, obligations, supports, at):
    """Evidence of the checks that counted at ``at``, each with the time of its first check."""
    links = list(
        CheckObligationLink.objects.filter(
            organization_id=organization_id, obligation_id__in=obligations, recorded_at__lte=at
        ).values_list("check_record_id", "check_record__root_check_id", "obligation_id")
    )
    roots = {root_id for _check_id, root_id, _obligation_id in links}
    rows = {
        str(row.pk): row
        for row in CheckRecord.all_subjects.filter(
            organization_id=organization_id,
            asset_id=asset_id,
            root_check_id__in=roots,
            recorded_at__lte=at,
        )
    }
    decisions = CheckEvent.objects.filter(
        organization_id=organization_id, root_check_id__in=roots, recorded_at__lte=at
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
                asset_id=asset_id,
            )
        )
    return found


def _suspensions(organization_id, asset_id, rows, at):
    events = list(
        CheckSuspension.objects.filter(
            organization_id=organization_id, asset_id=asset_id, recorded_at__lte=at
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
        for obligation in rows
        if obligation.asset_item_id == row.asset_item_id
    ]


def _opens_at(row, gap):
    """When the row's window opened for the agency; None when it was due in the break itself."""
    if gap is None or not gap[0] <= row.early_at < gap[1]:
        return row.early_at
    return gap[1] if row.due_at >= gap[1] else None


def due_times(organization_id, asset_id, at=None, *, since=None, until=None):
    """[DueTime] of what the asset owed at ``at``, for due times from ``since`` to ``until``.

    Without ``since`` it starts with the newest due time whose window had opened. What was no
    longer owed is left out. Only what was recorded by ``at`` counts (§19.3).

    Nothing opened while the agency did not have the module, whatever the stored rows say: a due time
    after the return opens with it, and one before it was never owed (EQC-17). That is so for the last
    break only, which is what a page needs. A report about an earlier time has to leave out every
    break before it (issue #844).
    """
    organization_id, asset_id = str(organization_id), str(asset_id)
    at = timezone.now() if at is None else at
    gap = current_break(EQUIPMENT_MAINTENANCE)
    if gap is not None and at < gap[0]:
        gap = None  # Not known yet: what is due in it was still to come.
    if since is None:
        not_open = Q()
        if gap is not None:
            not_open = Q(early_at__gte=gap[0], early_at__lt=gap[1])
            if at >= gap[1]:
                not_open &= Q(due_at__lt=gap[1])
        since = (
            Obligation.all_subjects.filter(
                Exists(
                    ObligationSelection.all_subjects.filter(
                        selected_obligation_id=OuterRef("pk"), recorded_at__lte=at
                    )
                ),
                organization_id=organization_id,
                asset_id=asset_id,
                early_at__lte=at,
            )
            .exclude(not_open)
            .order_by("-early_at", "-due_at")
            .values_list("due_at", flat=True)
            .first()
        )
    rows = _tails(organization_id, asset_id, at, since, until)
    opens_at = {row.pk: _opens_at(row, gap) for row in rows}
    rows = [row for row in rows if opens_at[row.pk] is not None]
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
        for row in ObligationDetermination.objects.filter(
            organization_id=organization_id, obligation_id__in=obligations, recorded_at__lte=at
        )
    ]
    supports = {
        (str(check_id), str(obligation_id)): str(determination_id)
        for check_id, obligation_id, determination_id in DeterminationCheck.objects.filter(
            organization_id=organization_id,
            determination_id__in=[row.id for row in determinations],
            recorded_at__lte=at,
        )
        .order_by("recorded_at", "determination_id")
        .values_list("check_record_id", "determination__obligation_id", "determination_id")
    }
    evidence = {
        "determinations": determinations,
        "checks": _linked_checks(organization_id, asset_id, obligations, supports, at),
        "suspensions": _suspensions(organization_id, asset_id, rows, at),
    }
    of = {name: defaultdict(list) for name in evidence}
    for name, found in evidence.items():
        for row in found:
            of[name][row.obligation_id].append(row)
    limits = registered_hooks("ASSET_PROBLEMS")["limits"](organization_id, rows) if rows else {}
    states = defaultdict(dict)
    for row in rows:
        pk = str(row.pk)
        missed_at, ended_at = limits[pk]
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
                opens_at[row.pk],
                row.due_at,
                row.grace_at,
                asset_id=asset_id,
                missed_at=missed_at,
                ended_at=ended_at,
            ),
            at,
            **{name: found[pk] for name, found in of.items()},
        )
        if state.state != State.NO_LONGER_OWED:
            states[row.due_at][str(row.asset_item_id)] = state
    return [DueTime(due_at, items) for due_at, items in states.items()]


def _owed_at(state, instant):
    """Whether the item still owed its check at this earlier instant, from its state now."""
    if state.state == State.SATISFIED:
        return state.completed_at > instant
    if state.state == State.MISSED:
        ends = (state.obligation.missed_at, state.obligation.ended_at)
        return min(end for end in ends if end is not None) > instant
    return state.state in LEFT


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
        (due, {i: s for i, s in due.states.items() if s.obligation.early_at <= at})
        for due in due_times(organization_id, session.asset_id, at)
    ]
    newest = {}
    for due, states in opened:
        for item_id, state in states.items():
            newest[item_id] = (due, state)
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
        due, state = newest.get(item_id, (None, None))
        if state is not None and state.state in LEFT:
            return False
        if state is not None and state.state == State.SATISFIED:
            shown_from = max(session.opened_at, state.completed_at)
            if shown_from <= state.obligation.grace_at or any(
                _owed_at(other, shown_from)
                for other_id, other in due.states.items()
                if other_id != item_id
            ):
                return True
        return item_id in checked

    pinned = registered_hooks("ASSET_PROBLEMS")["pinned_items"](
        organization_id, session.equipment_version_id
    )
    return {
        item_id: SessionItem(done(item_id), newest.get(item_id, (None, None))[1])
        for item_id in pinned
    }
