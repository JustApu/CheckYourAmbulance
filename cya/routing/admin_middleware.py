"""Keep system-administrator requests outside agency selection (SPEC TEN-8)."""

import time
import uuid

from django.conf import settings
from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseRedirect

from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY
from cya.routing.admin_signin import record_request_refusal
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import SystemAdministrator

ADMIN_ROOT = "/system-admin"
ADMIN_PREFIX = f"{ADMIN_ROOT}/"
PUBLIC_PATHS = {"/system-admin/sign-in/", "/system-admin/callback/"}
SESSION_ADMIN_ID_KEY = "cya_system_admin_id"
SESSION_ADMIN_AUTH_TIME_KEY = "cya_system_admin_auth_time"
AGENCY_USER_KEYS = (SESSION_USER_KEY, SESSION_AUTH_TIME_KEY)


def _valid_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


class SystemAdministratorMiddleware:
    """On every protected system-admin request, load the active entry from routing."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.cya_system_admin_route = (
            request.path_info == ADMIN_ROOT or request.path_info.startswith(ADMIN_PREFIX)
        )
        request.cya_system_admin = None
        if not request.cya_system_admin_route:
            return self.get_response(request)
        if request.path_info in PUBLIC_PATHS:
            return self._without_agency_identity(request)

        session = request.session
        admin_id = session.get(SESSION_ADMIN_ID_KEY)
        auth_time = session.get(SESSION_ADMIN_AUTH_TIME_KEY)
        age = time.time() - auth_time if type(auth_time) is int else None
        max_age = settings.CYA_SESSION_MAX_AGE
        if age is not None and -60 <= age <= max_age and _valid_uuid(admin_id):
            try:
                request.cya_system_admin = (
                    SystemAdministrator.objects.using(ROUTING_ALIAS)
                    .filter(pk=admin_id, active=True)
                    .first()
                )
            except DatabaseError:
                return HttpResponse(
                    "System-administrator access is unavailable.",
                    status=503,
                    content_type="text/plain; charset=utf-8",
                )
        if request.cya_system_admin is None:
            if admin_id is not None:
                if not _valid_uuid(admin_id):
                    reason = "INVALID_ADMIN_SESSION"
                elif age is None or age < -60 or age > max_age:
                    reason = "ADMIN_SESSION_EXPIRED"
                else:
                    reason = "ADMINISTRATOR_INACTIVE"
                try:
                    record_request_refusal(
                        reason,
                        administrator_id=admin_id if _valid_uuid(admin_id) else None,
                    )
                except Exception:
                    return HttpResponse(
                        "System-administrator access is unavailable.",
                        status=503,
                        content_type="text/plain; charset=utf-8",
                    )
            session.pop(SESSION_ADMIN_ID_KEY, None)
            session.pop(SESSION_ADMIN_AUTH_TIME_KEY, None)
            return HttpResponseRedirect("/system-admin/sign-in/")
        return self._without_agency_identity(request)

    def _without_agency_identity(self, request):
        """Prevent CurrentUserMiddleware from reading an agency identity on this route."""
        session = request.session
        modified = session.modified
        saved = {key: session.pop(key, None) for key in AGENCY_USER_KEYS}
        inner_session = dict(session)
        try:
            return self.get_response(request)
        finally:
            changed_by_response = dict(session) != inner_session
            if not getattr(request, "cya_drop_agency_identity", False):
                for key, value in saved.items():
                    if value is not None:
                        session[key] = value
            session.modified = (
                modified
                or changed_by_response
                or getattr(request, "cya_drop_agency_identity", False)
            )
