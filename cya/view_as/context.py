"""Request-scoped read-only frames (TEN-15 view as a user; TEN-14 offboarding access).

A frame binds one of two contexts. ViewAsContext: a system administrator viewing as an agency
user. OffboardingContext: an offboarding agency's own Administrator, whose requests are read-only
under the same layers (issue #335 part B). current() returns only a ViewAsContext; current_frame()
returns either, and every effect guard (guard_effect, refuse) applies to both.
"""

import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import uuid4

VIEW_AS_SCOPE_KIND = "VIEW_AS"


@dataclass(frozen=True)
class ViewAsContext:
    """The administrator remains the actor; the target is context only."""

    access_id: str
    administrator_id: str
    target_user_id: str
    agency_id: str

    def __post_init__(self):
        for field_name in ("access_id", "administrator_id", "target_user_id", "agency_id"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or str(uuid.UUID(value)) != value:
                raise ValueError(f"{field_name} must be a canonical UUID")


@dataclass(frozen=True)
class OffboardingContext:
    """An offboarding agency's Administrator, acting read-only as themselves (TEN-14)."""

    user_id: str
    agency_id: str
    offboarding_id: str

    def __post_init__(self):
        for field_name in ("user_id", "agency_id", "offboarding_id"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or str(uuid.UUID(value)) != value:
                raise ValueError(f"{field_name} must be a canonical UUID")


def from_access(access, administrator_id):
    """Build the identity frame from an access already checked open for this administrator.

    Callers must first use ``troubleshoot.check_view_as``; this helper validates the identity
    shape but does not re-query or extend the access.
    """
    if access is None or access.scope_kind != VIEW_AS_SCOPE_KIND:
        raise ValueError("an open view-as access is required")
    if str(access.administrator_id) != str(administrator_id):
        raise ValueError("the access belongs to a different administrator")
    targets = access.scope_ids
    if not isinstance(targets, list) or len(targets) != 1:
        raise ValueError("a view-as access must name one target")
    return ViewAsContext(
        str(access.pk),
        str(administrator_id),
        str(targets[0]),
        str(access.agency_id),
    )


@dataclass
class _Frame:
    context: ViewAsContext | OffboardingContext
    request: object = None
    scope: object = None
    denied: bool = False
    audit_failed: bool = False
    allowed_networks: set = field(default_factory=set)
    pending_refusals: list = field(default_factory=list)
    audit_event: object = None
    loop: object = None


_FRAME = ContextVar("cya_view_as_frame", default=None)


class ViewAsRefused(Exception):
    """An application action is not permitted while viewing as another user."""

    def __init__(self, reason_code):
        super().__init__(reason_code)
        self.reason_code = reason_code


class ViewAsAuditUnavailable(Exception):
    """The refusal could not be durably audited, so the request must fail closed."""


def current_frame():
    """The current request/connection frame, or None outside view-as."""
    return _FRAME.get()


def current():
    """The current immutable view-as identity context, or None (also None while offboarding)."""
    frame = current_frame()
    if frame is None or not isinstance(frame.context, ViewAsContext):
        return None
    return frame.context


def current_offboarding():
    """The current offboarding Administrator's context, or None."""
    frame = current_frame()
    if frame is None or not isinstance(frame.context, OffboardingContext):
        return None
    return frame.context


@contextmanager
def bind(context, *, request=None, scope=None):
    """Bind one context for exactly this request or WebSocket task and always restore it."""
    if not isinstance(context, (ViewAsContext, OffboardingContext)):
        raise TypeError("a ViewAsContext or OffboardingContext is required")
    token = _FRAME.set(
        _Frame(context=context, request=request, scope=scope, allowed_networks=set())
    )
    try:
        yield _FRAME.get()
    finally:
        _FRAME.reset(token)


def route_name(frame=None):
    """Return the resolved route name, never a path or query string."""
    frame = frame or current_frame()
    if frame is None:
        return "unknown"
    request = frame.request
    match = getattr(request, "resolver_match", None)
    if match is not None:
        name = getattr(match, "view_name", None)
        if name:
            return str(name)[:200]
    elif request is not None:
        try:
            from django.urls import Resolver404, resolve

            match = resolve(request.path_info)
        except Resolver404:
            match = None
        if match is not None and getattr(match, "view_name", None):
            return str(match.view_name)[:200]
    scope = frame.scope
    if scope is not None:
        name = scope.get("cya_view_as_route_name") or scope.get("cya_route_name")
        if name:
            return str(name)[:200]
        route = scope.get("url_route", {})
        name = route.get("url_name") or route.get("view_name")
        if name:
            return str(name)[:200]
        if scope.get("type") == "websocket":
            return "websocket"
    return "unknown"


def refuse(reason_code):
    """Queue an HTTP/WebSocket audit or immediately audit an isolated sync refusal, then raise."""
    frame = current_frame()
    if frame is None:
        return
    frame.denied = True
    # HTTP requests audit after the view stack unwinds, outside AgencyMiddleware's routing
    # lease transaction. WebSocket tasks likewise defer sync ORM work until their event loop
    # yields back to the ASGI boundary.
    if frame.request is not None:
        frame.pending_refusals.append(reason_code)
        raise ViewAsRefused(reason_code)
    if frame.scope is not None:
        frame.pending_refusals.append(reason_code)
        if frame.loop is None or frame.audit_event is None:
            frame.audit_failed = True
            raise ViewAsAuditUnavailable("WebSocket refusal audit watcher is unavailable")
        frame.loop.call_soon_threadsafe(frame.audit_event.set)
        raise ViewAsRefused(reason_code)
    try:
        import asyncio

        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        frame.pending_refusals.append(reason_code)
        if frame.audit_event is not None:
            frame.audit_event.set()
        raise ViewAsRefused(reason_code)
    _audit_refusal(frame, reason_code)
    raise ViewAsRefused(reason_code)


def _method(frame):
    request = frame.request
    if request is not None:
        return str(getattr(request, "method", "") or "")[:10]
    return "WEBSOCKET" if frame.scope is not None else ""


def _refusal_record(frame, reason_code):
    """(actor, action, target, new) of the routing audit event for one refusal."""
    from cya.routing.audit import RoutingActor

    context = frame.context
    if isinstance(context, OffboardingContext):
        return (
            RoutingActor.agency_user(context.user_id),
            "OFFBOARDING_DENIED",
            ("agency_offboarding", context.offboarding_id),
            {
                "offboarding_id": context.offboarding_id,
                "user_id": context.user_id,
                "route_name": route_name(frame),
                "method": _method(frame),
                "refusal_code": reason_code,
            },
        )
    return (
        RoutingActor.system_admin(context.administrator_id),
        "VIEW_AS_DENIED",
        ("troubleshoot_access", context.access_id),
        {
            "access_id": context.access_id,
            "target_user_id": context.target_user_id,
            "route_name": route_name(frame),
            "method": _method(frame),
            "refusal_code": reason_code,
        },
    )


def _refusal_agency(context):
    """The agency whose audit log gets the refusal's copy, or None once its drop is done.

    A refusal is written after the request lease has unwound, so an offboarding Administrator's
    refusal can meet the agency's drop. The share lock on the routing row serializes it with
    finish_drop, which locks the row FOR UPDATE before it records the agency's undelivered copies
    undeliverable: a refusal written first leaves a copy the drop then records undeliverable; one
    written after the drop is done (the agency CLOSED, its audit log gone) stays in the routing
    audit log, with no copy left pending for a database that no longer exists. Runs in the
    caller's routing transaction.

    View as a user (TEN-15) needs no lock: it opens only for an active agency and ends at the
    next request once the agency is not, and an agency is dropped only after 90 days offboarding.
    """
    agency_id = context.agency_id
    if not isinstance(context, OffboardingContext):
        return agency_id
    from django.db import connections

    from cya.routing.context import ROUTING_ALIAS
    from cya.routing.models import Agency

    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute(
            "SELECT state FROM routing_agency WHERE id = %s LOCK IN SHARE MODE", [agency_id]
        )
        row = cursor.fetchone()
    if row is None or row[0] == Agency.CLOSED:
        return None
    return agency_id


def _audit_refusal(frame, reason_code):
    """Write one refusal to routing audit and its TEN-9 agency outbox."""
    context = frame.context
    try:
        from django.db import transaction

        from cya.routing.audit import record_change
        from cya.routing.context import ROUTING_ALIAS

        actor, action, target, new = _refusal_record(frame, reason_code)
        with transaction.atomic(using=ROUTING_ALIAS):
            record_change(
                operation_id=str(uuid4()),
                actor=actor,
                action=action,
                target=target,
                prior=None,
                new=new,
                agency=_refusal_agency(context),
                outcome="DENIED",
                reason_code=reason_code,
            )
    except Exception as error:
        frame.audit_failed = True
        raise ViewAsAuditUnavailable("read-only refusal audit failed") from error


def audit_pending_refusals(frame):
    """Persist queued refusals after the request/connection stack has unwound."""
    pending, frame.pending_refusals = frame.pending_refusals, []
    for reason_code in pending:
        try:
            _audit_refusal(frame, reason_code)
        except ViewAsAuditUnavailable:
            break


def guard_effect(reason_code):
    """Refuse and audit an effect only while a view-as request/connection is active."""
    if current_frame() is not None:
        refuse(reason_code)
