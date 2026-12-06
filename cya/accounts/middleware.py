"""Attach the signed-in user to each request, re-validated every time.

request.cya_user is the active User, or None. On every request the session
must name an existing, active user in an active organization, and the Google
sign-in must be younger than settings.CYA_SESSION_MAX_AGE seconds. Otherwise
the session is cleared. So a user deactivated here loses access on their next
request, and a user disabled in Google Workspace loses access once the session
ages out, because signing in again requires Google to accept them (AUTH-2,
AUTH-4). Roles are not cached in the session: authorization loads them from
the database on each command (SPEC 3.2).
"""

import time
import uuid
from zoneinfo import ZoneInfo

from django.utils import timezone

from cya.accounts.models import User

SESSION_USER_KEY = "cya_user_id"
SESSION_AUTH_TIME_KEY = "cya_auth_time"
CLOCK_SKEW_SECONDS = 60


def session_user(request, max_age):
    from cya.routing.context import selected

    session = request.session
    user_id = session.get(SESSION_USER_KEY)
    if user_id is None:
        return None
    if selected() is None:
        # Agency sign-in's own pages run with no agency selected (cya.routing.middleware
        # AGENCY_FREE_PATHS): no user is read there, and the session is left for the callback.
        return None
    auth_time = session.get(SESSION_AUTH_TIME_KEY)
    age = time.time() - auth_time if isinstance(auth_time, int) else None
    user = None
    if age is not None and -CLOCK_SKEW_SECONDS <= age <= max_age and _is_uuid(user_id):
        user = (
            User.objects.select_related("organization")
            .filter(pk=user_id, active=True, organization__active=True)
            .first()
        )
    if user is None:
        session.flush()
    return user


def view_as_target(view_as):
    """The view-as target as an active user of an active organization in the bound agency,
    read through the request's read-only connection; refused if they no longer qualify."""
    from cya.view_as.context import refuse

    user = (
        User.objects.select_related("organization")
        .filter(pk=view_as.target_user_id, active=True, organization__active=True)
        .first()
    )
    if user is None:
        refuse("TARGET_NOT_AVAILABLE")
    return user


def _is_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


class CurrentUserMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings

        if getattr(request, "cya_routing_only_route", False):
            # No agency is selected on a routing-only route (the contact intake, TEN-16), so no
            # agency user is read; the session is left as it is.
            request.cya_user = None
            return self.get_response(request)
        from cya.view_as.context import current as current_view_as

        view_as = current_view_as()
        if view_as is not None:
            # TEN-15: the request is authorized as the target user's own would be. The session
            # is the administrator's and is never read for an agency identity here.
            request.cya_user = view_as_target(view_as)
            return self.get_response(request)
        request.cya_user = session_user(request, settings.CYA_SESSION_MAX_AGE)
        return self.get_response(request)


class OrganizationTimezoneMiddleware:
    """Render human-facing timestamps in the signed-in user's station zone."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "cya_user", None)
        if user is None:
            timezone.deactivate()
        else:
            timezone.activate(ZoneInfo(user.organization.station_zone))
        return self.get_response(request)
