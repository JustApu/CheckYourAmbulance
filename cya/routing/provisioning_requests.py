"""Submitting, cancelling and retrying provisioning requests (SPEC 15.0.0 TEN-10; #478 part B).

An active system administrator, never during troubleshooting access, requests a new agency in the
system-administration console. The request is checked as the dry run checks it (the name, the IANA
zone, the administrator's email, the launch gate and the host's capacity). A request that fails a
check is refused with its reason, recorded in the routing audit log, and nothing is queued. An
accepted request is recorded as Queued with the id of the agency it will create; the provisioning
job (cya.routing.provisioning_job) runs it once an operator has approved it on the server (SPEC
15.3.0). The web application runs no provisioning step and cannot approve a request.

A Queued request may be cancelled; a Failed one retried, which queues the same request again (same
agency id, so it never creates a second agency). A Refused request is never retried: a new request
is submitted instead. Needs operator waits for the operator's cleanup.

Each change is one routing transaction: the administrator's row is locked first (as opening
troubleshooting access does), then the request, its routing audit event and its change commit
together. A repeat of the same operation id records nothing new and returns the first result.
The administrator's email is kept on the request only, never in an audit event.
"""

import uuid

from django.db import transaction
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.routing import provisioning, troubleshoot
from cya.routing.audit import OperationConflict, RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    ProvisioningApproval,
    ProvisioningRequest,
    RoutingAuditEvent,
    SystemAdministrator,
)

SUBMIT_ACTION = "PROVISIONING_REQUEST_SUBMIT"
CANCEL_ACTION = "PROVISIONING_REQUEST_CANCEL"
RETRY_ACTION = "PROVISIONING_REQUEST_RETRY"
TARGET = "provisioning_request"


class RequestRefused(ValueError):
    """The change is not permitted; args[0] is a safe reason code."""


def _canonical_uuid(value):
    if not isinstance(value, str):
        return None
    try:
        canonical = str(uuid.UUID(value))
    except ValueError:
        return None
    return canonical if canonical == value else None


def _ids(*values):
    ids = tuple(_canonical_uuid(value) for value in values)
    if None in ids:
        raise RequestRefused("invalid_operation")
    return ids


def _active_actor(actor_id):
    """Lock the acting administrator's row; refuse an inactive one or one troubleshooting.

    Opening troubleshooting access locks the same row first, so no access can open between this
    check and the change.
    """
    exists = (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .select_for_update()
        .filter(pk=actor_id, active=True)
        .exists()
    )
    if not exists:
        raise RequestRefused("system_admin_actor_inactive")
    if troubleshoot.current_access(actor_id) is not None:
        raise RequestRefused("troubleshooting_access_open")


def _snapshot(row):
    return {
        "request_id": str(row.pk),
        "agency_id": str(row.agency_id),
        "name": row.name,
        "time_zone": row.time_zone,
        "synthetic": row.synthetic,
        "modules": row.modules.split(","),
        "state": row.state,
    }


def _replayed(operation_id):
    """The request an earlier, identical submission with this operation id made, or None."""
    return (
        ProvisioningRequest.objects.using(ROUTING_ALIAS).filter(operation_id=operation_id).first()
    )


def submit(*, actor_id, operation_id, name, time_zone, admin_email, synthetic, modules, now=None):
    """Check and queue a request. Returns the ProvisioningRequest; raises RequestRefused.

    modules: the agency's modules (SPEC 16.0.0 TEN-7), at least one; there is no default."""
    actor_id, operation_id = _ids(actor_id, operation_id)
    synthetic = bool(synthetic)
    chosen = ()
    now = now or timezone.now()
    actor = RoutingActor.system_admin(actor_id)
    refusal = None
    with transaction.atomic(using=ROUTING_ALIAS):
        _active_actor(actor_id)
        earlier = _replayed(operation_id)
        if earlier is not None:
            if earlier.requested_by_id != actor_id:
                raise RequestRefused("operation_id_conflict")
            return earlier
        try:
            name = provisioning.check_fields(
                name=name,
                time_zone=time_zone,
                admin_email=admin_email,
                synthetic=synthetic,
                modules=modules,
            )
            chosen = provisioning.check_modules(modules)
            provisioning.check_limits(synthetic=synthetic)
        except provisioning.ProvisioningRefused as error:
            refusal = error.code
        if refusal is not None:
            # Recorded, with nothing queued. A refused attempt names no target: no request exists.
            try:
                record_change(
                    operation_id=operation_id,
                    actor=actor,
                    action=SUBMIT_ACTION,
                    target=None,
                    prior=None,
                    new={"synthetic": synthetic},
                    outcome="REFUSED",
                    reason_code=refusal.upper(),
                )
            except OperationConflict:
                raise RequestRefused("operation_id_conflict") from None
        else:
            row = ProvisioningRequest(
                id=new_id(),
                operation_id=operation_id,
                agency_id=str(uuid.uuid4()),
                name=name,
                time_zone=time_zone,
                admin_email=admin_email.strip(),
                synthetic=synthetic,
                modules=",".join(chosen),
                requested_by_id=actor_id,
                requested_at=now,
                state=ProvisioningRequest.QUEUED,
                state_changed_at=now,
                change_operation_id=operation_id,
            )
            try:
                record_change(
                    operation_id=operation_id,
                    actor=actor,
                    action=SUBMIT_ACTION,
                    target=(TARGET, row.pk),
                    prior=None,
                    new=_snapshot(row),
                    apply=lambda: row.save(using=ROUTING_ALIAS, force_insert=True),
                )
            except OperationConflict:
                raise RequestRefused("operation_id_conflict") from None
            return row
    raise RequestRefused(refusal)


def _change(request_id, *, actor_id, operation_id, action, old, new, refused_code):
    request_id, actor_id, operation_id = _ids(request_id, actor_id, operation_id)
    with transaction.atomic(using=ROUTING_ALIAS):
        _active_actor(actor_id)
        earlier = (
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(operation_id=operation_id).first()
        )
        row = (
            ProvisioningRequest.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=request_id)
            .first()
        )
        if row is None:
            raise RequestRefused("request_not_found")
        if earlier is not None:
            if (earlier.action, earlier.target_id, earlier.actor_id) != (
                action,
                request_id,
                actor_id,
            ):
                raise RequestRefused("operation_id_conflict")
            return row
        if row.state != old:
            raise RequestRefused(refused_code)
        prior = _snapshot(row)
        row.state, row.state_changed_at = new, timezone.now()
        row.change_operation_id = operation_id  # the trigger checks this change's event
        if new == ProvisioningRequest.QUEUED:
            row.reason = ""

        def apply():
            row.save(
                using=ROUTING_ALIAS,
                update_fields=["state", "state_changed_at", "reason", "change_operation_id"],
            )

        try:
            record_change(
                operation_id=operation_id,
                actor=RoutingActor.system_admin(actor_id),
                action=action,
                target=(TARGET, row.pk),
                prior=prior,
                new=_snapshot(row),
                apply=apply,
            )
        except OperationConflict:
            raise RequestRefused("operation_id_conflict") from None
    return row


def cancel(request_id, *, actor_id, operation_id):
    """Cancel a Queued request. Once the job has started it, it cannot be cancelled."""
    return _change(
        request_id,
        actor_id=actor_id,
        operation_id=operation_id,
        action=CANCEL_ACTION,
        old=ProvisioningRequest.QUEUED,
        new=ProvisioningRequest.CANCELLED,
        refused_code="request_not_queued",
    )


def retry(request_id, *, actor_id, operation_id):
    """Queue a Failed request again: the same request, so the same agency id."""
    return _change(
        request_id,
        actor_id=actor_id,
        operation_id=operation_id,
        action=RETRY_ACTION,
        old=ProvisioningRequest.FAILED,
        new=ProvisioningRequest.QUEUED,
        refused_code="request_not_failed",
    )


def recent(limit=50):
    """The newest requests, for the console."""
    rows = list(
        ProvisioningRequest.objects.using(ROUTING_ALIAS).order_by("-requested_at", "-id")[:limit]
    )
    approved = set(
        ProvisioningApproval.objects.using(ROUTING_ALIAS)
        .filter(request_id__in=[row.pk for row in rows])
        .values_list("request_id", flat=True)
    )
    for row in rows:
        row.approved = row.pk in approved
    return rows
