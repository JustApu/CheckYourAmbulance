"""Starting and cancelling an agency's offboarding (SPEC 14.0.0 TEN-14; issue #335, part A).

When an agency's subscription ends, an active system administrator starts offboarding in the
system-administration console, with a reason. The agency's state becomes OFFBOARDING and its
database's drop falls due OFFBOARDING_DAYS later. Until the drop, an active system administrator
may cancel it, with a reason, which returns the agency to the state it had before.

Every check that requires an ACTIVE agency refuses an OFFBOARDING one: sign-in, the request
middleware, live-update sockets and the recurring jobs (for_agencies). So in this part the agency is
refused everywhere while offboarding, except as part B allows its Administrators read-only
access. The warnings and the drop are part C (cya.routing.offboarding_jobs); cancelling is refused
once the drop has begun.

Each start and cancellation is one routing transaction: the offboarding record, the state change
(checked by the routing_agency trigger of migration 0014) and the routing audit event with its
outbox copy for the agency's own audit log (TEN-9) commit together, or none does. A retried form
post with the same operation id returns the first result without changing anything again.
"""

import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from cya.routing.audit import OperationConflict, RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    OFFBOARDING_DAYS,
    OFFBOARDING_REASON_MAX,
    OFFBOARDING_REASON_MIN,
    Agency,
    AgencyDrop,
    AgencyOffboarding,
    AgencyOffboardingEnd,
    SystemAdministrator,
)

START_ACTION = "AGENCY_OFFBOARDING_START"
CANCEL_ACTION = "AGENCY_OFFBOARDING_CANCEL"
STARTABLE = (Agency.ACTIVE, Agency.SUSPENDED)


class OffboardingRefused(ValueError):
    """The change is not permitted; args[0] is a safe reason code."""


def _canonical_uuid(value):
    if not isinstance(value, str):
        return None
    try:
        canonical = str(uuid.UUID(value))
    except ValueError:
        return None
    return canonical if canonical == value else None


def _reason(value):
    if not isinstance(value, str):
        raise OffboardingRefused("invalid_reason")
    value = " ".join(value.split())
    if not OFFBOARDING_REASON_MIN <= len(value) <= OFFBOARDING_REASON_MAX:
        raise OffboardingRefused("invalid_reason")
    return value


def _ids(agency_id, actor_id, operation_id):
    ids = tuple(_canonical_uuid(value) for value in (agency_id, actor_id, operation_id))
    if None in ids:
        raise OffboardingRefused("invalid_operation")
    return ids


def _active_actor(actor_id):
    exists = (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .select_for_update()
        .filter(pk=actor_id, active=True)
        .exists()
    )
    if not exists:
        raise OffboardingRefused("system_admin_actor_inactive")


def _locked_agency(agency_id):
    agency = Agency.objects.using(ROUTING_ALIAS).select_for_update().filter(pk=agency_id).first()
    if agency is None:
        raise OffboardingRefused("agency_not_found")
    return agency


def _set_state(agency_id, state):
    # The runtime may update only this column; the routing_agency trigger checks the move.
    Agency.objects.using(ROUTING_ALIAS).filter(pk=agency_id).update(state=state)


def _recheck_view_as(agency_id):
    # Open view-as connections of the agency check it again once this commits (TEN-15).
    from cya.view_as.closing import recheck_agency

    recheck_agency(agency_id)


def open_offboarding(agency_id):
    """The agency's open offboarding (no end yet), or None. At most one is open at a time."""
    return (
        AgencyOffboarding.objects.using(ROUTING_ALIAS)
        .filter(agency_id=agency_id, end__isnull=True)
        .order_by("-started_at", "-id")
        .first()
    )


def _start_snapshot(row):
    return {
        "agency_id": str(row.agency_id),
        "state": Agency.OFFBOARDING,
        "prior_state": row.prior_state,
        "reason": row.reason,
        "started_at": row.started_at.isoformat(),
        "drop_due_at": row.drop_due_at.isoformat(),
    }


def start_offboarding(agency_id, *, actor_id, operation_id, reason, now=None):
    """Start the agency's offboarding; returns its AgencyOffboarding row."""
    agency_id, actor_id, operation_id = _ids(agency_id, actor_id, operation_id)
    reason = _reason(reason)
    now = now or timezone.now()
    with transaction.atomic(using=ROUTING_ALIAS):
        _active_actor(actor_id)
        agency = _locked_agency(agency_id)
        earlier = (
            AgencyOffboarding.objects.using(ROUTING_ALIAS).filter(operation_id=operation_id).first()
        )
        if earlier is not None:
            # A retried form post: the same request finds its first result; any other is refused.
            if (str(earlier.agency_id), str(earlier.administrator_id), earlier.reason) != (
                agency_id,
                actor_id,
                reason,
            ):
                raise OffboardingRefused("operation_id_conflict")
            return earlier
        if agency.state not in STARTABLE:
            raise OffboardingRefused("agency_not_startable")
        row = AgencyOffboarding(
            agency_id=agency_id,
            administrator_id=actor_id,
            prior_state=agency.state,
            reason=reason,
            started_at=now,
            drop_due_at=now + timedelta(days=OFFBOARDING_DAYS),
            operation_id=operation_id,
        )

        def apply():
            # The record first: the trigger lets the state move only while it is open.
            row.save(using=ROUTING_ALIAS)
            _set_state(agency_id, Agency.OFFBOARDING)

        try:
            with transaction.atomic(using=ROUTING_ALIAS):
                recorded = record_change(
                    operation_id=operation_id,
                    actor=RoutingActor.system_admin(actor_id),
                    action=START_ACTION,
                    target=("agency_offboarding", str(row.pk)),
                    prior={"agency_id": agency_id, "state": agency.state},
                    new=_start_snapshot(row),
                    apply=apply,
                    agency=agency_id,
                )
        except OperationConflict:
            raise OffboardingRefused("operation_id_conflict") from None
        if recorded.replayed:
            # An identical request committed first while this one waited on the operation key.
            return AgencyOffboarding.objects.using(ROUTING_ALIAS).get(operation_id=operation_id)
        _recheck_view_as(agency_id)
    return row


def cancel_offboarding(agency_id, *, actor_id, operation_id, reason, now=None):
    """Cancel the agency's open offboarding; returns its AgencyOffboardingEnd row."""
    agency_id, actor_id, operation_id = _ids(agency_id, actor_id, operation_id)
    reason = _reason(reason)
    now = now or timezone.now()
    with transaction.atomic(using=ROUTING_ALIAS):
        _active_actor(actor_id)
        agency = _locked_agency(agency_id)
        earlier = (
            AgencyOffboardingEnd.objects.using(ROUTING_ALIAS)
            .select_related("offboarding")
            .filter(operation_id=operation_id)
            .first()
        )
        if earlier is not None:
            if (
                earlier.outcome,
                str(earlier.offboarding.agency_id),
                str(earlier.administrator_id),
                earlier.reason,
            ) != (AgencyOffboardingEnd.CANCELLED, agency_id, actor_id, reason):
                raise OffboardingRefused("operation_id_conflict")
            return earlier
        offboarding = open_offboarding(agency_id)
        if agency.state != Agency.OFFBOARDING or offboarding is None:
            raise OffboardingRefused("agency_not_offboarding")
        # Once the drop has begun it cannot be cancelled (part C; the end trigger refuses too).
        if AgencyDrop.objects.using(ROUTING_ALIAS).filter(offboarding=offboarding).exists():
            raise OffboardingRefused("drop_begun")
        end = AgencyOffboardingEnd(
            offboarding=offboarding,
            outcome=AgencyOffboardingEnd.CANCELLED,
            administrator_id=actor_id,
            reason=reason,
            ended_at=now,
            operation_id=operation_id,
        )

        def apply():
            # The end first: the trigger lets the agency leave OFFBOARDING only once it exists.
            end.save(using=ROUTING_ALIAS)
            _set_state(agency_id, offboarding.prior_state)

        try:
            with transaction.atomic(using=ROUTING_ALIAS):
                recorded = record_change(
                    operation_id=operation_id,
                    actor=RoutingActor.system_admin(actor_id),
                    action=CANCEL_ACTION,
                    target=("agency_offboarding", str(offboarding.pk)),
                    prior={"agency_id": agency_id, "state": Agency.OFFBOARDING},
                    new={
                        "agency_id": agency_id,
                        "state": offboarding.prior_state,
                        "reason": reason,
                        "cancelled_at": now.isoformat(),
                    },
                    apply=apply,
                    agency=agency_id,
                )
        except OperationConflict:
            raise OffboardingRefused("operation_id_conflict") from None
        if recorded.replayed:
            return AgencyOffboardingEnd.objects.using(ROUTING_ALIAS).get(operation_id=operation_id)
        _recheck_view_as(agency_id)
    return end
