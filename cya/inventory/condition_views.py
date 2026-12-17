"""Condition value settings for accountable property (SPEC 10.13 PROP-12, 10.5 IAZ-2, OQ-110;
issue #617).

The page needs *inventory settings* at the agency root. Every change goes through
``cya.inventory.conditions``, which checks the grant again.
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
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import conditions, stock
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import PropertyCondition, PropertyConditionEvent
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
EVENT_LABELS = {
    "CREATED": "Created",
    "UPDATED": "Saved",
    "DEACTIVATED": "Deactivated",
    "REACTIVATED": "Reactivated",
}
REFUSALS = {
    "INVALID_CONDITION": "The condition details were not valid.",
    "INVALID_CONDITION_NAME": "Enter a condition name of up to 100 characters.",
    "INVALID_CONDITION_SORT_ORDER": "Enter the order as a whole number from 0 to 1,000,000.",
    "CONDITION_NAME_EXISTS": "Another condition already has that name.",
    "CONDITION_NOT_FOUND": "That condition was not found.",
    "STALE_REVISION": "Someone else changed this condition. Reload the page and try again.",
    "NO_CHANGE": "Nothing was changed.",
    "INVALID_ACTIVE_STATE": INVALID_REQUEST,
}


def _deny(request, user, action):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), action)


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _unavailable(request):
    return render(
        request,
        "inventory/property_conditions.html",
        {
            "title": "Property conditions unavailable",
            "error": "The conditions could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _values(request):
    return {
        "name": request.POST.get("name", ""),
        "sort_order": request.POST.get("sort_order", ""),
    }


def _command(request, user, action):
    if action not in {"add", "update", "set_active"}:
        raise CommandRefused("INVALID_ACTION")
    context = _context(user, _operation_id(request))
    if action == "add":
        values = _values(request)
        return lambda: conditions.create_condition(values=values, **context)
    condition_id = canonical_id(request.POST.get("condition_id", ""))
    revision = int(request.POST.get("revision", ""))
    if action == "set_active":
        state = request.POST.get("active")
        if state not in ("1", "0"):
            raise ValueError("invalid active state")
        return lambda: conditions.set_condition_active(
            condition_id=condition_id, revision=revision, active=state == "1", **context
        )
    values = _values(request)
    return lambda: conditions.update_condition(
        condition_id=condition_id, revision=revision, values=values, **context
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def condition_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not stock.allowed_at_root(user, "inventory_settings"):
            return _deny(request, user, "MANAGE_PROPERTY_CONDITIONS")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("property conditions unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    error, status = None, 200
    form = {}
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            command = _command(request, user, action)
        except (CommandRefused, TypeError, ValueError):
            error, status = INVALID_REQUEST, 400
        else:
            error, refused, _result = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(reverse("inventory-property-conditions") + "?saved=1")
            status = refused
        if action == "add":
            form = _values(request)
    try:
        rows = list(
            PropertyCondition.objects.filter(organization_id=user.organization_id).order_by(
                "-active", "sort_order", "name", "id"
            )
        )
        events = list(
            PropertyConditionEvent.objects.filter(organization_id=user.organization_id)
            .select_related("actor_user", "condition")
            .order_by("-recorded_at", "-id")[:50]
        )
    except DatabaseError:
        logger.error("property conditions unavailable")
        return _unavailable(request)
    for event in events:
        event.label = EVENT_LABELS.get(event.event_type, event.event_type)
    return render(
        request,
        "inventory/property_conditions.html",
        {
            "title": "Property conditions",
            "rows": rows,
            "events": events,
            "error": error,
            "form": form,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )
