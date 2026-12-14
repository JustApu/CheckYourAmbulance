"""The routing audit log (SPEC 9.0.0 TEN-9; issue #368).

Every change to routing data, and every refused attempt that TEN-8 says to record, goes through
record_change, inside the caller's own routing transaction. The event is the reservation: it is
inserted before the change, keyed by the operation id, so an identical retry finds the first
event and is not applied again (§17.7 item 2: attempt the insert, catch the duplicate key, read
the original; never INSERT IGNORE). A different request reusing the operation id is refused.

    with transaction.atomic(using=ROUTING_ALIAS):
        row = <read the current state under SELECT ... FOR UPDATE>
        record_change(
            operation_id=..., actor=RoutingActor.system_admin(admin_id), action="...",
            target=("system_admin", target_id), prior=<snapshot of row>, new=<requested state>,
            apply=lambda: <make the change>,
        )

An exception anywhere rolls back the event and the change together. An event that affects an
agency (agency=<id>) also gets an outbox row in the same transaction, after the change. The
delivery job (cya.routing.audit_delivery) later copies it into that agency's own audit log as the
row agency_audit_row builds; record_change refuses an agency event that the agency's audit_event
guards would reject, so every queued row can be delivered.
"""

import hashlib
import json
import re
import uuid
from dataclasses import dataclass

from django.db import IntegrityError, connections, transaction
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import RoutingAuditEvent, RoutingAuditOutbox

CODE = re.compile(r"[A-Z][A-Z0-9_]{0,99}")
TARGET_TYPE = re.compile(r"[a-z][a-z0-9_]{0,99}")

# What an agency's audit_event accepts (cya_core 0004): its outcomes, its UUIDs (a version and an
# RFC variant), and its snapshot size. An agency event outside these is refused when recorded.
AGENCY_OUTCOMES = frozenset({"SUCCEEDED", "DENIED", "FAILED", "OUTCOME_UNKNOWN"})
AGENCY_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
AGENCY_SNAPSHOT_BYTES = 262144
# How the agency's audit log names the routing audit delivery (its service_identity and job_key).
SERVICE_IDENTITY = "routing-audit"


class NotDeliverable(ValueError):
    """The agency's audit log would refuse this event's copy, so it is not recorded."""


class OperationConflict(ValueError):
    """The operation id was already used for a different request."""


@dataclass(frozen=True)
class RoutingActor:
    """Who acted: a system administrator or agency user (by id), an operator command or anonymous."""

    kind: str
    id: str | None = None
    label: str = ""

    @classmethod
    def system_admin(cls, admin_id, label=""):
        return cls(RoutingAuditEvent.SYSTEM_ADMIN, _uuid(admin_id), label)

    @classmethod
    def operator(cls, label):
        """An operator command; label says who ran it and why (never a secret)."""
        return cls(RoutingAuditEvent.OPERATOR, None, label)

    @classmethod
    def anonymous(cls, label=""):
        return cls(RoutingAuditEvent.ANONYMOUS, None, label)

    @classmethod
    def agency_user(cls, user_id, label=""):
        """An agency user, by their id in the agency's database (TEN-14 offboarding access)."""
        return cls(RoutingAuditEvent.AGENCY_USER, _uuid(user_id), label)

    def __post_init__(self):
        if self.kind not in {k for k, _ in RoutingAuditEvent.ACTOR_KINDS}:
            raise ValueError("unknown actor kind")
        if (self.kind in RoutingAuditEvent.NAMED_ACTOR_KINDS) != (self.id is not None):
            raise ValueError("only a system administrator or an agency user is named by id")
        if not isinstance(self.label, str) or len(self.label) > 200:
            raise ValueError("the actor label is a string of at most 200 characters")


@dataclass(frozen=True)
class Recorded:
    """The event of the operation, and whether it was recorded earlier (an identical retry)."""

    event: RoutingAuditEvent
    replayed: bool


def _uuid(value):
    text = str(value)
    if str(uuid.UUID(text)) != text:
        raise ValueError("a canonical lowercase UUID is required")
    return text


def _canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def request_digest(*, actor, action, target, agency, new, outcome, reason_code):
    """SHA-256 of the request: who, what, on what, for which agency, to which state, with what
    outcome. prior is left out, because a retry reads the state its first attempt changed."""
    payload = {
        "actor": [actor.kind, actor.id, actor.label],
        "action": action,
        "target": list(target) if target is not None else None,
        "agency": agency,
        "new": new,
        "outcome": outcome,
        "reason_code": reason_code,
    }
    return hashlib.sha256(_canonical(payload).encode()).hexdigest()


def agency_audit_row(event):
    """The agency audit_event row that copies this routing event, as column values.

    Deterministic, so a retry or a reconciliation rebuilds the same row and compares it with any
    row already there (issue #368, plan revision 4). The row's id is the event's id; it is
    attributed to the delivery (service_identity, job_key), not to an agency user, and its target is
    the agency's organization, the one target the agency can name for a routing change. Who acted
    and on which routing target are kept in new_snapshot, with the requested state.
    """
    target = (
        {"type": event.target_type, "id": event.target_id}
        if event.target_type is not None
        else None
    )
    new_values = {
        "actor": {"kind": event.actor_kind, "id": event.actor_id, "label": event.actor_label},
        "target": target,
        "state": event.new_snapshot,
    }
    prior = event.prior_snapshot
    return {
        "id": event.id,
        "organization_id": event.agency_id,
        "command_id": None,
        "request_attempt_id": event.operation_id,
        "actor_user_id": None,
        "service_identity": SERVICE_IDENTITY,
        "job_key": f"{SERVICE_IDENTITY}:{event.operation_id}",
        "roles_at_time": [],
        "action": event.action,
        "target_type": "ORGANIZATION",
        "target_id": event.agency_id,
        "recorded_at": event.recorded_at,
        "correlation_id": event.correlation_id,
        "outcome": event.outcome,
        "reason_code": event.reason_code,
        "prior_snapshot": None
        if prior is None
        else {"schema_version": 1, "values": {"state": prior}},
        "new_snapshot": {"schema_version": 1, "values": new_values},
    }


def _require_deliverable(event):
    """Raise NotDeliverable unless the agency's audit_event guards accept the event's copy."""
    if event.outcome not in AGENCY_OUTCOMES:
        raise NotDeliverable("an agency event's outcome is SUCCEEDED, DENIED, FAILED or UNKNOWN")
    if event.outcome != "SUCCEEDED" and event.reason_code is None:
        raise NotDeliverable("an agency event that did not succeed needs a reason code")
    for value in (event.operation_id, event.correlation_id, event.agency_id):
        if not AGENCY_UUID.fullmatch(value):
            raise NotDeliverable("an agency event's ids are versioned RFC 4122 UUIDs")
    row = agency_audit_row(event)
    for column in ("prior_snapshot", "new_snapshot"):
        # As the JSON field stores it (json.dumps with its default separators).
        if row[column] is not None and len(json.dumps(row[column]).encode()) > (
            AGENCY_SNAPSHOT_BYTES
        ):
            raise NotDeliverable("an agency event's snapshot is too large for its audit log")


def _duplicate_operation(error):
    # Only the operation key arbitrates a retry; any other duplicate is an ordinary failure.
    return (
        isinstance(error, IntegrityError)
        and len(error.args) > 1
        and error.args[0] == 1062
        and re.search(
            r"for key ['`](?:[A-Za-z0-9_]+\.)?routing_audit_operation['`]", str(error.args[1])
        )
        is not None
    )


def record_change(
    *,
    operation_id,
    actor,
    action,
    target,
    prior,
    new,
    apply=None,
    agency=None,
    outcome="SUCCEEDED",
    reason_code=None,
    correlation_id=None,
    recorded_at=None,
    apply_event=False,
):
    """Record the event, then apply the change, in the caller's routing transaction.

    target is (type, id) or None; prior and new are JSON snapshots (no secrets). apply makes the
    change and is called only when the event is new; it is None for a refused attempt. Returns
    Recorded. An identical retry (same operation id and digest) returns the first event without
    calling apply; a different request with the same operation id raises OperationConflict.
    """
    if not connections[ROUTING_ALIAS].in_atomic_block:
        raise RuntimeError("record_change runs inside the caller's routing transaction")
    if recorded_at is not None and timezone.is_naive(recorded_at):
        raise ValueError("recorded_at must be timezone-aware")
    if agency is not None:
        agency = _uuid(agency)
    operation_id = _uuid(operation_id)
    correlation_id = _uuid(correlation_id) if correlation_id is not None else new_id()
    if not isinstance(actor, RoutingActor):
        raise TypeError("actor must be a RoutingActor")
    for code in (action, outcome) + ((reason_code,) if reason_code is not None else ()):
        if not isinstance(code, str) or not CODE.fullmatch(code):
            raise ValueError("action, outcome and reason codes are upper-case identifiers")
    if target is not None:
        target_type, target_id = target
        if not isinstance(target_type, str) or not TARGET_TYPE.fullmatch(target_type):
            raise ValueError("the target type is a lower-case identifier")
        target = (target_type, _uuid(target_id))
    if apply is not None and not callable(apply):
        raise TypeError("apply must be callable")
    _canonical([prior, new])  # JSON only; refuses NaN and non-JSON values before any write
    digest = request_digest(
        actor=actor,
        action=action,
        target=target,
        agency=agency,
        new=new,
        outcome=outcome,
        reason_code=reason_code,
    )
    event = RoutingAuditEvent(
        operation_id=operation_id,
        request_digest=digest,
        recorded_at=recorded_at or timezone.now(),
        correlation_id=correlation_id,
        actor_kind=actor.kind,
        actor_id=actor.id,
        actor_label=actor.label,
        action=action,
        target_type=target[0] if target is not None else None,
        target_id=target[1] if target is not None else None,
        agency_id=agency,
        outcome=outcome,
        reason_code=reason_code,
        prior_snapshot=prior,
        new_snapshot=new,
    )
    if agency is not None:
        _require_deliverable(event)
    try:
        # A savepoint, so that a duplicate key leaves the caller's transaction usable. A
        # concurrent identical request waits here on the unique key until the first commits.
        with transaction.atomic(using=ROUTING_ALIAS):
            event.save(using=ROUTING_ALIAS)
    except IntegrityError as error:
        if not _duplicate_operation(error):
            raise
        original = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(operation_id=operation_id)
        if original.request_digest != digest:
            raise OperationConflict("OPERATION_CONFLICT") from None
        return Recorded(original, replayed=True)
    if agency is not None:
        # In the same transaction as the event and the change: all three commit, or none. Before
        # the change, so that a database trigger can require the event and its outbox copy
        # (offboarding records, migration cya_routing 0015).
        RoutingAuditOutbox(event=event, agency_id=agency, created_at=event.recorded_at).save(
            using=ROUTING_ALIAS
        )
    if apply is not None:
        apply(event) if apply_event else apply()
    return Recorded(event, replayed=False)
