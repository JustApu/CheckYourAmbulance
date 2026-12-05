"""Per-request view-as policy boundary (TEN-15)."""

from collections.abc import Mapping
from copy import deepcopy

from django.http import HttpResponse

from cya.view_as.context import (
    ViewAsAuditUnavailable,
    ViewAsRefused,
    bind,
    refuse,
)


class ReadOnlySession(Mapping):
    """Expose session reads while refusing every SessionBase mutation method."""

    _MUTATORS = frozenset(
        {
            "__delitem__",
            "__setitem__",
            "clear",
            "cycle_key",
            "delete",
            "flush",
            "pop",
            "popitem",
            "save",
            "set_expiry",
            "setdefault",
            "update",
        }
    )

    def __init__(self, session):
        object.__setattr__(self, "_session", session)

    def __getitem__(self, key):
        return deepcopy(self._session[key])

    def __iter__(self):
        return iter(self._session)

    def __len__(self):
        return len(self._session)

    def get(self, key, default=None):
        return deepcopy(self._session.get(key, default))

    def __getattr__(self, name):
        if name in self._MUTATORS:
            return lambda *args, **kwargs: refuse("SESSION_WRITE")
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._session, name)

    def __setattr__(self, name, _value):
        if name.startswith("_"):
            raise AttributeError(name)
        refuse("SESSION_WRITE")


class ViewAsMiddleware:
    """Bind a trusted access context and reject methods/effects before returning a page."""

    sync_capable = True
    async_capable = False

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        context = getattr(request, "cya_view_as_context", None)
        if context is None:
            return self.get_response(request)

        session = getattr(request, "session", None)
        saved_session = deepcopy(dict(session)) if session is not None else None
        session_modified = getattr(session, "modified", False) if session is not None else False
        if session is not None:
            request.session = ReadOnlySession(session)
        with bind(context, request=request) as frame:
            try:
                if request.method not in {"GET", "HEAD"}:
                    refuse("METHOD_NOT_READ_ONLY")
                response = self.get_response(request)
                if session is not None and (
                    dict(session) != saved_session or session.modified != session_modified
                ):
                    refuse("SESSION_WRITE")
            except ViewAsRefused:
                response = HttpResponse("Action is unavailable while viewing as a user.", status=403)
            except ViewAsAuditUnavailable:
                response = HttpResponse("View-as access is unavailable.", status=503)
            finally:
                if session is not None:
                    request.session = session
                    session.clear()
                    session.update(saved_session)
                    session.modified = session_modified

            # A lower layer may catch an exception. A recorded denial still invalidates the page.
            if frame.audit_failed:
                return HttpResponse("View-as access is unavailable.", status=503)
            if frame.denied:
                return HttpResponse("Action is unavailable while viewing as a user.", status=403)
            return response


class ViewAsASGIMiddleware:
    """Fail closed on a view-as socket because every current consumer writes channel state."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        context = scope.get("cya_view_as_context")
        if context is None or scope.get("type") != "websocket":
            return await self.app(scope, receive, send)
        # Each connection task gets an isolated ContextVar token. WebSocket access resolution
        # supplies the context in a later view-as integration issue.
        from asgiref.sync import sync_to_async

        from cya.view_as.context import _audit_refusal

        with bind(context, scope=scope) as frame:
            try:
                # The live-update consumer joins channel groups, which writes shared channel
                # state. Do not enter any consumer until a read-only subscription exists.
                refuse("WEBSOCKET_CHANNEL_WRITE")
            except ViewAsRefused:
                pass

            for reason_code in frame.pending_refusals:
                try:
                    await sync_to_async(_audit_refusal, thread_sensitive=True)(frame, reason_code)
                except ViewAsAuditUnavailable:
                    break
            frame.pending_refusals.clear()

            if frame.denied:
                code = 1011 if frame.audit_failed else 4403
                await send({"type": "websocket.close", "code": code})
