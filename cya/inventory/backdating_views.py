"""The agency backdating window page (SPEC 10.9 LCR-3, 10.5 IAZ-2, OQ-99; issue #597).

The page needs *inventory settings* at the agency root. It shows the window in force and every
revision, and changes it through ``cya.inventory.backdating``, which checks the grant again.
"""

import logging
import uuid

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.authorization.models import CustomRoleEvent
from cya.authorization.views import ROLE_LABELS
from cya.inventory import backdating
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import MAX_BACKDATING_WINDOW_HOURS
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
TEMPLATE = "inventory/backdating_window.html"
INVALID_WINDOW = (
    f"Enter the window as a whole number of hours from 0 to {MAX_BACKDATING_WINDOW_HOURS}."
)
REFUSALS = {
    "INVALID_WINDOW": INVALID_WINDOW,
    "INVALID_REVISION": "The request was not valid. Reload the page and try again.",
    "STALE_REVISION": "Someone else changed the window. Reload the page and try again.",
    "NO_CHANGE": "That is already the window in force.",
}


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), "MANAGE_INVENTORY_BACKDATING")


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _unavailable(request):
    return render(
        request,
        TEMPLATE,
        {
            "title": "Backdating window unavailable",
            "error": "The backdating window could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _with_roles(organization_id, rows):
    """Name the standard and custom roles each revision's actor held when it was recorded.

    Custom roles are recorded by id. Each is named as its own history named it at that
    revision's instant, so a later rename does not change what an earlier revision shows.
    """
    custom_ids = {str(role_id) for row in rows for role_id in row.actor_custom_roles_at_time}
    events = {}
    if custom_ids:
        for role_id, recorded_at, name in (
            CustomRoleEvent.objects.filter(
                organization_id=organization_id, custom_role_id__in=custom_ids
            )
            .order_by("custom_role_id", "sequence")
            .values_list("custom_role_id", "recorded_at", "name")
        ):
            events.setdefault(str(role_id), []).append((recorded_at, name))

    def name_then(role_id, instant):
        name = "Custom Inventory role"
        for recorded_at, event_name in events.get(str(role_id), ()):
            if recorded_at > instant:
                break
            name = event_name
        return name

    for row in rows:
        row.standard_role_labels = [ROLE_LABELS.get(role, role) for role in row.actor_roles_at_time]
        row.custom_role_labels = [
            name_then(role_id, row.recorded_at) for role_id in row.actor_custom_roles_at_time
        ]
    return rows


def _whole(value):
    """A whole number typed in the form, or None."""
    value = (value or "").strip()
    if not value.isascii() or not value.isdigit() or len(value) > 6:
        return None
    return int(value)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def backdating_window(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not backdating.may_manage(user):
            return _deny(request, user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("backdating window unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    error, status, entered = None, 200, None
    if request.method == "POST":
        entered = request.POST.get("window_hours", "")
        hours = _whole(entered)
        revision = _whole(request.POST.get("revision"))
        if hours is None:
            error, status = INVALID_WINDOW, 400
        elif revision is None:
            error, status = REFUSALS["INVALID_REVISION"], 400
        else:

            def command():
                context = _context(user, _operation_id(request))
                return backdating.set_window(window_hours=hours, revision=revision, **context)

            error, refused, _result = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(reverse("inventory-backdating") + "?saved=1")
            status = refused
    try:
        rows = _with_roles(user.organization_id, backdating.history(user.organization_id))
    except DatabaseError:
        logger.error("backdating window unavailable")
        return _unavailable(request)
    current = rows[0] if rows else None
    return render(
        request,
        TEMPLATE,
        {
            "title": "Backdating window",
            "current": current,
            "hours": current.window_hours if current else 0,
            "revision": current.revision if current else 0,
            "rows": rows,
            "max_hours": MAX_BACKDATING_WINDOW_HOURS,
            "entered": entered,
            "error": error,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )
