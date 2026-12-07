"""Per-request view-as policy boundary (TEN-15)."""

from collections.abc import Mapping
from copy import deepcopy

from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseRedirect

from cya.view_as.context import (
    ViewAsAuditUnavailable,
    ViewAsRefused,
    audit_pending_refusals,
    bind,
    refuse,
    route_name,
)
from cya.view_as.routes import route_is_readable


class ReadOnlySession(Mapping):
    """Expose session reads; refuse everything else, the backing session included (TEN-15).

    Only the reads in _READS reach the backing session. Every other attribute, private names
    included, is refused as SESSION_WRITE, so a view cannot reach the real session object and
    save it before the middleware restores it (#433 Codex finding on _session). Mapping reads
    (get, keys, values, items, membership) go through __getitem__, which returns copies.

    Dunder names are allowlisted too: __getstate__, __reduce_ex__ and the like would hand out the
    slot's value (Codex finding on 83daed3). Implicit protocol use (len(), iteration, ==, in)
    goes through the type's slots, not through this lookup. The guard stops ordinary code from
    reaching the session; deliberate introspection of the class is not a supported code path.
    """

    __slots__ = ("_ReadOnlySession__backing",)

    _READS = frozenset(
        {
            "accessed",
            "modified",
            "session_key",
            "is_empty",
            "get_expiry_age",
            "get_expiry_date",
            "get_expire_at_browser_close",
            "test_cookie_worked",
            "aget_expiry_age",
            "aget_expiry_date",
            "aget_expire_at_browser_close",
            "atest_cookie_worked",
        }
    )
    _MAPPING = frozenset({"get", "keys", "values", "items", "aget", "akeys", "avalues", "aitems"})
    _DUNDERS = frozenset(
        {
            "__class__",
            "__contains__",
            "__doc__",
            "__eq__",
            "__format__",
            "__getitem__",
            "__hash__",
            "__iter__",
            "__len__",
            "__ne__",
            "__repr__",
            "__str__",
        }
    )

    def __init__(self, session):
        object.__setattr__(self, "_ReadOnlySession__backing", session)

    def __getattribute__(self, name):
        if name in ReadOnlySession._DUNDERS or name in ReadOnlySession._MAPPING:
            return object.__getattribute__(self, name)
        if name in ReadOnlySession._READS:
            return getattr(_backing(self), name)
        refuse("SESSION_WRITE")
        raise AttributeError(name)  # outside a view-as frame refuse() does not raise

    def __setattr__(self, _name, _value):
        refuse("SESSION_WRITE")
        raise AttributeError(_name)

    def __delattr__(self, _name):
        refuse("SESSION_WRITE")
        raise AttributeError(_name)

    def __getitem__(self, key):
        return deepcopy(_backing(self)[key])

    def __setitem__(self, _key, _value):
        refuse("SESSION_WRITE")

    def __delitem__(self, _key):
        refuse("SESSION_WRITE")

    def __iter__(self):
        return iter(list(_backing(self)))

    def __len__(self):
        return len(_backing(self))

    def get(self, key, default=None):
        return deepcopy(_backing(self).get(key, default))

    async def aget(self, key, default=None):
        return self.get(key, default)

    async def akeys(self):
        return list(self.keys())

    async def avalues(self):
        return list(self.values())

    async def aitems(self):
        return list(self.items())


def _backing(wrapper):
    return object.__getattribute__(wrapper, "_ReadOnlySession__backing")


def _outcome(status, denied):
    """REFUSED for a view-as refusal or a 403; REDIRECTED for 3xx; ERROR only for a server-side
    failure (5xx). Any other answer, including an ordinary 400 or 404 page, was shown to the
    administrator as the target would see it (Codex suggestion on #433)."""
    if denied or status == 403:
        return "REFUSED"
    if 300 <= status < 400:
        return "REDIRECTED"
    if status >= 500:
        return "ERROR"
    return "SHOWN"


def _path_ids(request):
    """The record ids captured from the resolved path: never a query string or form value."""
    from cya.routing.troubleshoot import PATH_ID, PATH_IDS_MAX

    match = getattr(request, "resolver_match", None)
    kwargs = getattr(match, "kwargs", None) or {}
    values = [str(value) for value in kwargs.values()]
    return [value for value in values if PATH_ID.fullmatch(value)][:PATH_IDS_MAX]


def _record(request, context, frame, status):
    """Log this request on the access (TEN-15). A request that cannot be logged is not shown."""
    from cya.routing import troubleshoot
    from cya.view_as.resolver import TROUBLESHOOT_HOME

    name = route_name(frame)
    if not troubleshoot.ROUTE_NAME.fullmatch(name):
        name = "unresolved"
    method = request.method if troubleshoot.METHOD.fullmatch(request.method or "") else "OTHER"
    try:
        troubleshoot.record_request(
            context.access_id,
            administrator_id=context.administrator_id,
            route_name=name,
            path_ids=_path_ids(request),
            method=method,
            outcome=_outcome(status, frame.denied),
        )
    except troubleshoot.TroubleshootRefused as exc:
        if exc.args and exc.args[0] == "troubleshoot_access_ended":
            return HttpResponseRedirect(TROUBLESHOOT_HOME)
        return HttpResponse("View-as access is unavailable.", status=503)
    except DatabaseError:
        return HttpResponse("View-as access is unavailable.", status=503)
    return None


VIEW_AS_REFUSED_TEXT = "Action is unavailable while viewing as a user."
VIEW_AS_UNAVAILABLE_TEXT = "View-as access is unavailable."


def _read_only_write(error):
    """MariaDB error 1792 is a write rejected by the read-only agency transaction."""
    return bool(error.args) and error.args[0] == 1792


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
        with bind(context, request=request) as frame:
            try:
                response = self._handle(request, frame)
            except Exception:
                # An unexpected error is logged too, then raised as it would be otherwise.
                _record(request, context, frame, 500)
                raise
            unlogged = _record(request, context, frame, response.status_code)
            if unlogged is not None:
                return unlogged
            response["X-CYA-View-As-Access"] = context.access_id
            return response

    def _handle(self, request, frame):
        return read_only_response(
            request,
            frame,
            self.get_response,
            readable=route_is_readable,
            allow_downloads=False,
            refused_text=VIEW_AS_REFUSED_TEXT,
            unavailable_text=VIEW_AS_UNAVAILABLE_TEXT,
        )


def read_only_response(
    request,
    frame,
    get_response,
    *,
    readable,
    allow_downloads,
    refused_text,
    unavailable_text,
    audit=True,
):
    """Run the view stack inside a bound read-only frame and answer as the frame allows.

    Shared by view as a user (TEN-15) and an offboarding agency's Administrators (TEN-14): only
    GET and HEAD, only routes that readable(name) accepts, a read-only session, and any refused
    effect or agency write makes the page a 403. allow_downloads keeps attachments (offboarding
    exports); view-as refuses them. With audit, queued refusals are recorded here; otherwise the
    caller records them once the agency lease has ended (cya.view_as.offboarding).
    """
    session = getattr(request, "session", None)
    saved_session = deepcopy(dict(session)) if session is not None else None
    session_modified = getattr(session, "modified", False) if session is not None else False
    if session is not None:
        request.session = ReadOnlySession(session)
    try:
        if request.method not in {"GET", "HEAD"}:
            refuse("METHOD_NOT_READ_ONLY")
        if not readable(route_name(frame)):
            refuse("ROUTE_NOT_READABLE")
        response = get_response(request)
        content_disposition = response.get("Content-Disposition", "")
        disposition, _, parameters = content_disposition.partition(";")
        has_filename = any(
            parameter.partition("=")[0].strip().lower() in {"filename", "filename*"}
            for parameter in parameters.split(";")
        )
        if not allow_downloads and (disposition.strip().lower() == "attachment" or has_filename):
            try:
                response.close()
            finally:
                refuse("FILE_DOWNLOAD_NOT_READ_ONLY")
        if session is not None and (
            dict(session) != saved_session or session.modified != session_modified
        ):
            refuse("SESSION_WRITE")
    except ViewAsRefused:
        response = HttpResponse(refused_text, status=403)
    except ViewAsAuditUnavailable:
        response = HttpResponse(unavailable_text, status=503)
    except DatabaseError as error:
        if not _read_only_write(error):
            if not frame.denied:
                raise
            response = HttpResponse(refused_text, status=403)
        else:
            try:
                refuse("AGENCY_STATE_WRITE")
            except ViewAsRefused:
                response = HttpResponse(refused_text, status=403)
            except ViewAsAuditUnavailable:
                response = HttpResponse(unavailable_text, status=503)
    except Exception:
        if not frame.denied:
            raise
        response = HttpResponse(refused_text, status=403)
    finally:
        if session is not None:
            request.session = session
            session.clear()
            session.update(saved_session)
            session.modified = session_modified

    if audit:
        audit_pending_refusals(frame)

    # A lower layer may catch an exception. A recorded denial still invalidates the page.
    if frame.audit_failed:
        return HttpResponse(unavailable_text, status=503)
    if frame.denied:
        return HttpResponse(refused_text, status=403)
    return response


class ViewAsASGIMiddleware:
    """Bind one view-as context to one WebSocket task and clear it when the connection ends."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        context = scope.get("cya_view_as_context")
        if context is None or scope.get("type") != "websocket":
            return await self.app(scope, receive, send)
        # Each connection task gets an isolated ContextVar token. resolver.ViewAsASGIResolver
        # (#417) runs outside this middleware and inside SessionMiddlewareStack.
        import asyncio

        from asgiref.sync import sync_to_async

        from cya.view_as.context import audit_pending_refusals

        with bind(context, scope=scope) as frame:
            frame.audit_event = asyncio.Event()
            frame.loop = asyncio.get_running_loop()
            closed = False

            async def guarded_send(message):
                nonlocal closed
                if frame.denied:
                    return
                if message.get("type") == "websocket.close":
                    closed = True
                await send(message)

            application_task = asyncio.create_task(self.app(scope, receive, guarded_send))

            async def audit_denial():
                nonlocal closed
                try:
                    while True:
                        await frame.audit_event.wait()
                        frame.audit_event.clear()
                        await sync_to_async(audit_pending_refusals, thread_sensitive=True)(frame)
                        if frame.pending_refusals:
                            continue
                        if frame.denied:
                            if not closed:
                                code = 1011 if frame.audit_failed else 4403
                                await send({"type": "websocket.close", "code": code})
                                closed = True
                            return
                finally:
                    if not application_task.done():
                        application_task.cancel()

            audit_task = asyncio.create_task(audit_denial())
            unhandled_error = None
            try:
                await application_task
            except asyncio.CancelledError as error:
                current_task = asyncio.current_task()
                if current_task is not None and current_task.cancelling():
                    application_task.cancel()
                    audit_task.cancel()
                    await asyncio.gather(application_task, audit_task, return_exceptions=True)
                    raise
                if not frame.denied:
                    unhandled_error = error
            except (ViewAsRefused, ViewAsAuditUnavailable):
                pass
            except BaseException as error:
                unhandled_error = error

            if frame.denied:
                frame.audit_event.set()
                await audit_task
            else:
                audit_task.cancel()
                try:
                    await audit_task
                except asyncio.CancelledError:
                    pass
            if unhandled_error is not None:
                raise unhandled_error
