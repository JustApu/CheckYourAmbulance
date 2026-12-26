"""Recall trace page (SPEC 10.8 MOV-12, issue #595)."""

import logging

from django.db import DatabaseError
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.inventory import recall, stock
from cya.inventory.item_labels import ItemChoice, choice_options
from cya.inventory.models import CatalogItem, CatalogVariant
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), "VIEW_INVENTORY_RECALL")


def _unavailable(request):
    return render(
        request,
        "inventory/recall.html",
        {
            "title": "Recall trace unavailable",
            "error": "The trace could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _id(value):
    try:
        return canonical_id(value) if value else None
    except (TypeError, ValueError):
        return None


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def recall_trace(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        viewable = stock.viewable_location_ids(user)
        if not viewable and not stock.allowed_at_root(user, "view_stock"):
            return _deny(request, user)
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
        item_options, ambiguous_items, ambiguous_item_labels = choice_options(
            [ItemChoice(str(item.pk), item) for item in items]
        )
        variant_options, ambiguous_variants, ambiguous_variant_labels = choice_options(
            [ItemChoice(str(variant.pk), variant.item, variant) for variant in variants]
        )
        item_labels = dict(item_options)
        variant_labels = dict(variant_options)
        selected_item = _id(request.GET.get("item_id"))
        selected_variant = _id(request.GET.get("variant_id"))
        if selected_item is not None:
            key = str(selected_item)
            if key in ambiguous_item_labels:
                item_labels[key] = f"{ambiguous_item_labels[key]} (current filter; ambiguous label)"
            elif key not in item_labels:
                selected_item = None
        if selected_variant is not None:
            key = str(selected_variant)
            if key in ambiguous_variant_labels:
                variant_labels[key] = (
                    f"{ambiguous_variant_labels[key]} (current filter; ambiguous label)"
                )
            elif key not in variant_labels:
                selected_variant = None
        items = [item for item in items if str(item.pk) in item_labels]
        variants = [variant for variant in variants if str(variant.pk) in variant_labels]
        for item in items:
            item.choice_label = item_labels[str(item.pk)]
        for variant in variants:
            variant.choice_label = variant_labels[str(variant.pk)]
        lot = request.GET.get("lot", "")
        expiry = request.GET.get("expiry") or None
        events, more = [], False
        searched = "item_id" in request.GET
        if searched and selected_item is not None:
            events, more = recall.trace(
                user,
                item_id=selected_item,
                variant_id=selected_variant,
                lot=lot,
                expiry=expiry,
            )
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("recall trace unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    return render(
        request,
        "inventory/recall.html",
        {
            "title": "Recall trace",
            "items": items,
            "variants": variants,
            "ambiguous_choices": ambiguous_items or ambiguous_variants,
            "selected_item": selected_item,
            "selected_variant": selected_variant,
            "lot": lot,
            "expiry": expiry or "",
            "searched": searched,
            "events": events,
            "more": more,
        },
    )
