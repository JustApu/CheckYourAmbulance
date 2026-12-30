"""What assets owed over a range of due times, for a report (SPEC RPT-12, REG-6, issue #844).

An authoritative read for a page that has checked who asks. Only what was recorded by the moment
counts (§19.3). Each state keeps its own name; none of them is put together with another (RPT-7).
"""

from dataclasses import dataclass
from datetime import datetime

from cya.checks.models import CheckRecord
from cya.conditions.models import ObligationDetermination
from cya.maintenance import asset_status
from cya.obligations.asset_due import states_of
from cya.obligations.state import EXEMPT_TEXTS, State

PAUSED = "PAUSED"
ON_TIME, LATE = "ON_TIME", "LATE"
# In the order of a due time's life; Exempt has one name for each cause (EQC-12, EQC-14).
STATES = {
    State.CURRENT.value: "Open, not due yet",
    State.DUE.value: "Due",
    State.OVERDUE.value: "Overdue",
    PAUSED: "Not done, checks paused",
    ON_TIME: "Done on time",
    LATE: "Done late",
    State.MISSED.value: "Missed",
    State.SUSPENDED.value: "Known Problem — Check Suspended",
    **EXEMPT_TEXTS,
}
RESULTS = ("PASSED", "FAILED")
UNABLE, SUPERVISOR = "UNABLE_TO_INSPECT", "SUPERVISOR_COMPLETED"


@dataclass(frozen=True)
class AssetDue:
    """One item and one due time, with its state at the moment asked for."""

    asset_id: str
    item_id: str
    version_id: str
    due_at: datetime
    state: str  # a key of STATES
    result: str | None = None  # of the check that counts for it, also one that leaves it to do
    checked_at: datetime | None = None
    actor_name: str = ""
    place: tuple | None = None  # of that check, for assets.recorded_places


def asset_due(organization_id, at, *, asset_ids=None, since, until=None, budget=None):
    """[AssetDue], the newest due time first, without what had not opened by ``at``.

    ``until`` is before it. What was owed and done is taken from ``budget``.
    """
    found = [
        each
        for each in states_of(
            organization_id, asset_ids, at, since=since, until=until, budget=budget
        )
        if each.opened_at <= at
        and (until is None or each.row.due_at < until)
        # Until it is due, the asset may be back in service.
        and not (each.state.state == State.EXEMPT and each.row.due_at > at)
    ]
    changes = asset_status.histories(
        organization_id, {str(each.row.asset_id): at for each in found}
    )
    paused = {
        asset_id for asset_id, of in changes.items() if asset_status.paused_at(of, at) is not None
    }
    counting = {id(each): _counting(each) for each in found}
    checks = {  # Read a second time, and no more of them than were taken from the budget.
        str(row.pk): row
        for row in CheckRecord.all_subjects.filter(
            organization_id=organization_id,
            pk__in={check.id for check in counting.values() if check is not None},
        ).select_related("root_check__actor_user")
    }
    completed = {
        str(pk): name
        for pk, name in ObligationDetermination.objects.filter(
            organization_id=organization_id,
            pk__in={each.state.evidence_id for each in found if each.state.outcome == SUPERVISOR},
        ).values_list("pk", "actor_user__display_name")
    }
    rows = []
    for each in reversed(found):
        check, state = counting[id(each)], each.state
        made = {}
        if check is not None:
            # A correction keeps the time, the person and the place of the first check.
            root = checks[check.id].root_check
            made = {
                "result": check.outcome,
                "checked_at": root.recorded_at,
                "actor_name": root.actor_user.display_name,
                "place": (
                    str(root.asset_id),
                    root.place_kind,
                    root.place_location_id,
                    root.place_vehicle_id,
                    root.place_name,
                ),
            }
        if state.outcome == SUPERVISOR:
            made |= {
                "result": SUPERVISOR,
                "checked_at": state.completed_at,
                "actor_name": completed[state.evidence_id],
            }
        rows.append(
            AssetDue(
                str(each.row.asset_id),
                str(each.row.asset_item_id),
                str(each.row.asset_item_version_id),
                each.row.due_at,
                _state(state, str(each.row.asset_id) in paused),
                **made,
            )
        )
    return rows


def _counting(each):
    """The check that made the due time done, or one that could not be made; None for neither."""
    if each.state.state == State.EXEMPT:
        return None  # Nothing satisfies it, and a check made then stands on its own.
    if each.state.outcome in RESULTS:
        return next(check for check in each.checks if check.id == each.state.evidence_id)
    unable = [check for check in each.checks if check.outcome == UNABLE]
    return max(unable, key=lambda check: (check.recorded_at, check.id), default=None)


def _state(state, paused):
    if state.state == State.SATISFIED:
        return LATE if state.late_seconds else ON_TIME
    if state.state == State.EXEMPT:
        return state.outcome
    if paused and state.state in (State.CURRENT, State.DUE, State.OVERDUE):
        return PAUSED
    return state.state.value
