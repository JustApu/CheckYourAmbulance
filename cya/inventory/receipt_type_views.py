"""The receipt-type page (SPEC 10.8 MOV-1, 10.5 IAZ-2, AC-50 item 8; issue #668).

One page lists the agency's receipt types, active and inactive, in list order, with their
history, and adds, renames, reorders, deactivates and reactivates them. It needs the agency-wide
catalog grant, like the supplier pages; a refusal is audited (section 3.4). Every change goes
through cya.inventory.receipt_types, which checks the grant again.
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
from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import receipt_types
from cya.inventory.catalog_views import (
    _active,
    _allowed,
    _context,
    _operation_id,
    _run,
    _Unavailable,
    history_offset,
    history_page,
)
from cya.inventory.models import ReceiptType, ReceiptTypeEvent
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
ACTIONS = frozenset({"add", "update", "set_active"})
EVENT_LABELS = {
    "CREATED": "Receipt type added",
    "UPDATED": "Receipt type changed",
    "DEACTIVATED": "Receipt type made inactive",
    "REACTIVATED": "Receipt type made active",
}
REFUSALS = {
    "RECEIPT_TYPE_NAME_EXISTS": "Another receipt type already has that name.",
    "INVALID_RECEIPT_TYPE": "The receipt type details were not valid.",
    "INVALID_RECEIPT_TYPE_NAME": "Enter a receipt type name of up to 100 characters.",
    "INVALID_RECEIPT_TYPE_SORT_ORDER": "Enter the order as a whole number from 0 to 1,000,000.",
    "STALE_REVISION": "Someone else changed this receipt type. Reload the page and try again.",
    "NO_CHANGE": "Nothing was changed.",
    "RECEIPT_TYPE_NOT_FOUND": "That receipt type was not found.",
}


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), "MANAGE_INVENTORY_RECEIPT_TYPES")


def _unavailable(request):
    return render(
        request,
        "inventory/receipt_types.html",
        {
            "title": "Receipt types unavailable",
            "error": "The receipt types could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _command(request, user):
    """The command a valid form asks for; a malformed request raises CommandRefused or
    ValueError and changes nothing."""
    action = request.POST.get("action", "")
    if action not in ACTIONS:
        raise ValueError("unknown action")
    context = _context(user, _operation_id(request))
    if action == "add":
        values = {
            "name": request.POST.get("name", ""),
            "sort_order": request.POST.get("sort_order", ""),
        }
        return lambda: receipt_types.create_receipt_type(values=values, **context)
    receipt_type_id = canonical_id(request.POST.get("receipt_type_id", ""))
    revision = int(request.POST.get("revision", ""))
    if action == "set_active":
        # Exactly "1" or "0": a missing or malformed state never deactivates a type.
        active = _active(request.POST)
        return lambda: receipt_types.set_receipt_type_active(
            receipt_type_id=receipt_type_id, revision=revision, active=active, **context
        )
    values = {
        "name": request.POST.get("name", ""),
        "sort_order": request.POST.get("sort_order", ""),
    }
    return lambda: receipt_types.update_receipt_type(
        receipt_type_id=receipt_type_id, revision=revision, values=values, **context
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def receipt_type_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not _allowed(user):
            return _deny(request, user)
    except _Unavailable:
        return _unavailable(request)
    error = status = None
    form = {}
    if request.method == "POST":
        form = request.POST
        try:
            command = _command(request, user)
        except (CommandRefused, TypeError, ValueError):
            error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            error, status, _result = _run(request, user, command, REFUSALS)
            if status == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
            if error is None:
                return HttpResponseRedirect(reverse("inventory-receipt-types") + "?saved=1")
    try:
        rows = list(
            ReceiptType.objects.filter(organization_id=user.organization_id).order_by(
                "-active", "sort_order", "name", "id"
            )
        )
        events, history = history_page(
            ReceiptTypeEvent.objects.filter(organization_id=user.organization_id)
            .select_related("actor_user", "receipt_type")
            .order_by("-recorded_at", "-id"),
            history_offset(request),
        )
    except DatabaseError:
        logger.error("receipt types unavailable")
        return _unavailable(request)
    for event in events:
        event.label = EVENT_LABELS.get(event.event_type, event.event_type)
    return render(
        request,
        "inventory/receipt_types.html",
        {
            "title": "Receipt types",
            "types": rows,
            "events": events,
            **history,
            "error": error,
            "form": form if form.get("action") == "add" else {},
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )
