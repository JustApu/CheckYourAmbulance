"""Threshold and replenishment pages (SPEC 10.11 RPL-1 to RPL-3, IAZ-1, IAZ-5; issue #600).

The list and a threshold's page show only thresholds where the user may view stock (at the agency
root for an agency threshold); setting and clearing need manage stock there. The replenishment
page lists suggestions only; a transfer row links to a prefilled new-transfer form, and nothing
is created until the user saves it. A read that fails answers 503, never a partial list.
"""

import logging
from uuid import uuid4

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import entitlements, thresholds
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.item_labels import ItemChoice, choice_options, safe_choice_options
from cya.inventory.models import CatalogItem, CatalogVariant, StockThreshold, StorageLocation
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)

REFUSALS = {
    "INVALID_LEVELS": "Enter whole numbers of at least zero, with minimum ≤ target ≤ maximum.",
    "NO_LEVEL_SET": "Enter a minimum, a target or a maximum.",
    "INVALID_THRESHOLD_SCOPE": "Choose a location for this location or beneath it, or none for "
    "the whole agency.",
    "LOCATION_NOT_FOUND": "Choose a location from this agency.",
    "LOCATION_NOT_ELIGIBLE": "Choose an active ordinary location, not quarantine or in transit.",
    "CATALOG_ITEM_NOT_FOUND": "Choose an item from this agency.",
    "ITEM_NOT_STOCKED": "That item is not stocked inventory.",
    "VARIANT_NOT_OF_ITEM": "Choose a variant of that item, or none for the whole item.",
    "INVALID_REASON": "The reason is not valid.",
    "STALE_REVISION": "The threshold changed or already exists. Reload it and try again.",
    "THRESHOLD_NOT_FOUND": "That threshold no longer exists.",
    "THRESHOLD_NOT_SET": "That threshold is already cleared.",
}
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
OUT_OF_STOCK = "OUT_OF_STOCK"
FILTERS = {OUT_OF_STOCK: "Out of stock", **thresholds.STATUS_LABELS}
LEVEL_FIELDS = ("minimum", "target", "maximum")


def _deny(request, user, action):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), action)


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _unavailable(request, template="inventory/thresholds.html"):
    return render(
        request,
        template,
        {
            "title": "Thresholds unavailable",
            "error": "Thresholds could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _id(value):
    try:
        return canonical_id(value) if value else None
    except (TypeError, ValueError):
        return None


def _level(value):
    value = (value or "").strip()
    if value == "":
        return None
    if not value.isdigit():
        raise ValueError("invalid level")
    return int(value)


def _levels(post):
    return {field: _level(post.get(field)) for field in LEVEL_FIELDS}


def _revision(value):
    value = (value or "").strip()
    if not value.isdigit():
        raise ValueError("invalid revision")
    return int(value)


def _form_context(user, visibility):
    """Pickers: stock items and their variants, and the locations the user may set at."""
    items = list(
        CatalogItem.objects.filter(organization_id=user.organization_id, kind="INVENTORY")
        .exclude(tracking_mode="INDIVIDUAL")
        .order_by("name", "internal_id", "id")[:2000]
    )
    variants = list(
        CatalogVariant.objects.filter(organization_id=user.organization_id, item__kind="INVENTORY")
        .exclude(item__tracking_mode="INDIVIDUAL")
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
    items = [item for item in items if str(item.pk) in item_labels]
    variants = [variant for variant in variants if str(variant.pk) in variant_labels]
    for item in items:
        item.choice_label = item_labels[str(item.pk)]
    for variant in variants:
        variant.choice_label = variant_labels[str(variant.pk)]
    locations = [
        row
        for row in StorageLocation.objects.filter(
            organization_id=user.organization_id, state="ACTIVE", kind="ORDINARY"
        ).order_by("name", "id")
        if visibility.access.may("manage_stock", str(row.pk))
    ]
    return {
        "items": items,
        "variants": variants,
        "ambiguous_choices": ambiguous_items or ambiguous_variants,
        "locations": locations,
        "can_agency": visibility.root_manage,
        "operation_id": str(uuid4()),
    }


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def threshold_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    location_id = _id(request.GET.get("location"))
    item_id = _id(request.GET.get("item"))
    status = request.GET.get("status", "")
    if status not in FILTERS:
        status = ""
    try:
        visibility = thresholds.Visibility(user)
        if not visibility.may_enter():
            return _deny(request, user, "VIEW_INVENTORY_THRESHOLDS")
        states, visibility = thresholds.states_for(user)
        locations = sorted(
            {state.threshold.location for state in states if state.threshold.location is not None},
            key=lambda row: (row.name, str(row.pk)),
        )
        items = sorted(
            {state.threshold.item for state in states},
            key=lambda row: (row.name, row.internal_id, str(row.pk)),
        )
        item_options, ambiguous_items, ambiguous_labels = choice_options(
            [ItemChoice(str(item.pk), item) for item in items]
        )
        item_labels = dict(item_options)
        if item_id in ambiguous_labels:
            item_labels[item_id] = f"{ambiguous_labels[item_id]} (current filter; ambiguous label)"
        elif item_id is not None and item_id not in item_labels:
            item_id = None
        items = [item for item in items if str(item.pk) in item_labels]
        for item in items:
            item.choice_label = item_labels[str(item.pk)]
        if location_id:
            states = [state for state in states if str(state.threshold.location_id) == location_id]
        if item_id:
            states = [state for state in states if str(state.threshold.item_id) == item_id]
        if status == OUT_OF_STOCK:
            states = [state for state in states if state.usable == 0]
        elif status:
            states = [state for state in states if state.status == status]
        can_set = thresholds.may_manage_any(user, visibility.access)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("thresholds unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    return render(
        request,
        "inventory/thresholds.html",
        {
            "title": "Stock thresholds",
            "states": states,
            "locations": locations,
            "items": items,
            "ambiguous_choices": ambiguous_items,
            "location_id": location_id,
            "item_id": item_id,
            "status": status,
            "statuses": FILTERS.items(),
            "can_set": can_set,
            "cleared": request.GET.get("cleared"),
        },
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def threshold_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    template = "inventory/threshold_form.html"
    try:
        visibility = thresholds.Visibility(user)
        if not thresholds.may_manage_any(user, visibility.access):
            return _deny(request, user, "SET_INVENTORY_THRESHOLD")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("threshold form unavailable (%s)", type(error).__name__)
        return _unavailable(request, template)
    error, status, form = None, 200, {}
    if request.method == "POST":
        form = {
            key: request.POST.get(key, "")
            for key in ("scope", "location_id", "item_id", "variant_id", "reason", *LEVEL_FIELDS)
        }
        try:
            values = _levels(request.POST)
            context = _context(user, _operation_id(request))
        except (TypeError, ValueError, CommandRefused):
            error, status = INVALID_REQUEST, 400
        else:
            scope = request.POST.get("scope", "")
            error, refused, result = _run(
                request,
                user,
                lambda: thresholds.set_threshold(
                    scope=scope,
                    location_id=None if scope == "AGENCY" else request.POST.get("location_id"),
                    item_id=request.POST.get("item_id", ""),
                    variant_id=request.POST.get("variant_id") or None,
                    reason=request.POST.get("reason", ""),
                    revision=0,
                    **values,
                    **context,
                ),
                REFUSALS,
            )
            if refused == 403:
                return _forbidden(request)
            if error is None:
                target = reverse("inventory-threshold", args=[result.body["threshold_id"]])
                return HttpResponseRedirect(target + "?saved=1")
            status = refused
    try:
        page = _form_context(user, visibility)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("threshold form unavailable (%s)", type(error).__name__)
        return _unavailable(request, template)
    page.update({"title": "New stock threshold", "error": error, "form": form})
    return render(request, template, page, status=status)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def threshold_detail(request, threshold_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    threshold_id = _id(threshold_id)
    if threshold_id is None:
        raise Http404
    template = "inventory/threshold.html"
    error, status = None, 200
    try:
        threshold = StockThreshold.objects.filter(
            organization_id=user.organization_id, pk=threshold_id
        ).first()
        if threshold is None:
            raise Http404
        visibility = thresholds.Visibility(user)
        # IAZ-5: a threshold the user may not view is absent.
        if not visibility.may_view(threshold):
            raise Http404
        if request.method == "POST":
            action = request.POST.get("action", "")
            try:
                revision = _revision(request.POST.get("revision"))
                context = _context(user, _operation_id(request))
                if action == "set":
                    values = _levels(request.POST)

                    def command():
                        return thresholds.set_threshold(
                            scope=threshold.scope,
                            location_id=threshold.location_id,
                            item_id=threshold.item_id,
                            variant_id=threshold.variant_id,
                            reason=request.POST.get("reason", ""),
                            revision=revision,
                            **values,
                            **context,
                        )
                elif action == "clear":

                    def command():
                        return thresholds.clear_threshold(
                            threshold_id=str(threshold.pk),
                            revision=revision,
                            reason=request.POST.get("reason", ""),
                            **context,
                        )
                else:
                    raise ValueError("unknown action")
            except (TypeError, ValueError, CommandRefused):
                error, status = INVALID_REQUEST, 400
            else:
                error, refused, _result = _run(request, user, command, REFUSALS)
                if refused == 403:
                    return _forbidden(request)
                if error is None:
                    flag = "saved" if action == "set" else "cleared"
                    return HttpResponseRedirect(
                        reverse("inventory-threshold", args=[threshold.pk]) + f"?{flag}=1"
                    )
                status = refused
        book = thresholds.Book(
            user.organization,
            thresholds=StockThreshold.objects.filter(pk=threshold.pk),
        )
        state = book.states[0]
        events = list(threshold.events.select_related("actor_user").order_by("sequence"))
        can_manage = visibility.may_manage(threshold)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("threshold unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": "Stock threshold",
            "state": state,
            "threshold": state.threshold,
            "events": events,
            "error": error,
            "saved": request.GET.get("saved"),
            "cleared": request.GET.get("cleared"),
            "can_manage": can_manage,
            "operation_id": str(uuid4()),
        },
        status=status,
    )


def _transfer_link(row):
    query = urlencode(
        {
            "source": str(row.source.pk),
            "destination": str(row.destination.pk),
            "target": row.transfer_target,
            "quantity": str(row.quantity),
        }
    )
    return reverse("inventory-transfer-new") + "?" + query


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def replenishment(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    template = "inventory/replenishment.html"
    try:
        visibility = thresholds.Visibility(user)
        if not visibility.may_enter():
            return _deny(request, user, "VIEW_INVENTORY_REPLENISHMENT")
        short, rows = thresholds.suggest(user)
        show_demand = entitlements.may_see_demand(user)
        demand = entitlements.anticipated_demand(user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("replenishment unavailable (%s)", type(error).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": "Replenishment",
            "short": short,
            "show_demand": show_demand,
            "demand": demand,
            "rows": [
                {
                    "row": row,
                    "link": _transfer_link(row) if row.kind == thresholds.TRANSFER else None,
                }
                for row in rows
            ],
        },
    )
