"""The stock page (SPEC 10.7 LOT-2 to LOT-4, IAZ-1, IAZ-5; issues #585 and #792).

It lists items under their categories or locations, with each item's variants and stock groups
beneath it (cya.inventory.stock_workspace). It needs *view stock* at one location or more, and
shows only those locations. A refused page is audited (section 3.4); reading stock is not.
"""

import logging
from dataclasses import replace

from django.db import DatabaseError
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.inventory import stock, stock_workspace
from cya.inventory.models import CatalogItem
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


def _choice(value, allowed, default=""):
    return value if value in allowed else default


def _filters(query, categories, locations):
    """The chosen filters. A value that is not offered is ignored: a location the viewer may not
    see is treated as absent (IAZ-5)."""
    page = query.get("page", "")
    return stock_workspace.Filters(
        q=" ".join(query.get("q", "").split())[: stock_workspace.MAX_QUERY],
        category=_choice(query.get("category", ""), dict(categories)),
        location=_choice(_id(query.get("location")), dict(locations)),
        expiry=_choice(query.get("expiry", ""), stock_workspace.EXPIRY),
        quarantine=_choice(query.get("quarantine", ""), ("only",)),
        availability=_choice(query.get("availability", ""), stock_workspace.AVAILABILITY),
        threshold=_choice(query.get("threshold", ""), stock_workspace.THRESHOLDS),
        item=_id(query.get("item")) or "",
        view=_choice(query.get("view", ""), stock_workspace.VIEWS, "category"),
        page=int(page) if page.isascii() and page.isdigit() and len(page) < 7 else 1,
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def stock_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        viewable = stock.viewable_location_ids(user)
        # A grant at the agency root counts even before any location exists (IAZ-1).
        if not viewable and not stock.allowed_at_root(user, "view_stock"):
            return _deny(request, user)
        categories = stock_workspace.categories(user)
        locations = stock_workspace.locations(user)
        filters = _filters(request.GET, categories, locations)
        item = None
        if filters.item:
            item = CatalogItem.objects.filter(
                organization_id=user.organization_id, pk=filters.item
            ).first()
            if item is None:
                filters = replace(filters, item="")
        # An item without stock has no location to be listed under.
        by_category_only = filters.view == "location" and filters.availability in ("none", "all")
        if by_category_only:
            filters = replace(filters, view="category")
        today = stock.agency_today(user.organization)
        error, status = None, 200
        try:
            page = stock_workspace.build(user, filters, today=today)
        except stock_workspace.TooMuchStock:
            page, status = None, 400
            error = (
                "There is too much stock to count on one page. "
                "Search, or choose a location or a category."
            )
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("stock list unavailable (%s)", type(failure).__name__)
        return _unavailable(request)
    return render(
        request,
        "inventory/stock.html",
        {
            "title": "Stock",
            "error": error,
            "filters": filters,
            "by_category_only": by_category_only,
            "page": page,
            "previous_url": filters.query(page=page.number - 1) if page and page.number > 1 else "",
            "next_url": filters.query(page=page.number + 1)
            if page and page.number < page.pages
            else "",
            "without_item_url": filters.query(item="", page=1),
            "clear_url": stock_workspace.Filters(view=filters.view).query(),
            "categories": categories,
            "locations": locations,
            "views": stock_workspace.VIEWS.items(),
            "availabilities": stock_workspace.AVAILABILITY.items(),
            "expiries": stock_workspace.EXPIRY.items(),
            "thresholds": stock_workspace.THRESHOLDS.items(),
            "item": item,
            "today": today,
            "shown_groups": stock_workspace.SHOWN_GROUPS,
        },
        status=status,
    )
