"""Which due time a check of an asset counts for (SPEC §11.12 EQC-9, issue #838).

A check counts for at most one, because the windows of one schedule never overlap: that of the
newest window which is open. The caller holds the lock on the asset, and cya_module_links
refuses a link that does not follow these rules.
"""

from django.db.models import Exists, OuterRef

from cya.checks.models import CheckEvent, CheckObligationLink
from cya.obligations.asset_due import open_state
from cya.obligations.models import ObligationSelection


def is_satisfied(organization_id, obligation_id):
    """A Passed or Failed check that was not corrected or invalidated counts for it (SCH-7)."""
    return (
        CheckObligationLink.objects.filter(
            organization_id=organization_id,
            obligation_id=obligation_id,
            check_record__outcome__in=("PASSED", "FAILED"),
        )
        .exclude(
            Exists(
                CheckEvent.objects.filter(
                    root_check_id=OuterRef("check_record__root_check_id"),
                    event_type="INVALIDATION",
                )
            )
        )
        .exclude(
            Exists(
                CheckEvent.objects.filter(
                    selected_check_id=OuterRef("check_record_id"), event_type="CORRECTION"
                )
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
    found = open_state(organization_id, asset_id, item_id, now)
    return found and found.row


def link_for(organization_id, asset_id, item_id, now):
    """The id of the obligation that a first check of the item made now counts for, or None.

    None when nothing is due yet, and when the open one is already done: as for a vehicle, a
    further check then stands on its own.
    """
    obligation = open_obligation(organization_id, asset_id, item_id, now)
    if obligation is None or is_satisfied(organization_id, obligation.pk):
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
