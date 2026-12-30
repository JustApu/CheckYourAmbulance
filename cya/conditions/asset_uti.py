"""Complete an asset's Unable to Inspect, and take that back (SPEC UTI-2, UTI-3, MAZ-6, #838).

Beside ``uti``, which does the same for a vehicle's item under §3.3's roles. Here *manage checks*
completes, and an Administrator who may see the asset's checks takes it back. Neither touches the
problem that the check opened.
"""

from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import digest
from cya.authorization.policy import unable_self_completion_allowed
from cya.checks.asset_links import (
    counts_for,
    exempt_when_due,
    is_satisfied,
    selected_obligation_id,
)
from cya.checks.models import CheckEvent, CheckRecord, DeterminationCheck
from cya.conditions.evaluator import latest_obligation_determination
from cya.conditions.models import ObligationDetermination
from cya.conditions.uti import UnableCompletionError, _uuid
from cya.core.audit_commands import Plan, run_command
from cya.deficiencies import subjects
from cya.deficiencies.commands import _authorizer
from cya.deficiencies.service import stamp
from cya.obligations.models import Obligation


def _explained(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise UnableCompletionError("INVALID_REQUEST", "explanation")
    return value


def _locked_obligation(organization_id, obligation_id):
    """The asset's obligation, with its asset locked; nothing about it changes after that."""
    row = Obligation.all_subjects.filter(
        organization_id=organization_id, pk=obligation_id, asset_id__isnull=False
    ).first()
    if row is None:
        raise UnableCompletionError("NOT_FOUND")
    if subjects.lock_asset(organization_id, str(row.asset_id)) is None:
        raise UnableCompletionError("CONFIGURATION_UNAVAILABLE")
    return row


def _stands(check):
    """The check is the last of its chain, and the chain was not invalidated."""
    return not (
        CheckRecord.all_subjects.filter(predecessor_check_id=check.pk).exists()
        or CheckEvent.objects.filter(
            root_check_id=check.root_check_id, event_type="INVALIDATION"
        ).exists()
    )


def _run(prepare, *, action, command_type, request, subject, organization_id, actor_id, **context):
    canonical_id(organization_id)
    canonical_id(actor_id)
    _uuid(context["operation_id"], "operation_id")
    return run_command(
        organization_id=organization_id,
        command_type=command_type,
        request_digest=digest(request),
        authorize=_authorizer(organization_id, actor_id, action, asset_id=subject),
        prepare=subjects.owned(prepare, subject),
        **context,
    )


def _plan(body, apply, organization_id):
    return Plan(
        response_body=body,
        apply=apply,
        response_status=201,
        target_type="ORGANIZATION",
        target_id=organization_id,
        new_snapshot={"schema_version": 1, "values": body},
    )


def complete_unable_asset_obligation(
    *, obligation_id, check_id, explanation, organization_id, **context
):
    """Mark the due time of an item that could not be inspected as complete."""
    _uuid(obligation_id, "obligation_id")
    _uuid(check_id, "check_id")
    explanation = _explained(explanation)
    determination_id = new_id()

    def prepare(actor):
        obligation = _locked_obligation(organization_id, obligation_id)
        check = CheckRecord.all_subjects.filter(
            organization_id=organization_id, asset_id=obligation.asset_id, pk=check_id
        ).first()
        if check is None:
            raise UnableCompletionError("NOT_FOUND", "check_id")
        if (
            check.outcome != "UNABLE_TO_INSPECT"
            or not counts_for(check, obligation)
            or not _stands(check)
        ):
            raise UnableCompletionError("INELIGIBLE_CHECK", "check_id")
        if selected_obligation_id(obligation) != obligation_id or exempt_when_due(
            obligation, timezone.now()
        ):
            raise UnableCompletionError("INELIGIBLE_OBLIGATION", "obligation_id")
        if check.actor_user_id == actor.user.pk and not unable_self_completion_allowed(
            actor.user.pk, check.actor_user_id
        ):
            raise UnableCompletionError("SELF_COMPLETION_NOT_ALLOWED", "check_id")
        prior = latest_obligation_determination(organization_id, obligation_id, for_update=True)
        # What was taken back, or replaced and applies again, may be completed anew.
        if prior is not None and prior.determination_type not in ("INVALIDATED", "SUPERSEDED"):
            raise UnableCompletionError("OBLIGATION_ALREADY_DETERMINED")
        if is_satisfied(obligation):
            raise UnableCompletionError("OBLIGATION_ALREADY_SATISFIED")

        def apply(receipt, current):
            values = {"organization_id": organization_id, **stamp(receipt, current)}
            ObligationDetermination.objects.create(
                id=determination_id,
                obligation_id=obligation_id,
                due_at=obligation.due_at,
                determination_type="SUPERVISOR_COMPLETED",
                explanation=explanation,
                evaluated_inputs={"check_id": check_id},
                prior_determination=prior,
                **values,
            )
            DeterminationCheck.objects.create(
                determination_id=determination_id, check_record_id=check_id, **values
            )

        body = {
            "determination_id": determination_id,
            "obligation_id": obligation_id,
            "check_id": check_id,
        }
        return _plan(body, apply, organization_id)

    return _run(
        prepare,
        action="complete_unable_inspect",
        command_type="SUPERVISOR_COMPLETE_UNABLE",
        request={"obligation": obligation_id, "check": check_id, "explanation": explanation},
        subject=obligation_id,
        organization_id=organization_id,
        **context,
    )


def invalidate_asset_completion(*, determination_id, explanation, organization_id, **context):
    """Take a completion back; the due time is unmet again and the completion stays in history."""
    _uuid(determination_id, "determination_id")
    explanation = _explained(explanation)
    child_id = new_id()

    def prepare(_actor):
        prior = ObligationDetermination.objects.filter(
            organization_id=organization_id, pk=determination_id
        ).first()
        if prior is None or prior.obligation_id is None:
            raise UnableCompletionError("NOT_FOUND")
        obligation = _locked_obligation(organization_id, prior.obligation_id)
        if (
            prior.determination_type != "SUPERVISOR_COMPLETED"
            or latest_obligation_determination(organization_id, obligation.pk, for_update=True)
            != prior
        ):
            raise UnableCompletionError("NOT_CURRENT_DETERMINATION")

        def apply(receipt, current):
            ObligationDetermination.objects.create(
                id=child_id,
                organization_id=organization_id,
                obligation_id=prior.obligation_id,
                due_at=prior.due_at,
                determination_type="INVALIDATED",
                prior_determination=prior,
                explanation=explanation,
                evaluated_inputs={"invalidated_determination_id": determination_id},
                **stamp(receipt, current),
            )

        body = {"determination_id": child_id, "invalidated_determination_id": determination_id}
        return _plan(body, apply, organization_id)

    return _run(
        prepare,
        action="invalidate_unable_completion",
        command_type="SUPERVISOR_COMPLETION_INVALIDATION",
        request={"determination": determination_id, "explanation": explanation},
        subject=determination_id,
        organization_id=organization_id,
        **context,
    )
