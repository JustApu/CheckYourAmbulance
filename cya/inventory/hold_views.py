"""Hold placement, release and history pages (SPEC 10.8 MOV-12, issue #595).

Reading holds needs view stock where the hold can apply; placing and releasing need adjust at the
hold's scope. A quantity hold is allocated by the command, never reserved by a draft or a form.
"""

import logging
from uuid import uuid4

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.inventory import holds, stock, stock_context
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.item_labels import ItemChoice, safe_choice_options
from cya.inventory.models import CatalogItem, CatalogVariant, StockHold, StorageLocation
from cya.inventory.receiving import Access
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)

REFUSALS = {
    "HOLD_REASON_REQUIRED": "Enter a reason for the hold.",
    "INVALID_HOLD_TARGET": "Choose an item, lot or quantity hold with the matching details.",
    "INVALID_HOLD_SCOPE": "Choose agency or location scope, with a location when needed.",
    "CATALOG_ITEM_NOT_FOUND": "Choose an item from this agency.",
    "CATALOG_VARIANT_NOT_FOUND": "Choose a variant of that item.",
    "VARIANT_REQUIRED": "Choose the exact variant to hold.",
    "ITEM_NOT_STOCKED": "That item is not stocked inventory.",
    "INVALID_LOT": "The lot is not valid.",
    "INVALID_EXPIRY": "Enter the expiry as a valid date.",
    "INVALID_QUANTITY": "Enter a whole quantity of at least one.",
    "LOCATION_NOT_FOUND": "Choose a location from this agency.",
    "LOCATION_RETIRED": "That location is retired.",
    "INSUFFICIENT_STOCK": "There is not enough unheld stock in that scope.",
    "TOO_MANY_STOCK_GROUPS": "That quantity spans too many stock groups.",
    "HOLD_NOT_FOUND": "That hold no longer exists.",
    "HOLD_NOT_ACTIVE": "That hold has already been released or disposed of.",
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
        "inventory/holds.html",
        {
            "title": "Holds unavailable",
            "error": "Holds could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _may_enter(user):
    if stock.allowed_at_root(user, "view_stock"):
        return True
    return bool(stock.viewable_location_ids(user))


def _scope_visible(access, hold):
    return holds.may_view(access, hold)


def _visible_states(user, rows):
    access = Access(user)
    visible = [row for row in rows if _scope_visible(access, row)]
    return zip(visible, holds.hold_states(visible), strict=True)


def _quantity(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError("invalid quantity") from None


def _started_form(started):
    """The form for what the user chose on the stock page (issue #796): that lot, or the item when
    it has none, at that location. The user can still change every part."""
    if not started.item_id:
        return {}
    return {
        "target_kind": "LOT" if started.lot else "ITEM",
        "scope": "LOCATION" if started.location_id else "",
        "item_id": started.item_id,
        "variant_id": started.variant_id,
        "lot": started.lot,
        "expiry": started.expiry,
        "location_id": started.location_id,
    }


def _form_context(user):
    access = Access(user)
    items = list(
        CatalogItem.objects.filter(organization_id=user.organization_id).order_by(
            "name", "internal_id", "id"
        )[:2000]
    )
    variants = list(
        CatalogVariant.objects.filter(organization_id=user.organization_id)
        .select_related("item")
        .order_by("item__name", "internal_id", "id")[:2000]
    )
    item_options, ambiguous_items = safe_choice_options(
        [ItemChoice(str(item.pk), item) for item in items]
    )
    variant_options, ambiguous_variants = safe_choice_options(
        [ItemChoice(str(variant.pk), variant.item, variant) for variant in variants]
    )
    item_labels = dict(item_options)
    variant_labels = dict(variant_options)
    for item in items:
        item.choice_label = item_labels.get(str(item.pk), "")
    for variant in variants:
        variant.choice_label = variant_labels.get(str(variant.pk), "")
    locations = [
        row
        for row in StorageLocation.objects.filter(
            organization_id=user.organization_id, state="ACTIVE"
        ).order_by("name", "id")
        if access.may("adjust", str(row.pk))
    ]
    return {
        "items": items,
        "variants": variants,
        "ambiguous_choices": ambiguous_items or ambiguous_variants,
        "locations": locations,
        "can_agency": stock.allowed_at_root(user, "adjust"),
        "operation_id": str(uuid4()),
    }


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def hold_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not _may_enter(user):
            return _deny(request, user, "VIEW_INVENTORY_HOLDS")
        rows = list(
            StockHold.objects.filter(organization_id=user.organization_id)
            .select_related("location", "balance", "balance__location", "item", "variant")
            .order_by("-recorded_at", "-id")[:500]
        )
        states = list(_visible_states(user, rows))
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("holds unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    return render(
        request,
        "inventory/holds.html",
        {
            "title": "Stock holds",
            "states": states,
            "saved": request.GET.get("saved"),
            "released": request.GET.get("released"),
            "can_place": any(holds.has_active_hold_for_scope(hold, user) for hold, _state in states)
            or Access(user).anywhere("adjust")
            or stock.allowed_at_root(user, "adjust"),
        },
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def hold_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = Access(user)
        if not (access.anywhere("adjust") or stock.allowed_at_root(user, "adjust")):
            return _deny(request, user, "PLACE_INVENTORY_HOLD")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("hold form unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    error, status = None, 200
    form = {}
    if request.method == "POST":
        form = {
            key: request.POST.get(key, "")
            for key in (
                "target_kind",
                "scope",
                "item_id",
                "variant_id",
                "lot",
                "expiry",
                "quantity",
                "location_id",
                "reason",
            )
        }
        try:
            target_kind = request.POST.get("target_kind", "")
            lot = request.POST.get("lot", "")
            if target_kind.upper() == "QUANTITY" and lot == "":
                lot = None
            quantity = _quantity(request.POST.get("quantity"))

            def command():
                return holds.place_hold(
                    target_kind=target_kind,
                    scope=request.POST.get("scope", ""),
                    item_id=request.POST.get("item_id", ""),
                    variant_id=request.POST.get("variant_id") or None,
                    lot=lot,
                    expiry=request.POST.get("expiry") or None,
                    quantity=quantity,
                    location_id=request.POST.get("location_id") or None,
                    reason=request.POST.get("reason", ""),
                    **_context(user, _operation_id(request)),
                )
        except (TypeError, ValueError):
            error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            error, refused, _result = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(reverse("inventory-holds") + "?saved=1")
            status = refused
    try:
        if request.method != "POST":
            form = _started_form(stock_context.from_query(user, request.GET))
        context = _form_context(user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("hold form unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    context.update(
        {
            "title": "Place a stock hold",
            "error": error,
            "form": form,
            "saved": request.GET.get("saved"),
        }
    )
    return render(request, "inventory/hold_form.html", context, status=status)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def hold_detail(request, hold_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        hold_id = canonical_id(hold_id)
    except (TypeError, ValueError):
        raise Http404 from None
    try:
        hold = (
            StockHold.objects.filter(organization_id=user.organization_id, pk=hold_id)
            .select_related("location", "balance", "balance__location", "item", "variant")
            .first()
        )
        if hold is None:
            raise Http404
        states = list(_visible_states(user, [hold]))
        if not states:
            raise Http404
        state = states[0][1]
        if request.method == "POST":
            if request.POST.get("action") != "release":
                error, status = "The request was not valid. Reload the page and try again.", 400
            else:

                def command():
                    return holds.release_hold(
                        hold_id=str(hold.pk), **_context(user, _operation_id(request))
                    )

                error, refused, _result = _run(request, user, command, REFUSALS)
                if refused == 403:
                    return _forbidden(request)
                if error is None:
                    return HttpResponseRedirect(
                        reverse("inventory-hold", args=[hold.pk]) + "?released=1"
                    )
                status = refused
        else:
            error, status = None, 200
        events = list(hold.events.order_by("sequence"))
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("hold detail unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    return render(
        request,
        "inventory/hold.html",
        {
            "title": "Stock hold",
            "hold": hold,
            "state": state,
            "events": events,
            "error": error,
            "status": status,
            "released": request.GET.get("released"),
            "can_release": state.active and holds.has_active_hold_for_scope(hold, user),
            "operation_id": str(uuid4()),
        },
        status=status,
    )
