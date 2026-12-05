"""Scoped, read-only troubleshooting access for system administrators (SPEC TEN-8, TEN-9; #369).

A system administrator opens access to one active agency, for one scope (the agency's
configuration, up to TROUBLESHOOT_MAX_VEHICLES named vehicles, or one named user), with a reason,
for at most TROUBLESHOOT_MAX_HOURS. Opening and ending are recorded in the routing audit log with
the agency named, so the outbox copies each event into the agency's own audit_event (#368).

Rules kept here, under a row lock on the administrator's routing row:
- only an active administrator may open or end access;
- an administrator has at most one open access;
- only the administrator who opened an access may end it;
- an access past its expiry is ended as EXPIRED, never as ENDED_BY_ADMINISTRATOR.

Both tables are append-only. An access is open while it has no end row and now < expires_at.

View as a user (SPEC 12.0.0 TEN-15; issue #415) is the VIEW_AS form: its scope is one target user
of the agency, and the access records the roles that user held at opening. The email used to open
it is never stored. Besides the endings above, a view-as access ends when the administrator signs
out (end_at_sign_out) or is deactivated (admin_lifecycle), and at the next request after the
target user or the agency stops qualifying (check_view_as). Each request made during it is
recorded by record_request, and its end carries the number of requests.
"""

import json
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from cya.accounts.fields import new_ordered_id
from cya.routing.audit import OperationConflict, RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    TROUBLESHOOT_MAX_HOURS,
    TROUBLESHOOT_MAX_VEHICLES,
    TROUBLESHOOT_REASON_MAX,
    TROUBLESHOOT_REASON_MIN,
    Agency,
    SystemAdministrator,
    TroubleshootAccess,
    TroubleshootEnd,
    TroubleshootRequest,
)

OPENED = "TROUBLESHOOT_ACCESS_OPENED"
ENDED = "TROUBLESHOOT_ACCESS_ENDED"
TARGET_TYPE = "troubleshoot_access"
# The reason code of an open refused because a named vehicle or user did not match.
SCOPE_NOT_FOUND = "SCOPE_NOT_FOUND"
EXPIRY_ACTOR_LABEL = "troubleshooting-expiry"
# A refused attempt's operation id (attempt_operation_id).
ATTEMPT_NAMESPACE = uuid.UUID("9b1e6c2a-4f3d-4e7b-8c21-0369a77e5b1d")
ATTEMPT_SALT = "cya.routing.troubleshoot.attempt"
# The namespace for an end's operation id: one end per access, whichever path records it.
END_NAMESPACE = uuid.UUID("5f0c1a52-6b1e-4f0e-9a52-3690c0de0369")


# The role codes a view-as target may hold (current_role_codes canonicalises EMT to CREW).
VIEW_AS_ROLES = frozenset({"CREW", "SUPERVISOR", "SUPPLY_OFFICER", "ADMINISTRATOR"})
# What record_request accepts: shapes only, so no name, email or free text fits.
ROUTE_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,200}")
PATH_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
METHOD = re.compile(r"[A-Z]{1,10}")
# The outcome of one view-as request (agreed with #413): SHOWN for an allowed GET or HEAD answered
# with a page, REDIRECTED for a redirect, REFUSED for a refused method, route or effect, and ERROR
# for an internal or audit failure.
REQUEST_OUTCOMES = frozenset({"SHOWN", "REDIRECTED", "REFUSED", "ERROR"})
PATH_IDS_MAX = 10


class TroubleshootRefused(ValueError):
    """The requested troubleshooting access change is not permitted; args[0] is a code."""


@dataclass(frozen=True)
class Ended:
    access: TroubleshootAccess
    end: TroubleshootEnd
    recorded_now: bool


def end_operation_id(access_id):
    """The deterministic operation id of an access's end (a version 5 UUID)."""
    return str(uuid.uuid5(END_NAMESPACE, f"troubleshoot-end:{access_id}"))


def _canonical_uuid(value):
    if not isinstance(value, str):
        return None
    try:
        text = str(uuid.UUID(value))
    except ValueError:
        return None
    return text if text == value else None


def normalize_scope(scope_kind, scope_ids):
    """The scope as stored: (kind, sorted list of canonical UUIDs). Raises TroubleshootRefused."""
    if scope_kind not in {kind for kind, _label in TroubleshootAccess.SCOPES}:
        raise TroubleshootRefused("invalid_scope_kind")
    if not isinstance(scope_ids, (list, tuple)):
        raise TroubleshootRefused("invalid_scope_ids")
    ids = []
    for value in scope_ids:
        canonical = _canonical_uuid(value)
        if canonical is None:
            raise TroubleshootRefused("invalid_scope_ids")
        ids.append(canonical)
    ids = sorted(set(ids))
    if len(ids) != len(scope_ids):
        raise TroubleshootRefused("invalid_scope_ids")
    if scope_kind == TroubleshootAccess.CONFIGURATION and ids:
        raise TroubleshootRefused("invalid_scope_ids")
    if scope_kind in (TroubleshootAccess.USER, TroubleshootAccess.VIEW_AS) and len(ids) != 1:
        raise TroubleshootRefused("invalid_scope_ids")
    if scope_kind == TroubleshootAccess.VEHICLES and not 1 <= len(ids) <= TROUBLESHOOT_MAX_VEHICLES:
        raise TroubleshootRefused("invalid_scope_ids")
    return scope_kind, ids


def normalize_roles(scope_kind, target_roles):
    """The target's roles as stored: sorted role codes for VIEW_AS (at least one), else []."""
    roles = sorted(set(target_roles or ()))
    if scope_kind != TroubleshootAccess.VIEW_AS:
        if roles:
            raise TroubleshootRefused("invalid_target_roles")
        return []
    if not roles or not set(roles) <= VIEW_AS_ROLES:
        raise TroubleshootRefused("view_as_target_has_no_roles")
    return roles


def normalize_reason(reason):
    if not isinstance(reason, str):
        raise TroubleshootRefused("invalid_reason")
    value = " ".join(reason.split())
    if not TROUBLESHOOT_REASON_MIN <= len(value) <= TROUBLESHOOT_REASON_MAX:
        raise TroubleshootRefused("invalid_reason")
    return value


def _accesses():
    return TroubleshootAccess.objects.using(ROUTING_ALIAS)


def _lock_active_administrator(administrator_id):
    administrator = (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .select_for_update()
        .filter(pk=administrator_id, active=True)
        .first()
    )
    if administrator is None:
        raise TroubleshootRefused("system_admin_actor_inactive")
    return administrator


def _lock_administrator(administrator_id):
    # Expiry needs the lock even after the administrator was deactivated.
    return (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .select_for_update()
        .filter(pk=administrator_id)
        .first()
    )


def _administrator_email(administrator_id):
    return (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .filter(pk=administrator_id)
        .values_list("email", flat=True)
        .get()
    )


def _open_snapshot(access):
    # The email is shown to the agency's administrators, who cannot read the routing database.
    return {
        "administrator_id": str(access.administrator_id),
        "administrator_email": _administrator_email(access.administrator_id),
        "scope_kind": access.scope_kind,
        "scope_ids": list(access.scope_ids),
        **(
            {"target_roles": list(access.target_roles)}
            if access.scope_kind == TroubleshootAccess.VIEW_AS
            else {}
        ),
        "reason": access.reason,
        "opened_at": access.opened_at.isoformat(),
        "expires_at": access.expires_at.isoformat(),
    }


def open_access(
    *,
    administrator_id,
    agency_id,
    scope_kind,
    scope_ids,
    reason,
    operation_id,
    target_roles=(),
    now=None,
):
    """Open access and record TROUBLESHOOT_ACCESS_OPENED. Returns the access.

    An identical retry with the same operation id returns the access it opened; a different
    request with that operation id is refused as operation_id_conflict. target_roles is given for
    VIEW_AS only: the target's roles, as read at opening (the retry check ignores them, since a
    retry may read them again after they changed).
    """
    operation_id = _canonical_uuid(operation_id)
    administrator_id = _canonical_uuid(str(administrator_id))
    agency_id = _canonical_uuid(agency_id)
    if operation_id is None or administrator_id is None:
        raise TroubleshootRefused("invalid_operation")
    if agency_id is None:
        raise TroubleshootRefused("agency_not_found")
    scope_kind, scope_ids = normalize_scope(scope_kind, scope_ids)
    target_roles = normalize_roles(scope_kind, target_roles)
    reason = normalize_reason(reason)
    now = now or timezone.now()
    with transaction.atomic(using=ROUTING_ALIAS):
        _lock_active_administrator(administrator_id)
        earlier = _accesses().filter(operation_id=operation_id).first()
        if earlier is not None:
            same = (
                str(earlier.administrator_id) == administrator_id
                and str(earlier.agency_id) == agency_id
                and earlier.scope_kind == scope_kind
                and list(earlier.scope_ids) == scope_ids
                and earlier.reason == reason
            )
            if not same:
                raise TroubleshootRefused("operation_id_conflict")
            return earlier
        agency = (
            Agency.objects.using(ROUTING_ALIAS).filter(pk=agency_id).only("id", "state").first()
        )
        if agency is None:
            raise TroubleshootRefused("agency_not_found")
        if agency.state != Agency.ACTIVE:
            raise TroubleshootRefused("agency_not_active")
        # An access past its expiry is ended here first, so it never blocks a new one unrecorded.
        for access in _open_rows(administrator_id=administrator_id):
            if access.expires_at <= now:
                _record_end(access, how=TroubleshootEnd.EXPIRED, actor_id=None, now=now)
            else:
                raise TroubleshootRefused("troubleshoot_access_already_open")
        access = TroubleshootAccess(
            id=new_ordered_id(),
            administrator_id=administrator_id,
            agency_id=agency_id,
            scope_kind=scope_kind,
            scope_ids=scope_ids,
            target_roles=target_roles,
            reason=reason,
            opened_at=now,
            expires_at=now + timedelta(hours=TROUBLESHOOT_MAX_HOURS),
            operation_id=operation_id,
        )
        try:
            record_change(
                operation_id=operation_id,
                actor=RoutingActor.system_admin(administrator_id),
                action=OPENED,
                target=(TARGET_TYPE, access.id),
                prior=None,
                new=_open_snapshot(access),
                apply=lambda: access.save(force_insert=True, using=ROUTING_ALIAS),
                agency=agency_id,
            )
        except OperationConflict:
            raise TroubleshootRefused("operation_id_conflict") from None
        return access


def attempt_operation_id(
    operation_id, *, administrator_id, agency_id, scope_kind, reason, named, code
):
    """The operation id of one refused attempt: a version 5 UUID of a keyed digest of the request.

    The form's operation id alone cannot key a refusal, because the refusal does not record the
    names tried: a reused form id with different names would then look like an identical retry
    and hide the second probe (Codex, PR #410). The id is derived instead from the whole request,
    names included, through an HMAC under the deployment's secret key. An identical retry gets the
    same id and records nothing new; any other attempt gets a new id and a new event. Neither the
    names nor the digest are stored, and the id cannot be tested against guessed names without
    the key.
    """
    names = sorted({str(name).strip().casefold() for name in named})
    message = json.dumps(
        [operation_id, administrator_id, agency_id, scope_kind, reason, names, code],
        separators=(",", ":"),
    )
    digest = salted_hmac(ATTEMPT_SALT, message, algorithm="sha256").hexdigest()
    return str(uuid.uuid5(ATTEMPT_NAMESPACE, digest))


def refuse_open(
    *, administrator_id, agency_id, scope_kind, reason, operation_id, named, code=SCOPE_NOT_FOUND
):
    """Record an open refused after the agency was read (SPEC TEN-8, TEN-9).

    code is SCOPE_NOT_FOUND when a named vehicle or user did not match, or the upper-case form of
    the refusal open_access raised after the names were resolved. The attempt read the agency, so
    it is audited like an open, with the agency named (the outbox copies it into the agency's
    audit log) and the reason given. The snapshot holds the count named, never the vehicle names
    or the email tried. Its operation id comes from attempt_operation_id.
    """
    operation_id = _canonical_uuid(operation_id)
    administrator_id = _canonical_uuid(str(administrator_id))
    agency_id = _canonical_uuid(agency_id)
    if operation_id is None or administrator_id is None or agency_id is None:
        raise TroubleshootRefused("invalid_operation")
    if scope_kind not in (
        TroubleshootAccess.VEHICLES,
        TroubleshootAccess.USER,
        TroubleshootAccess.VIEW_AS,
    ):
        raise TroubleshootRefused("invalid_scope_kind")
    reason = normalize_reason(reason)
    attempt_id = attempt_operation_id(
        operation_id,
        administrator_id=administrator_id,
        agency_id=agency_id,
        scope_kind=scope_kind,
        reason=reason,
        named=named,
        code=code,
    )
    with transaction.atomic(using=ROUTING_ALIAS):
        # The attempt already read the agency, so it is recorded even if the administrator was
        # deactivated since: the actor is still the administrator who made it.
        if _lock_administrator(administrator_id) is None:
            raise TroubleshootRefused("system_admin_actor_inactive")
        try:
            record_change(
                operation_id=attempt_id,
                actor=RoutingActor.system_admin(administrator_id),
                action=OPENED,
                target=None,
                prior=None,
                new={
                    "administrator_id": administrator_id,
                    "administrator_email": _administrator_email(administrator_id),
                    "scope_kind": scope_kind,
                    "reason": reason,
                    "requested": len(named),
                },
                agency=agency_id,
                outcome="DENIED",
                reason_code=code,
            )
        except OperationConflict:
            raise TroubleshootRefused("operation_id_conflict") from None


def _open_rows(*, administrator_id=None, expired_by=None):
    rows = _accesses().filter(end__isnull=True)
    if administrator_id is not None:
        rows = rows.filter(administrator_id=administrator_id)
    if expired_by is not None:
        rows = rows.filter(expires_at__lte=expired_by)
    return list(rows.order_by("opened_at", "id"))


def _record_end(access, *, how, actor_id, now):
    """Record the end in the caller's transaction, which holds the administrator's row lock."""
    existing = TroubleshootEnd.objects.using(ROUTING_ALIAS).filter(access_id=access.pk).first()
    if existing is not None:
        return Ended(access, existing, recorded_now=False)
    if how == TroubleshootEnd.EXPIRED:
        # Deterministic: whichever path records an expiry records the same event.
        ended_at = access.expires_at
        actor = RoutingActor.operator(EXPIRY_ACTOR_LABEL)
    else:
        ended_at = now
        actor = RoutingActor.system_admin(actor_id)
    end = TroubleshootEnd(id=new_ordered_id(), access=access, ended_at=ended_at, how=how)
    prior = _open_snapshot(access)
    new = {**prior, "ended_at": ended_at.isoformat(), "how": how}
    if access.scope_kind == TroubleshootAccess.VIEW_AS:
        # record_request takes the same administrator lock, so the count is final.
        new["requests"] = (
            TroubleshootRequest.objects.using(ROUTING_ALIAS).filter(access_id=access.pk).count()
        )
    try:
        record_change(
            operation_id=end_operation_id(access.pk),
            actor=actor,
            action=ENDED,
            target=(TARGET_TYPE, str(access.pk)),
            prior=prior,
            new=new,
            apply=lambda: end.save(force_insert=True, using=ROUTING_ALIAS),
            agency=str(access.agency_id),
        )
    except OperationConflict:
        raise TroubleshootRefused("troubleshoot_access_end_inconsistent") from None
    return Ended(access, end, recorded_now=True)


def end_access(access_id, *, administrator_id, now=None):
    """End the administrator's own access. Past its expiry, the end is recorded as EXPIRED.

    Ending an access that already ended returns its end (idempotent).
    """
    access_id = _canonical_uuid(access_id)
    administrator_id = _canonical_uuid(str(administrator_id))
    if access_id is None or administrator_id is None:
        raise TroubleshootRefused("troubleshoot_access_not_found")
    now = now or timezone.now()
    with transaction.atomic(using=ROUTING_ALIAS):
        _lock_active_administrator(administrator_id)
        access = _accesses().filter(pk=access_id, administrator_id=administrator_id).first()
        if access is None:
            raise TroubleshootRefused("troubleshoot_access_not_found")
        how = (
            TroubleshootEnd.EXPIRED
            if access.expires_at <= now
            else TroubleshootEnd.ENDED_BY_ADMINISTRATOR
        )
        return _record_end(access, how=how, actor_id=administrator_id, now=now)


def current_access(administrator_id, *, now=None):
    """The administrator's open, unexpired access, or None. Records an expiry it finds."""
    now = now or timezone.now()
    open_rows = _open_rows(administrator_id=administrator_id)
    if not open_rows:
        return None
    if all(access.expires_at > now for access in open_rows):
        return open_rows[-1]
    with transaction.atomic(using=ROUTING_ALIAS):
        _lock_administrator(administrator_id)
        for access in _open_rows(administrator_id=administrator_id):
            if access.expires_at <= now:
                _record_end(access, how=TroubleshootEnd.EXPIRED, actor_id=None, now=now)
    remaining = [a for a in _open_rows(administrator_id=administrator_id) if a.expires_at > now]
    return remaining[-1] if remaining else None


def close_expired(*, now=None, dry_run=False):
    """Record EXPIRED for every open access past its expiry. Returns the accesses found.

    Idempotent: each end has a deterministic operation id and is recorded once; an access that
    another path ended meanwhile is skipped. With dry_run, nothing is written.
    """
    now = now or timezone.now()
    found = _open_rows(expired_by=now)
    if dry_run:
        return [(access, False) for access in found]
    results = []
    for candidate in found:
        with transaction.atomic(using=ROUTING_ALIAS):
            _lock_administrator(candidate.administrator_id)
            access = _accesses().get(pk=candidate.pk)
            ended = _record_end(access, how=TroubleshootEnd.EXPIRED, actor_id=None, now=now)
        results.append((access, ended.recorded_now))
    return results


def _end_open_view_as(administrator_id, *, how, actor_id, now):
    """End the administrator's open view-as access, as how; an expired one as EXPIRED.

    Runs in the caller's routing transaction, which holds the administrator's row lock.
    """
    ended = []
    for access in _open_rows(administrator_id=administrator_id):
        if access.scope_kind != TroubleshootAccess.VIEW_AS:
            continue
        if access.expires_at <= now:
            ended.append(_record_end(access, how=TroubleshootEnd.EXPIRED, actor_id=None, now=now))
        else:
            ended.append(_record_end(access, how=how, actor_id=actor_id, now=now))
    return ended


def end_at_sign_out(administrator_id, *, now=None):
    """End the administrator's open view-as access as SIGNED_OUT (TEN-15). Returns the ends."""
    administrator_id = _canonical_uuid(str(administrator_id))
    if administrator_id is None:
        return []
    now = now or timezone.now()
    with transaction.atomic(using=ROUTING_ALIAS):
        if _lock_administrator(administrator_id) is None:
            return []
        return _end_open_view_as(
            administrator_id, how=TroubleshootEnd.SIGNED_OUT, actor_id=administrator_id, now=now
        )


def end_at_deactivation(administrator_id, *, actor_id, now=None):
    """End a deactivated administrator's open view-as access as ADMIN_DEACTIVATED (TEN-15).

    Called by admin_lifecycle inside the deactivation's transaction, which holds every
    administrator's row lock; the actor is the administrator who deactivated them.
    """
    now = now or timezone.now()
    return _end_open_view_as(
        str(administrator_id),
        how=TroubleshootEnd.ADMIN_DEACTIVATED,
        actor_id=str(actor_id),
        now=now,
    )


def _end_ineligible(access, *, how, now):
    with transaction.atomic(using=ROUTING_ALIAS):
        _lock_administrator(access.administrator_id)
        access = _accesses().get(pk=access.pk)
        if access.expires_at <= now:
            how = TroubleshootEnd.EXPIRED
        actor_id = None if how == TroubleshootEnd.EXPIRED else str(access.administrator_id)
        return _record_end(access, how=how, actor_id=actor_id, now=now)


def check_view_as(access_id, administrator_id, *, now=None):
    """The administrator's open view-as access with this id while it qualifies, else None.

    For each view-as request (TEN-15, #417). It records an expiry it finds (current_access), and
    ends the access, recording how, when the administrator is no longer active, the agency is no
    longer active, or the target user is gone, inactive or holds no role. The target is read
    through the read-only agency connection (troubleshoot_read.agency_reader). An agency that is
    fenced, upgrading or behind on migrations raises troubleshoot_read.AgencyUnavailable and ends
    nothing: the request fails, but the agency has not stopped qualifying.
    """
    from cya.routing import troubleshoot_read as read

    access_id = _canonical_uuid(str(access_id))
    administrator_id = _canonical_uuid(str(administrator_id))
    if access_id is None or administrator_id is None:
        return None
    now = now or timezone.now()
    access = current_access(administrator_id, now=now)
    if (
        access is None
        or str(access.pk) != access_id
        or access.scope_kind != TroubleshootAccess.VIEW_AS
    ):
        return None
    how = None
    admins = SystemAdministrator.objects.using(ROUTING_ALIAS)
    if not admins.filter(pk=administrator_id, active=True).exists():
        how = TroubleshootEnd.ADMIN_DEACTIVATED
    elif (
        not Agency.objects.using(ROUTING_ALIAS)
        .filter(pk=access.agency_id, state=Agency.ACTIVE)
        .exists()
    ):
        how = TroubleshootEnd.AGENCY_INELIGIBLE
    else:
        try:
            with read.agency_reader(str(access.agency_id)):
                if not read.view_as_target_qualifies(str(access.agency_id), access.scope_ids[0]):
                    how = TroubleshootEnd.TARGET_INELIGIBLE
        except read.AgencyUnavailable as exc:
            if exc.args[0] != "agency_not_active":
                raise
            how = TroubleshootEnd.AGENCY_INELIGIBLE
    if how is None:
        return access
    _end_ineligible(access, how=how, now=now)
    return None


def record_request(access_id, *, administrator_id, route_name, path_ids, method, outcome, now=None):
    """Record one request made during the administrator's open view-as access (TEN-15).

    route_name is the resolved URL route's name (a caller with no named route passes a fixed
    word such as "unresolved"); path_ids are the record ids captured from the path, never a query
    string, form value or content; outcome is one of REQUEST_OUTCOMES. Only these shapes are accepted
    (ROUTE_NAME, PATH_ID, METHOD, REQUEST_OUTCOMES), so nothing else can be written. Refused with
    TroubleshootRefused for an access that is not this administrator's open view-as access.
    """
    access_id = _canonical_uuid(str(access_id))
    administrator_id = _canonical_uuid(str(administrator_id))
    path_ids = [str(value) for value in path_ids]
    if (
        access_id is None
        or administrator_id is None
        or not isinstance(route_name, str)
        or not ROUTE_NAME.fullmatch(route_name)
        or not isinstance(method, str)
        or not METHOD.fullmatch(method)
        or not isinstance(outcome, str)
        or outcome not in REQUEST_OUTCOMES
        or len(path_ids) > PATH_IDS_MAX
        or not all(PATH_ID.fullmatch(value) for value in path_ids)
    ):
        raise TroubleshootRefused("invalid_request_record")
    now = now or timezone.now()
    with transaction.atomic(using=ROUTING_ALIAS):
        _lock_administrator(administrator_id)
        access = (
            _accesses()
            .filter(
                pk=access_id,
                administrator_id=administrator_id,
                scope_kind=TroubleshootAccess.VIEW_AS,
            )
            .first()
        )
        if access is None:
            raise TroubleshootRefused("troubleshoot_access_not_found")
        ended = TroubleshootEnd.objects.using(ROUTING_ALIAS).filter(access_id=access.pk).exists()
        if ended or access.expires_at <= now:
            raise TroubleshootRefused("troubleshoot_access_ended")
        row = TroubleshootRequest(
            id=new_ordered_id(),
            access=access,
            route_name=route_name,
            path_ids=path_ids,
            method=method,
            outcome=outcome,
            requested_at=now,
        )
        row.save(using=ROUTING_ALIAS)
    return row
