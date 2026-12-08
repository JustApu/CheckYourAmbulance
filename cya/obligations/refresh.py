"""Transaction-tail routing from immutable command effects to affected projection rows.

Inspect committed-intent rows by their receipt, including secondary effects (withdrawn Unable
completions and suspension ends). Bulk inserts are included; no ORM signals/on_commit cache
updates are used. Existing publication/kit/binding reconciliation still appends selections in
its own audited transactions; those transactions refresh their replacements and retirements.
"""

from django.db.models import Q

from cya.checks.models import CheckEvent, CheckObligationLink, CheckRecord
from cya.conditions.models import ObligationDetermination
from cya.deficiencies.models import CheckSuspension
from cya.obligations.current import refresh_obligations
from cya.obligations.models import Obligation, ObligationSelection
from cya.obligations.state import NO_KIT

CHECK_COMMANDS = frozenset(("CHECK_RECORD", "CHECK_CORRECTION", "CHECK_INVALIDATION"))
# SPEC 8.0.0 INV-8 (issue #9 Part B5): invalidates the batch's check chains (check_event rows,
# UTI-3 determinations) and voids its seal substitutions.
PAPER_INVALIDATION = "PAPER_ENTRY_BATCH_INVALIDATION"
DETERMINATION_COMMANDS = frozenset(
    (
        "RECORD_OBLIGATION_DETERMINATION",
        "SUPERVISOR_COMPLETE_UNABLE",
        "SUPERVISOR_COMPLETION_INVALIDATION",
        "INGEST_ROSTER_SNAPSHOT",
        "INGEST_ROSTER_UNAVAILABLE",
        "RECORD_SESSION_ROSTER_CORRECTION",
    )
)
# SCHEDULE_ZONE_CHANGE (SPEC 15.1.0 TIME-5; issue #481) retires obligations as generation does: a
# SUPERSEDED determination and a RETIRE selection of each.
OBLIGATION_COMMANDS = frozenset(
    ("OBLIGATIONS_RECONCILE", "AD_HOC_INSPECTION_REQUEST", "SCHEDULE_ZONE_CHANGE")
)


def refresh_for_receipt(receipt):
    """Run after ALL domain effects, before success audit/COMMIT. Any failure rolls back both."""
    kind, org = receipt.command_type, str(receipt.organization_id)
    ids = set()
    if kind in CHECK_COMMANDS or kind == PAPER_INVALIDATION:
        roots = set(
            CheckRecord.objects.filter(command=receipt).values_list("root_check_id", flat=True)
        )
        roots.update(
            CheckEvent.objects.filter(command=receipt).values_list("root_check_id", flat=True)
        )
        ids.update(
            CheckObligationLink.objects.filter(
                organization_id=org,
                check_record__root_check_id__in=roots,
            ).values_list("obligation_id", flat=True)
        )
    if kind in CHECK_COMMANDS | DETERMINATION_COMMANDS | OBLIGATION_COMMANDS | {PAPER_INVALIDATION}:
        ids.update(
            ObligationDetermination.objects.filter(command=receipt).values_list(
                "obligation_id", flat=True
            )
        )
    if kind in OBLIGATION_COMMANDS:
        ids.update(Obligation.objects.filter(command=receipt).values_list("pk", flat=True))
        for current, previous in ObligationSelection.objects.filter(command=receipt).values_list(
            "selected_obligation_id",
            "previous_selection__selected_obligation_id",
        ):
            ids.update(i for i in (current, previous) if i)
    if kind in ("SEAL_RESEAL", "SEAL_SUBSTITUTE"):
        # These links are distinct evidence, but their effects must reach the current
        # projection in the same transaction as the receipt and historical evidence.
        from cya.seals.models import SealInspectionObligation, SealSubstitutionObligation

        for model in (SealInspectionObligation, SealSubstitutionObligation):
            ids.update(
                model.objects.filter(organization_id=org, command=receipt).values_list(
                    "obligation_id", flat=True
                )
            )
    if kind == PAPER_INVALIDATION:
        # The batch's substitutions are void from now: their obligations are re-derived.
        from cya.paper.models import PaperEntryInvalidationEvent
        from cya.seals.models import SealInspectionObligation, SealSubstitutionObligation

        batches = PaperEntryInvalidationEvent.objects.filter(command=receipt).values("batch_id")
        ids.update(
            SealSubstitutionObligation.objects.filter(
                Q(substitution__paper_entry_batch_id__in=batches)
                # A substitution that relied on one of its paper reseals is void too.
                | Q(substitution__seal_event__paper_entry_batch_id__in=batches),
                organization_id=org,
            ).values_list("obligation_id", flat=True)
        )
        # So are the inspections of its paper reseals.
        ids.update(
            SealInspectionObligation.objects.filter(
                organization_id=org,
                inspection_item__inspection__reseal__paper_entry_batch_id__in=batches,
            ).values_list("obligation_id", flat=True)
        )
    # Vehicle status is read-time evidence. Keeping it out of projection facts means a status
    # command never refreshes and locks every future routine obligation on the vehicle.
    if kind in CHECK_COMMANDS or kind.startswith("DEFICIENCY_"):
        for suspension in CheckSuspension.objects.filter(command=receipt).select_related(
            "prior_suspension"
        ):
            start = suspension if suspension.action == "START" else suspension.prior_suspension
            units = [start.instance_key]
            if start.instance_key == NO_KIT and not start.kit_requirement_id:
                # Per item until issue #256 C3: also the item's requirement streams.
                from cya.checklists.models import VehicleItemRequirement

                units += [
                    str(pk)
                    for pk in VehicleItemRequirement.objects.filter(
                        organization_id=org, vehicle_id=start.vehicle_id, item_id=start.item_id
                    ).values_list("pk", flat=True)
                ]
            ids.update(
                Obligation.objects.filter(
                    organization_id=org,
                    vehicle_id=start.vehicle_id,
                    item_id=start.item_id,
                    kit_key__in=units,
                    routine=True,
                    grace_at__gte=start.recorded_at,
                ).values_list("pk", flat=True)
            )
    if ids:
        # Some early conditional-rule records deliberately name not-yet-materialized obligations.
        actual = Obligation.objects.filter(organization_id=org, pk__in=ids).values_list(
            "pk", flat=True
        )
        refresh_obligations(org, actual)
