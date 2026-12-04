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
agency is also delivered to that agency's own audit log; that delivery (the outbox) is #368's
second part, and until it exists record_change refuses an agency.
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
from cya.routing.models import RoutingAuditEvent

CODE = re.compile(r"[A-Z][A-Z0-9_]{0,99}")
TARGET_TYPE = re.compile(r"[a-z][a-z0-9_]{0,99}")


class OperationConflict(ValueError):
    """The operation id was already used for a different request."""


@dataclass(frozen=True)
class RoutingActor:
    """Who made the change: a system administrator (by id), an operator command or anonymous."""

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

    def __post_init__(self):
        if self.kind not in {k for k, _ in RoutingAuditEvent.ACTOR_KINDS}:
            raise ValueError("unknown actor kind")
        if (self.kind == RoutingAuditEvent.SYSTEM_ADMIN) != (self.id is not None):
            raise ValueError("only a system administrator is named by id")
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
):
    """Record the event, then apply the change, in the caller's routing transaction.

    target is (type, id) or None; prior and new are JSON snapshots (no secrets). apply makes the
    change and is called only when the event is new; it is None for a refused attempt. Returns
    Recorded. An identical retry (same operation id and digest) returns the first event without
    calling apply; a different request with the same operation id raises OperationConflict.
    """
    if not connections[ROUTING_ALIAS].in_atomic_block:
        raise RuntimeError("record_change runs inside the caller's routing transaction")
    if agency is not None:
        raise ValueError("agency events need the routing audit outbox (issue #368, part B)")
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
        recorded_at=timezone.now(),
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
    if apply is not None:
        apply()
    return Recorded(event, replayed=False)
