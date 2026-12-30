"""Bind an administrator's open view-as access to their agency requests (TEN-15, issue #417).

A system administrator who has opened a view-as access sees the ordinary application, as the
target user sees it, on every page outside the system-administration console. There is nothing to
carry in a URL or cookie: the administrator's own signed session names them, and an
administrator has at most one view-as access open (TEN-15). For each request this middleware
checks that session as SystemAdministratorMiddleware does, checks the access with
troubleshoot.check_view_as (which ends an access whose administrator, target or agency no longer
qualifies), and sets request.cya_view_as_context for ViewAsMiddleware, which runs next.

Every request is bound while the access is open, system-administration pages included, so the
console cannot be used to act during the access. The only exceptions are ending an access and
signing out, which TEN-15 places outside view-as. An access that has just ended sends the administrator back to the troubleshooting page;
the request never falls through to an ordinary agency request.
"""

import time
import uuid

from django.conf import settings
from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseRedirect

TROUBLESHOOT_HOME = "/system-admin/troubleshoot/"
# TEN-15: "Ending the access and signing out are system-administration requests, outside the
# view-as context." Nothing else is.
OUTSIDE_VIEW_AS = frozenset({"system-admin-troubleshoot-end", "system-admin-sign-out"})


def _outside_view_as(request):
    from django.urls import Resolver404, resolve

    try:
        return resolve(request.path_info).url_name in OUTSIDE_VIEW_AS
    except Resolver404:
        return False


def _unavailable():
    return HttpResponse(
        "View-as access is unavailable.", status=503, content_type="text/plain; charset=utf-8"
    )


def session_administrator_id(session):
    """The administrator id a signed session names while its sign-in is fresh, else None.

    The same checks as SystemAdministratorMiddleware, without its side effects: this runs on
    agency paths, where an absent or stale administrator session simply means no view-as.
    """
    from cya.routing.admin_middleware import (
        SESSION_ADMIN_AUTH_TIME_KEY,
        SESSION_ADMIN_ID_KEY,
        _valid_uuid,
    )

    if session is None:
        return None
    admin_id = session.get(SESSION_ADMIN_ID_KEY)
    auth_time = session.get(SESSION_ADMIN_AUTH_TIME_KEY)
    if not _valid_uuid(admin_id) or type(auth_time) is not int:
        return None
    age = time.time() - auth_time
    if not -60 <= age <= settings.CYA_SESSION_MAX_AGE:
        return None
    return admin_id


def resolve(administrator_id):
    """(access, context) for the administrator's open, qualifying view-as access.

    Returns (None, None) when they have none, and ("ENDED", None) when one was open but has just
    ended or stopped qualifying. Raises troubleshoot_read.AgencyUnavailable while the agency is
    fenced or upgrading, and DatabaseError when routing cannot be read.
    """
    from cya.routing import troubleshoot
    from cya.routing.context import ROUTING_ALIAS
    from cya.routing.models import SystemAdministrator, TroubleshootAccess
    from cya.view_as.context import from_access

    if (
        not SystemAdministrator.objects.using(ROUTING_ALIAS)
        .filter(pk=administrator_id, active=True)
        .exists()
    ):
        return None, None
    candidate = (
        troubleshoot._accesses()
        .filter(
            administrator_id=administrator_id,
            scope_kind=TroubleshootAccess.VIEW_AS,
            end__isnull=True,
        )
        .order_by("-opened_at", "-id")
        .first()
    )
    if candidate is None:
        return None, None
    access = troubleshoot.check_view_as(str(candidate.pk), administrator_id)
    if access is None:
        if troubleshoot._accesses().filter(pk=candidate.pk, end__isnull=True).exists():
            # Still open but not the administrator's current access: nothing to bind.
            return None, None
        return "ENDED", None
    return access, from_access(access, administrator_id)


class ViewAsResolverMiddleware:
    sync_capable = True
    async_capable = False

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(request, "cya_view_as_context", None) or _outside_view_as(request):
            return self.get_response(request)
        administrator_id = session_administrator_id(getattr(request, "session", None))
        if administrator_id is None:
            return self.get_response(request)
        from cya.routing.troubleshoot_read import AgencyUnavailable

        try:
            access, context = resolve(administrator_id)
        except AgencyUnavailable:
            return _unavailable()
        except DatabaseError:
            return _unavailable()
        if access == "ENDED":
            return HttpResponseRedirect(TROUBLESHOOT_HOME)
        if context is not None:
            request.cya_view_as_context = context
            request.cya_view_as_access = access
        return self.get_response(request)


def _socket_groups(context, scope):
    """The groups the target's own socket on this route could join, plus the access's group."""
    import time as _time
    from urllib.parse import parse_qs

    from cya.live_updates.auth import _current_access, _session_participant
    from cya.live_updates.groups import asset_group, session_group, vehicle_group, view_as_group
    from cya.live_updates.routing import websocket_urlpatterns
    from cya.routing import troubleshoot_read as read

    groups = {view_as_group(context.access_id)}
    path = scope.get("path", "").lstrip("/")
    for pattern in websocket_urlpatterns:
        match = pattern.pattern.match(path)
        if match is None or pattern.name not in {"vehicle-live-updates", "asset-live-updates"}:
            continue
        is_asset = pattern.name == "asset-live-updates"
        subject_key = "asset_id" if is_asset else "vehicle_id"
        subject_id = str(match[2][subject_key])
        with read.agency_reader(context.agency_id):
            access = _current_access(
                context.target_user_id,
                subject_id,
                _time.time(),
                subject_kind="asset" if is_asset else "vehicle",
            )
            if access is None:
                break
            organization_id = access[1]
            group = (
                asset_group(context.agency_id, organization_id, subject_id)
                if is_asset
                else vehicle_group(context.agency_id, organization_id, subject_id)
            )
            groups.add(group)
            requested = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("session")
            if not is_asset and requested and len(requested) == 1:
                try:
                    session_id = str(uuid.UUID(requested[0]))
                except ValueError:
                    session_id = None
                if session_id == requested[0] and _session_participant(
                    context.target_user_id, organization_id, subject_id, session_id
                ):
                    groups.add(session_group(context.agency_id, organization_id, session_id))
        break
    return frozenset(groups)


def _resolve_socket(administrator_id, scope):
    access, context = resolve(administrator_id)
    if context is None:
        return access, None, frozenset()
    return access, context, _socket_groups(context, scope)


async def _refuse_socket(receive, send, code):
    message = await receive()
    if message.get("type") == "websocket.connect":
        await send({"type": "websocket.close", "code": code})


def _socket_route_name(scope):
    """The matched WebSocket route's view-as name, never its path or query string."""
    from cya.live_updates.routing import websocket_urlpatterns

    path = scope.get("path", "").lstrip("/")
    for pattern in websocket_urlpatterns:
        if pattern.pattern.match(path) is not None:
            name = getattr(pattern.callback, "cya_view_as_route_name", None) or pattern.name
            return str(name)[:200] if name else None
    return None


class ViewAsASGIResolver:
    """Bind a WebSocket to the administrator's open view-as access (TEN-15, #417).

    Runs inside SessionMiddlewareStack and outside ViewAsASGIMiddleware. The access comes only
    from the signed administrator session, as for HTTP; the scope then carries the context, the
    groups the target's own socket could join on this route (and the access's own group, which
    closes every connection when the access ends) and the access's end instant. A connection is
    never treated as the target's own: one whose access has just ended or cannot be checked is
    closed before it is accepted.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "websocket" or scope.get("cya_view_as_context") is not None:
            return await self.app(scope, receive, send)
        administrator_id = session_administrator_id(scope.get("session"))
        if administrator_id is None:
            return await self.app(scope, receive, send)
        from channels.db import database_sync_to_async

        try:
            access, context, groups = await database_sync_to_async(_resolve_socket)(
                administrator_id, scope
            )
        except Exception:
            return await _refuse_socket(receive, send, 1011)
        if access == "ENDED":
            return await _refuse_socket(receive, send, 4403)
        if context is None:
            return await self.app(scope, receive, send)
        bound = dict(scope)
        bound["cya_view_as_context"] = context
        bound["cya_view_as_groups"] = groups
        bound["cya_view_as_expires_at"] = access.expires_at
        # The audit frame is bound on this scope, before the router adds url_route (#417).
        route = _socket_route_name(scope)
        if route:
            bound["cya_view_as_route_name"] = route
        return await self.app(bound, receive, send)
