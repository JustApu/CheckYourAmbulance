"""Which due time a check of an asset counts for (SPEC §11.12 EQC-9, issue #838).

A check counts for at most one, because the windows of one schedule never overlap: that of the
newest window which is open. The caller holds the lock on the asset, and cya_module_links 0012
refuses a link that does not follow these rules.
"""

from django.db.models import Exists, OuterRef, Q

from cya.checks.models import CheckEvent, CheckObligationLink, CheckRecord
from cya.obligations.models import Obligation, ObligationSelection
from cya.obligations.module_breaks import module_breaks
from cya.routing.registries import registered_hooks


def made_before(organization_id, obligations, limits, *, at=None):
    """{first check id: obligation id} of checks that are older than the obligation they were for.

    A check brings its asset up to date before it is recorded. If that failed, the check is recorded
    all the same, without a link, and a later run creates the obligation. A link would claim that the
    obligation was in effect then, so none is added: the check counts by its time. ``limits`` are by
    obligation id. Only checks recorded by ``at`` are named.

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
    return {
        pk: row.pk
        for pk, item_id, made_at in roots.values_list("pk", "asset_item_id", "recorded_at")
        for row in late
        if row.asset_item_id == item_id
        and row.early_at <= made_at < row.recorded_at
        and all(limit is None or made_at < limit for limit in limits[str(row.pk)])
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

    One that was due while the agency did not have the module is passed over, also while no run of
    the job has retired it yet (EQC-17).
    """
    applies = (
        ObligationSelection.all_subjects.filter(
            organization_id=organization_id,
            asset_id=asset_id,
            asset_item_id=item_id,
            due_at=OuterRef("due_at"),
        )
        .order_by("-sequence")
        .values("selected_obligation_id")[:1]
    )
    rows = Obligation.all_subjects.filter(
        organization_id=organization_id,
        asset_id=asset_id,
        asset_item_id=item_id,
        early_at__lte=now,
        pk=applies,
    )
    for ended, resumed in module_breaks():
        rows = rows.exclude(early_at__gte=ended, early_at__lt=resumed, due_at__lt=resumed)
    obligation = rows.order_by("-early_at", "-due_at").first()
    if obligation is None:
        return None
    limits = registered_hooks("ASSET_PROBLEMS")["limits"](organization_id, [obligation])
    ended = any(at is not None and at <= now for at in limits[str(obligation.pk)])
    return None if ended else obligation


def link_for(organization_id, asset_id, item_id, now):
    """The id of the obligation that a first check of the item made now counts for, or None.

    None when nothing is due yet, and when the open one is already done: as for a vehicle, a
    further check then stands on its own.
    """
    obligation = open_obligation(organization_id, asset_id, item_id, now)
    if obligation is None or is_satisfied(obligation):
        return None
    return str(obligation.pk)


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
