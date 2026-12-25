"""The stock page (SPEC 10.7 LOT-2 to LOT-4, IAZ-1, IAZ-5; issue #585).

It lists the stock groups a user may see: each item or variant by location, lot and expiration
date, with its quantity in the base unit and whether it is usable. It needs *view stock* at one
location or more, and shows only those locations (cya.inventory.stock). A refused page is
audited (section 3.4); reading stock is not.
"""

import logging

from django.db import DatabaseError
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.inventory import stock, thresholds
from cya.inventory.models import CatalogItem, StorageLocation
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), "VIEW_INVENTORY_STOCK")


def _unavailable(request):
    return render(
        request,
        "inventory/stock.html",
        {
            "title": "Stock unavailable",
            "error": "Stock could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _id(value):
    try:
        return canonical_id(value) if value else None
    except (TypeError, ValueError):
        return None


def _summaries(groups, here=None):
    """Per item or variant: its groups, total and usable quantity (LOT-3: expired is counted), and
    each group's direct thresholds at its location (RPL-1, issue #600)."""
    here = here or {}
    summaries = []
    for group in groups:
        target = (group.item.pk, group.variant.pk if group.variant else None)
        if not summaries or summaries[-1]["target"] != target:
            summaries.append(
                {
                    "target": target,
                    "item": group.item,
                    "variant": group.variant,
                    "groups": [],
                    "rows": [],
                    "total": 0,
                    "usable": 0,
                }
            )
        summary = summaries[-1]
        summary["groups"].append(group)
        summary["rows"].append((group, here.get(group.balance_id, ())))
        summary["total"] += group.quantity
        summary["usable"] += group.available_quantity
    return summaries


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def stock_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        viewable = stock.viewable_location_ids(user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("stock access unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    # A grant at the agency root counts even before any location exists (IAZ-1).
    if not viewable and not stock.allowed_at_root(user, "view_stock"):
        return _deny(request, user)
    item_id = _id(request.GET.get("item"))
    location_id = _id(request.GET.get("location"))
    expiry_filter = request.GET.get("expiry", "")
    if expiry_filter not in ("", "attention"):
        expiry_filter = ""
    quarantine_filter = request.GET.get("quarantine", "")
    if quarantine_filter not in ("", "only"):
        quarantine_filter = ""
    try:
        locations = list(
            StorageLocation.objects.filter(organization_id=user.organization_id, pk__in=viewable)
            .filter(state="ACTIVE")
            .order_by("name", "id")
        )
        item = (
            CatalogItem.objects.filter(organization_id=user.organization_id, pk=item_id).first()
            if item_id
            else None
        )
        if location_id and not any(str(row.pk) == location_id for row in locations):
            # IAZ-5: a location the user may not view is treated as absent.
            location_id = None
        groups, more = stock.stock_groups(
            user,
            item_id=item.pk if item else None,
            location_id=location_id,
            attention_only=expiry_filter == "attention",
            quarantine_only=quarantine_filter == "only",
        )
        today = stock.agency_today(user.organization)
        if expiry_filter == "attention":
            groups = [
                group
                for group in groups
                if stock.is_expired(group.expiry, today) or group.warning_days is not None
            ]
        here = thresholds.direct_statuses(user, groups)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("stock list unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    return render(
        request,
        "inventory/stock.html",
        {
            "title": "Stock",
            "summaries": _summaries(groups, here),
            "more": more,
            "locations": locations,
            "location_id": location_id,
            "expiry_filter": expiry_filter,
            "quarantine_filter": quarantine_filter,
            "item": item,
            "today": today,
        },
    )
