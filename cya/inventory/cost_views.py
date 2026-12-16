"""Stock value and cost corrections (SPEC 10.7 CST-1 to CST-4, IAZ-2; issue #586).

The page shows only stock groups at locations where the user has *financial view*; a user with it
nowhere is refused, and the refusal is audited (section 3.4). Each value states the quantity of
unknown cost and is never shown as complete while some is unknown (CST-4). Correcting a cost needs
*financial manage* at the layer's location and a reason; cya.inventory.costs checks it again.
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
from cya.core.audit_commands import CommandRefused
from cya.inventory import costs
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import StorageLocation
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
GROUP_LIMIT = 500
ORIGIN_LABELS = {
    "RECEIPT": "Receipt",
    "OPENING_BALANCE": "Opening balance",
    "RETURN": "Return",
}
REFUSALS = {
    "INVALID_COST": "Enter a cost of zero or more, with up to 4 decimal places, or leave it empty.",
    "COST_REASON_REQUIRED": "Give a reason of up to 2,000 characters for the correction.",
    "COST_LAYER_NOT_FOUND": "That cost layer was not found.",
    "NO_CHANGE": "That is already the cost.",
}


def _financial_locations(user):
    cache = {}
    return {
        location_id
        for location_id in StorageLocation.objects.filter(
            organization_id=user.organization_id
        ).values_list("pk", flat=True)
        if costs.may_view_costs(user, location_id, cache)
    }


def _unavailable(request):
    return render(
        request,
        "inventory/value.html",
        {
            "title": "Stock value unavailable",
            "error": "Stock value could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _layers(user, balance, manage_cache, replays):
    rows = []
    for entry in costs.held(balance, replays):
        layer = entry.layer
        origin = ORIGIN_LABELS[layer.origin] if layer else "No cost recorded"
        if entry.transferred:
            origin += ", transferred"
        rows.append(
            {
                "id": layer.pk if layer else None,
                "received": entry.received_at,
                "origin": origin,
                "quantity": entry.quantity,
                "unit_cost": costs.unit_cost(layer),
                # Corrected where the stock was received (CST-3).
                "correctable": layer is not None
                and costs._allowed(
                    user, "financial_manage", layer.balance.location_id, manage_cache
                ),
            }
        )
    return rows


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def stock_value(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error = None
    status = 200
    try:
        # A grant at the agency root counts even before any location exists (IAZ-1).
        if not _financial_locations(user) and not costs.allowed_at_root(user, "financial_view"):
            from cya.shell import navigation
            from cya.shell.views import deny_section

            return deny_section(request, user, navigation.roles_for(user), "VIEW_INVENTORY_VALUE")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("stock value unavailable (%s)", type(failure).__name__)
        return _unavailable(request)
    if request.method == "POST":
        if request.POST.get("action") != "correct":
            error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            try:
                context = _context(user, _operation_id(request))
            except (CommandRefused, ValueError):
                error, status = "The request was not valid. Reload the page and try again.", 400
            else:
                error, refused, _result = _run(
                    request,
                    user,
                    lambda: costs.correct_cost(
                        layer_id=request.POST.get("layer_id", ""),
                        unit_cost=request.POST.get("unit_cost", "").strip() or None,
                        reason=request.POST.get("reason", ""),
                        **context,
                    ),
                    REFUSALS,
                )
                if refused == 403:
                    return render(
                        request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                    )
                if error is None:
                    return HttpResponseRedirect(reverse("inventory-value") + "?saved=1")
                status = refused
    try:
        total = costs.valuation(user)
        manage_cache = {}
        replays = {}
        groups = [
            {
                "balance": balance,
                "value": value,
                "layers": _layers(user, balance, manage_cache, replays),
            }
            for balance, value in total.groups[:GROUP_LIMIT]
        ]
    except (DatabaseError, AuthorizationUnavailable, ValueError, CommandRefused) as failure:
        logger.error("stock value unavailable (%s)", type(failure).__name__)
        return _unavailable(request)
    return render(
        request,
        "inventory/value.html",
        {
            "title": "Stock value",
            "total": total,
            "groups": groups,
            "more": len(total.groups) > GROUP_LIMIT,
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "saved": request.GET.get("saved") == "1" and error is None,
        },
        status=status,
    )
