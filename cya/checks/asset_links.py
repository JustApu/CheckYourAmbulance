"""Which due time a check of an asset counts for (SPEC §11.12 EQC-9, issue #838).

A check counts for at most one, because the windows of one schedule never overlap: that of the
newest window which is open. The caller holds the lock on the asset, and cya_module_links 0012
refuses a link that does not follow these rules.
"""

from collections import defaultdict

from django.db.models import Exists, OuterRef, Q

from cya.checks.models import CheckEvent, CheckObligationLink, CheckRecord
from cya.core.row_budget import RowBudget
from cya.maintenance import asset_status
from cya.obligations.models import ObligationSelection
from cya.routing.registries import registered_hooks


def made_before(organization_id, obligations, limits, *, at=None, budget=None):
    """{first check id: obligation id} of checks that are older than the obligation they were for.

    A check brings its asset up to date before it is recorded. If that failed, the check is recorded
    all the same, without a link, and a later run creates the obligation. A link would claim that the
    obligation was in effect then, so none is added: the check counts by its time. ``limits`` are by
    obligation id. Only checks recorded by ``at`` are named, and what is read is taken from
    ``budget``.

    ``early_at`` is the opening here, also after a break in the module: one that lies inside a break
    was stored before the break, and then no check of its window is older than the row.
    """
    late = [row for row in obligations if row.recorded_at > row.early_at]
    if not late:
        return {}
    roots = CheckRecord.all_subjects.filter(
        ~Exists(CheckObligationLink.objects.filter(check_record_id=OuterRef("pk"))),
        organization_id=organization_id,
        asset_id__in={row.asset_id for row in late},
        predecessor_check__isnull=True,
        recorded_at__gte=min(row.early_at for row in late),
        recorded_at__lt=max(row.recorded_at for row in late),
    )
    if at is not None:
        roots = roots.filter(recorded_at__lte=at)
    roots = roots.values_list("pk", "asset_item_id", "recorded_at")
    of = defaultdict(list)
    for row in late:
        of[row.asset_item_id].append(row)
    return {
        pk: row.pk
        for pk, item_id, made_at in (budget or RowBudget()).take(roots)
        for row in of[item_id]
        if row.early_at <= made_at < row.recorded_at
        and (limits[str(row.pk)].closed_at is None or made_at < limits[str(row.pk)].closed_at)
    }


def _made_before(obligation):
    """The first checks that count for this obligation without a link."""
    if obligation.recorded_at <= obligation.early_at:
        return set()
    organization_id = str(obligation.organization_id)
    limits = registered_hooks("ASSET_PROBLEMS")["limits"](organization_id, [obligation])
    return set(made_before(organization_id, [obligation], limits))


def counts_for(check, obligation):
    """Whether this check of an asset was made for this obligation."""
    linked = linked_obligation(str(check.organization_id), check.pk)
    if linked is not None:
        return linked == str(obligation.pk)
    return check.root_check_id in _made_before(obligation)


def is_satisfied(obligation):
    """A Passed or Failed check that was not corrected or invalidated counts for it (SCH-7)."""
    return (
        CheckRecord.all_subjects.filter(
            Exists(
                CheckObligationLink.objects.filter(
                    check_record_id=OuterRef("pk"), obligation_id=obligation.pk
                )
            )
            | Q(root_check_id__in=_made_before(obligation)),
            organization_id=obligation.organization_id,
            asset_id=obligation.asset_id,
            outcome__in=("PASSED", "FAILED"),
        )
        .exclude(
            Exists(
                CheckEvent.objects.filter(
                    root_check_id=OuterRef("root_check_id"), event_type="INVALIDATION"
                )
            )
        )
        .exclude(
            Exists(
                CheckEvent.objects.filter(selected_check_id=OuterRef("pk"), event_type="CORRECTION")
            )
        )
        .exists()
    )


def selected_obligation_id(obligation):
    """The id of the obligation that applies now for the same item and due time, or None."""
    found = (
        ObligationSelection.all_subjects.filter(
            organization_id=obligation.organization_id,
            asset_id=obligation.asset_id,
            asset_item_id=obligation.asset_item_id,
            due_at=obligation.due_at,
        )
        .order_by("-sequence")
        .values_list("selected_obligation_id", flat=True)
        .first()
    )
    return None if found is None else str(found)


def open_obligation(organization_id, asset_id, item_id, now):
    """The obligation of the newest window that has opened, or None once it can't be completed.

    What was due while the agency did not have the module (EQC-17), what another schedule replaced
    and what was already checked for that date (EQC-9) are passed over, also while no run of the
    job has brought the rows up to date.
    """
    # Not at the top: asset_due takes made_before from here.
    from cya.obligations.asset_due import open_state

    found = open_state(organization_id, asset_id, item_id, now)
    return found and found.row


def link_for(organization_id, asset_id, item_id, now):
    """The id of the obligation that a first check of the item made now counts for, or None.

    None when nothing is due yet, and when the open one is already done or was exempt when it was
    due: as for a vehicle, a further check then stands on its own. Before its due time it is linked
    also while the asset is out of service, because the asset may be back by then (EQC-12).
    """
    from cya.obligations.asset_due import open_state

    found = open_state(organization_id, asset_id, item_id, now)
    if found is None or exempt_when_due(found.row, now) or is_satisfied(found.row):
        return None
    return str(found.row.pk)


def exempt_when_due(obligation, now):
    """Whether the asset was out of service or issued at its due time: nothing satisfies it then."""
    if obligation.due_at > now:
        return False
    changes = asset_status.history(
        str(obligation.organization_id), str(obligation.asset_id), obligation.due_at
    )
    return asset_status.paused_at(changes, obligation.due_at) is not None


def linked_obligation(organization_id, check_id):
    """The id of the obligation that this check counts for, or None."""
    found = CheckObligationLink.objects.filter(
        organization_id=organization_id, check_record_id=check_id
    ).values_list("obligation_id", flat=True)
    return next((str(pk) for pk in found), None)


def persist_link(check_id, obligation_id, stamp):
    if obligation_id is not None:
        CheckObligationLink.objects.create(
            check_record_id=check_id, obligation_id=obligation_id, ordinal=0, **stamp
        )
