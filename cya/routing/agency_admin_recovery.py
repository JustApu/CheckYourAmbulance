"""Recover an agency's Administrator access (issue #453; owner decisions 2026-12-06).

When an agency's own Administrators cannot act, one system administrator (console) or the operator
(server command, `recover_agency_administrator`) adds an Administrator, with a required reason. No
second approval, and no email: the action is only logged, in the agency's own audit log and in the
routing audit log, which is copied into the agency's audit log. The agency's Administrators see
it under Administration → System administrator access, and the grant in Role history.

This is the one write the system-administration side makes in an agency's data. It writes nothing
else, and troubleshooting access stays read-only.

The email must be on a domain verified for the agency. Then:
- no account has that email: a new unbound account (TEN-5) is created with Crew and Administrator;
  it binds at its first verified sign-in;
- exactly one active account has it (bound or unbound): it is granted Administrator;
- it already is an Administrator, only inactive accounts have it, or several active accounts do:
  refused, changing nothing.

Order and retries. Both steps run under the agency's TEN-11 request lease, whose routing
transaction stays open throughout, so a migration or restore fence refuses them.
1. Inside the agency's transaction, before any agency write, the routing event and its outbox row
   are inserted in the lease's routing transaction. That reserves the operation id: one the routing
   log already holds for another request is refused there, and nothing is written in the agency.
2. The agency's writes follow in that transaction: a RECOVER_ADMINISTRATOR receipt whose
   deterministic operation id comes from the request's operation id, the role grants it links, and
   its agency audit row. The agency commits, then the routing transaction.
A retry with the same operation id finds the receipt, checks that it is the same request, changes
nothing more in the agency, and records the routing event if the routing commit failed before.
"""

import json
from dataclasses import dataclass

from django.db import transaction
from django.db.models.functions import Lower

from cya.accounts.administration import AccountRequestInvalid, email_domain, new_account
from cya.accounts.fields import new_id
from cya.routing import names
from cya.routing.audit import OperationConflict, RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS, use_agency
from cya.routing.models import Agency, AgencyDomain, RoutingAuditEvent, SystemAdministrator
from cya.routing.schema import SchemaBehind, request_lease, require_current_schema

ACTION = "AGENCY_ADMINISTRATOR_RECOVERED"
COMMAND_TYPE = "RECOVER_ADMINISTRATOR"
SERVICE_IDENTITY = "system-admin.recovery"
MAX_REASON = 120


class RecoveryRefused(Exception):
    """Refused with a fixed code (args[0]); nothing changed."""


@dataclass(frozen=True)
class Recovery:
    """The account made an Administrator; replayed when the agency already had this recovery."""

    agency_id: str
    user_id: str | None
    created: bool
    replayed: bool = False
    dry_run: bool = False


def clean_reason(value):
    """The reason on one line, printable characters only; "" if none."""
    if not isinstance(value, str):
        return ""
    return " ".join("".join(ch for ch in value if ch.isprintable()).split())


def _canonical(value):
    try:
        from uuid import UUID

        text = str(value)
        return text if str(UUID(text)) == text else None
    except (TypeError, ValueError, AttributeError):
        return None


def _check_actor(actor, *, lock=False):
    if actor.kind != "SYSTEM_ADMIN":
        return
    rows = SystemAdministrator.objects.using(ROUTING_ALIAS).filter(pk=actor.id, active=True)
    if lock:
        rows = rows.select_for_update()
    if not rows.exists():
        raise RecoveryRefused("system_admin_actor_inactive")


def _administrator_email(actor):
    """The system administrator's email, for the agency's copy of the event: the agency's
    Administrators cannot read the routing database (as troubleshooting access does)."""
    if actor.kind != "SYSTEM_ADMIN":
        return None
    return (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .filter(pk=actor.id)
        .values_list("email", flat=True)
        .first()
    )


def _request_digest(email, reason, actor):
    """The agency receipt's digest. It binds the actor too, so a retry by anyone else, or by an
    operator under another label, is a conflict rather than a replay that would record them as the
    one who acted (Codex, PR #454 comment 7471102323)."""
    from cya.authorization.persistence import digest

    return digest(
        {
            "command": COMMAND_TYPE,
            "email": email.lower(),
            "reason": reason,
            "actor": [actor.kind, actor.id, actor.label],
        }
    )


def _apply_in_agency(
    agency_id, email, reason, operation_id, *, actor, dry_run, reserve, check_new_request
):
    """The agency's part, in the selected agency database; returns Recovery.

    reserve(recovery) records the routing event in the caller's open routing transaction. It runs
    inside this agency transaction before any agency write, so an operation id that the routing
    log already holds for another request refuses here and the agency transaction rolls back
    (Codex, PR #454 comment 7470576305).

    check_new_request() runs only when the agency has no receipt for this operation: a retry of a
    committed request replays it, whatever has changed since.
    """
    from cya.accounts.models import User
    from cya.authorization.backend import load_state
    from cya.authorization.lifecycle import RoleChange, plan_initial_crew
    from cya.authorization.locking import locked_identities
    from cya.authorization.persistence import DatabaseRoleBackend, append_change
    from cya.authorization.policy import Role
    from cya.core.audit_repository import append_audit, append_receipt
    from cya.core.models import CommandReceipt
    from tools.command_identity import worker_operation_id

    # A JSON array, as worker job keys are (tools.command_identity).
    job_key = json.dumps([operation_id], separators=(",", ":"))
    receipt_operation = str(worker_operation_id(agency_id, SERVICE_IDENTITY, COMMAND_TYPE, job_key))
    request_digest = _request_digest(email, reason, actor)
    backend = DatabaseRoleBackend()
    with transaction.atomic(durable=True):
        from cya.accounts.models import Organization

        organization = Organization.objects.select_for_update().filter(pk=agency_id).first()
        if organization is None:
            raise RecoveryRefused("agency_not_active")
        earlier = CommandReceipt.objects.filter(
            organization_id=agency_id, operation_id=receipt_operation
        ).first()
        if earlier is not None:
            if earlier.request_digest != request_digest or earlier.command_type != COMMAND_TYPE:
                raise RecoveryRefused("operation_id_conflict")
            body = earlier.response_body
            recovery = Recovery(agency_id, body["user_id"], bool(body["created"]), replayed=True)
            if not dry_run and not _routing_event_recorded(
                operation_id, agency_id, actor, {**body, "reason": reason}
            ):
                reserve(recovery)
            return recovery
        if not organization.active:
            raise RecoveryRefused("agency_not_active")
        check_new_request()
        matches = list(
            User.objects.annotate(lower_email=Lower("email"))
            .filter(organization_id=agency_id, lower_email=email.lower())
            .order_by("pk")
        )
        active = [user for user in matches if user.active]
        if len(active) > 1:
            raise RecoveryRefused("email_ambiguous")
        if matches and not active:
            raise RecoveryRefused("account_inactive")
        target = active[0] if active else None
        if target is not None and Role.ADMINISTRATOR in load_state(backend, target).grants:
            raise RecoveryRefused("already_administrator")
        created = target is None
        bound = not created and target.idp_subject is not None
        if dry_run:
            return Recovery(agency_id, None if created else str(target.pk), created, dry_run=True)
        user_id = new_id() if created else str(target.pk)
        reserve(Recovery(agency_id, user_id, created))
        correlation_id = new_id()
        receipt = append_receipt(
            organization=organization,
            operation_id=receipt_operation,
            service_identity=SERVICE_IDENTITY,
            job_key=job_key,
            command_type=COMMAND_TYPE,
            request_digest=request_digest,
            response_status=200,
            # The actor and reason let complete_recovery restore a lost routing event as it was.
            response_body={
                "code": "SAVED",
                "user_id": user_id,
                "created": created,
                "actor": [actor.kind, actor.id, actor.label],
                "reason": reason,
            },
            correlation_id=correlation_id,
        )
        roles = []
        if created:
            user = User(id=user_id, organization_id=agency_id, email=email, display_name="")
            user.save(force_insert=True)
            append_change(
                user=user,
                change=plan_initial_crew(load_state(backend, user)),
                receipt=receipt,
                actor_roles=(),
            )
            roles.append(Role.CREW.value)
        with locked_identities(agency_id, [user_id]) as (_organization, users):
            user = users[user_id]
            state = load_state(backend, user)
            append_change(
                user=user,
                change=RoleChange(Role.ADMINISTRATOR, "GRANT", None, state.sequence + 1),
                receipt=receipt,
                actor_roles=(),
            )
        roles.append(Role.ADMINISTRATOR.value)
        # The reason is kept in the routing event, which the agency's Administrators see;
        # the agency row records what changed. Emails stay in the user table.
        append_audit(
            organization=organization,
            command=receipt,
            service_identity=SERVICE_IDENTITY,
            job_key=job_key,
            roles_at_time=[],
            request_attempt_id=operation_id,
            correlation_id=correlation_id,
            action=COMMAND_TYPE,
            outcome="SUCCEEDED",
            target_type="USER",
            target_id=user_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"granted": roles, "created": created, "bound": bound},
            },
        )
    return Recovery(agency_id, user_id, created)


def _routing_event_recorded(operation_id, agency_id, actor, body):
    """True if the routing log holds this recovery's event; None of it if absent.

    Anything else under the operation id (another action, outcome, reason code, agency, actor,
    target or request) is a conflict, never "already recorded" (Codex, PR #454, review notes
    04:53 and 05:12).
    """
    event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(operation_id=operation_id).first()
    if event is None:
        return False
    new = event.new_snapshot or {}
    matches = (
        event.action == ACTION
        and event.outcome == "SUCCEEDED"
        and event.reason_code is None
        and event.prior_snapshot is None
        and str(event.agency_id) == agency_id
        and event.actor_kind == actor.kind
        and (str(event.actor_id) if event.actor_id is not None else None) == actor.id
        and event.actor_label == actor.label
        and event.target_type == "agency_user"
        and str(event.target_id) == body["user_id"]
        and new.get("user_id") == body["user_id"]
        and new.get("created") == bool(body["created"])
        and new.get("role") == "ADMINISTRATOR"
        and new.get("reason") == body["reason"]
    )
    if not matches:
        raise RecoveryRefused("operation_id_conflict")
    return True


@dataclass(frozen=True)
class Completion:
    agency_id: str
    user_id: str
    restored: bool


def complete_recovery(*, agency_id, operation_id, reason, repaired_by):
    """Record the routing event of a recovery the agency committed but the routing log lost.

    For the operator (Codex, PR #454 comments 7472096862 and 7472107218): if the original system
    administrator has been deactivated, neither the console nor a new command run can replay the
    request. This changes nothing in the agency and grants nothing. It requires the agency's
    receipt for the operation and records the event under the actor the receipt names, adding who
    repaired it and why. A second run, or one after the event exists, changes nothing. A fenced or
    behind agency refuses, as for any request (TEN-11).
    """
    from cya.core.models import CommandReceipt
    from tools.command_identity import worker_operation_id

    agency_id, operation_id = _canonical(agency_id), _canonical(operation_id)
    if agency_id is None or operation_id is None:
        raise RecoveryRefused("invalid_operation")
    reason = clean_reason(reason)
    if not reason or len(reason) > MAX_REASON:
        raise RecoveryRefused("invalid_reason")
    if not isinstance(repaired_by, str) or not repaired_by or len(repaired_by) > 80:
        raise ValueError("repaired_by is a label of 1 to 80 characters")
    agency = (
        Agency.objects.using(ROUTING_ALIAS)
        .filter(pk=agency_id, state__in=[Agency.ACTIVE, Agency.SUSPENDED])
        .only("id", "database_name")
        .first()
    )
    if agency is None:
        raise RecoveryRefused("agency_not_active")
    try:
        names.matching(str(agency.pk), agency.database_name)
    except (names.InvalidDatabaseName, ValueError):
        raise RecoveryRefused("agency_unavailable") from None
    job_key = json.dumps([operation_id], separators=(",", ":"))
    receipt_operation = str(worker_operation_id(agency_id, SERVICE_IDENTITY, COMMAND_TYPE, job_key))
    with request_lease(agency_id) as live:
        if live is None or live[0]:
            raise RecoveryRefused("agency_unavailable")
        maintenance, generation = live
        with use_agency(agency_id, agency.database_name):
            try:
                require_current_schema(agency_id, maintenance, generation)
            except SchemaBehind:
                raise RecoveryRefused("agency_unavailable") from None
            receipt = CommandReceipt.objects.filter(
                organization_id=agency_id,
                operation_id=receipt_operation,
                command_type=COMMAND_TYPE,
            ).first()
        body = receipt.response_body if receipt is not None else None
        if not isinstance(body, dict) or not isinstance(body.get("actor"), list):
            raise RecoveryRefused("no_committed_request")
        kind, actor_id, label = body["actor"]
        actor = RoutingActor(kind, actor_id, label)
        user_id = body["user_id"]
        if _routing_event_recorded(operation_id, agency_id, actor, body):
            return Completion(agency_id, user_id, restored=False)
        try:
            with transaction.atomic(using=ROUTING_ALIAS):
                record_change(
                    operation_id=operation_id,
                    actor=actor,
                    action=ACTION,
                    target=("agency_user", user_id),
                    prior=None,
                    new={
                        "user_id": user_id,
                        "created": bool(body["created"]),
                        "role": "ADMINISTRATOR",
                        "reason": body["reason"],
                        "administrator_email": _administrator_email(actor),
                        "repaired_by": repaired_by,
                        "repair_reason": reason,
                    },
                    agency=agency_id,
                )
        except OperationConflict:
            # Another run recorded it first; the unique key now holds this recovery's event.
            if _routing_event_recorded(operation_id, agency_id, actor, body):
                return Completion(agency_id, user_id, restored=False)
            raise RecoveryRefused("operation_id_conflict") from None
    return Completion(agency_id, user_id, restored=True)


def recover_agency_administrator(*, agency_id, email, reason, actor, operation_id, dry_run=False):
    """Make the email an Administrator of the agency; returns Recovery or raises RecoveryRefused."""
    agency_id, operation_id = _canonical(agency_id), _canonical(operation_id)
    if agency_id is None or operation_id is None:
        raise RecoveryRefused("invalid_operation")
    if not isinstance(actor, RoutingActor):
        raise TypeError("actor must be a RoutingActor")
    try:
        email = new_account(email).email
    except AccountRequestInvalid:
        raise RecoveryRefused("invalid_email") from None
    reason = clean_reason(reason)
    if not reason or len(reason) > MAX_REASON:
        raise RecoveryRefused("invalid_reason")
    agency = (
        Agency.objects.using(ROUTING_ALIAS)
        # A suspended agency can still replay a committed request (see check_new_request).
        .filter(pk=agency_id, state__in=[Agency.ACTIVE, Agency.SUSPENDED])
        .only("id", "database_name")
        .first()
    )
    if agency is None:
        raise RecoveryRefused("agency_not_active")
    try:
        names.matching(str(agency.pk), agency.database_name)
    except (names.InvalidDatabaseName, ValueError):
        raise RecoveryRefused("agency_unavailable") from None
    domain = email_domain(email)
    if domain is None:
        raise RecoveryRefused("domain_not_verified")
    with request_lease(agency_id) as live:
        if live is None or live[0]:
            raise RecoveryRefused("agency_unavailable")
        maintenance, generation = live

        def check_new_request():
            # Only a new request runs these. A retry of one the agency already committed replays
            # it, so a routing record lost at commit is restored even if the agency was suspended,
            # the domain removed or the administrator deactivated since (Codex, PR #454 comments
            # 7471587917 and 7471781649). A fenced or behind agency still takes no request.
            #
            # The lease's shared lock on the agency's routing row keeps its state as read here
            # until the routing transaction commits.
            if not (
                Agency.objects.using(ROUTING_ALIAS)
                .filter(pk=agency_id, state=Agency.ACTIVE)
                .exists()
            ):
                raise RecoveryRefused("agency_not_active")
            #
            # Both row locks are held by this routing transaction until it commits: the
            # administrator cannot be deactivated, nor the domain removed, between the agency's
            # write and its routing record; removing the domain waits for the recovery or finds
            # it done (Codex, PR #454 comment 7470604478).
            _check_actor(actor, lock=True)
            if (
                not AgencyDomain.objects.using(ROUTING_ALIAS)
                .select_for_update()
                .filter(agency_id=agency_id, domain=domain, verified_at__isnull=False)
                .exists()
            ):
                raise RecoveryRefused("domain_not_verified")

        def reserve(recovery):
            # The routing event's insert holds the operation id's unique key in this routing
            # transaction (the lease's), which commits only after the agency's transaction. A
            # conflicting id raises before any agency write. If the routing commit itself fails
            # after the agency committed, a retry with the same id finds the agency's receipt and
            # records the event then.
            try:
                with transaction.atomic(using=ROUTING_ALIAS):
                    record_change(
                        operation_id=operation_id,
                        actor=actor,
                        action=ACTION,
                        target=("agency_user", recovery.user_id),
                        prior=None,
                        new={
                            "user_id": recovery.user_id,
                            "created": recovery.created,
                            "role": "ADMINISTRATOR",
                            "reason": reason,
                            "administrator_email": _administrator_email(actor),
                        },
                        agency=agency_id,
                    )
            except OperationConflict:
                raise RecoveryRefused("operation_id_conflict") from None

        with use_agency(agency_id, agency.database_name):
            try:
                require_current_schema(agency_id, maintenance, generation)
            except SchemaBehind:
                raise RecoveryRefused("agency_unavailable") from None
            recovery = _apply_in_agency(
                agency_id,
                email,
                reason,
                operation_id,
                actor=actor,
                dry_run=dry_run,
                reserve=reserve,
                check_new_request=check_new_request,
            )
    return recovery
