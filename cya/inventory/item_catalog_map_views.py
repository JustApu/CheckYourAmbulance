"""The page mapping one inspection item to equivalent catalog items (SPEC 10.16 INT-1, INT-2;
issue #610).

The route is marked BOTH: without Inventory and Ambulance checks it answers 404, as an unknown
page does (ModuleMiddleware, and require_module here as well). Opening it needs the policy action
(the Administrator role) and catalog management at the agency root (IAZ-2); a refusal is audited
(section 3.4). Every change goes through cya.inventory.item_catalog_map, which checks both again
under the agency lock.
"""

import logging
import uuid

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandRefused
from cya.inventory import item_catalog_map as mapping
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.item_labels import ItemChoice, item_label, safe_choice_options
from cya.inventory.models import CatalogItem, CatalogVariant
from cya.routing.modules import BOTH, require_module
from cya.vehicle_checks.facade import inspection_item_contexts

logger = logging.getLogger(__name__)
DENIAL = "MAP_INSPECTION_ITEM_CATALOG_ITEMS"
CHOICE_LIMIT = 500
SAVED = {"map": "Catalog item mapped.", "unmap": "Mapping removed."}
REFUSALS = {
    "ITEM_NOT_FOUND": "That inspection item was not found.",
    "CATALOG_ITEM_NOT_FOUND": "That catalog item was not found.",
    "VARIANT_NOT_FOUND": "That variant was not found on the chosen catalog item.",
    "NOT_STOCKED": (
        "Only a consumable inventory item can be mapped: returnable stock and individually "
        "tracked property cannot restock a vehicle."
    ),
    "ITEM_INACTIVE": "That catalog item is inactive, so it cannot be mapped.",
    "VARIANT_INACTIVE": "That variant is inactive, so it cannot be mapped.",
    "ALREADY_MAPPED": "The item is already mapped to that catalog item or variant.",
    "NOT_MAPPED": "The item is not mapped to that catalog item or variant. Reload the page.",
    "STALE": "Someone else changed this mapping. Reload the page and try again.",
    "INVALID_REVISION": "The request was not valid. Reload the page and try again.",
}


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), DENIAL)


def _unavailable(request, item=None):
    return render(
        request,
        "inventory/item_catalog_map.html",
        {
            "title": "Catalog items unavailable",
            "item": item,
            "error": "The catalog mapping could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _expected(post):
    value = post.get("expected_revision", "")
    if value == "":
        return None
    try:
        return int(value)
    except ValueError:
        raise CommandRefused("INVALID_REVISION") from None


def _command(request, user, item):
    action = request.POST.get("action", "")
    if action not in SAVED:
        raise CommandRefused("INVALID_OPERATION_ID")
    context = _context(user, _operation_id(request))
    command = mapping.map_item if action == "map" else mapping.unmap_item
    arguments = {
        "inspection_item_id": str(item.pk),
        "catalog_item_id": request.POST.get("catalog_item_id", ""),
        "variant_id": request.POST.get("variant_id") or None,
        "expected_revision": _expected(request.POST),
    }
    return action, lambda: command(**arguments, **context)


def _choices(organization_id):
    """Consumable catalog items and their variants, the targets a mapping may name (CAT-3)."""
    items = list(
        CatalogItem.objects.filter(
            organization_id=organization_id,
            active=True,
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
        ).order_by("name", "internal_id", "id")[:CHOICE_LIMIT]
    )
    variants = {}
    for variant in (
        CatalogVariant.objects.filter(organization_id=organization_id, active=True, item__in=items)
        .select_related("item")
        .order_by("internal_id", "id")
    ):
        variants.setdefault(variant.item_id, []).append(variant)
    choice_rows = []
    for row in items:
        row.variant_list = variants.get(row.pk, [])
        choice_rows.append(ItemChoice(str(row.pk), row))
        choice_rows.extend(
            ItemChoice(f"{row.pk}:{variant.pk}", row, variant) for variant in row.variant_list
        )
    labels, ambiguous = safe_choice_options(choice_rows)
    item_labels = {key: label for key, label in labels if ":" not in key}
    variant_labels = {key.split(":", 1)[1]: label for key, label in labels if ":" in key}
    for row in items:
        row.choice_label = item_labels.get(str(row.pk), "")
        row.variant_options = [
            (str(variant.pk), variant_labels[str(variant.pk)])
            for variant in row.variant_list
            if str(variant.pk) in variant_labels
        ]
    return items, ambiguous


def _variant_label(variant):
    return item_label(variant)


@never_cache
@require_module(BOTH)
@require_http_methods(["GET", "POST"])
def item_catalog_map(request, item_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not mapping.may_map(user):
            return _deny(request, user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("catalog mapping access unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    org = str(user.organization_id)
    try:
        item_id = str(uuid.UUID(item_id))
        item = inspection_item_contexts(org, [item_id]).get(item_id)
    except ValueError:
        item = None
    except DatabaseError:
        logger.error("catalog mapping item unavailable")
        return _unavailable(request)
    if item is None:
        raise Http404("no such item")
    here = reverse("inspection-item-catalog-map", args=[item.pk])
    error = status = None
    if request.method == "POST":
        try:
            action, command = _command(request, user, item)
        except CommandRefused as refused:
            error, status = (
                REFUSALS.get(
                    refused.reason_code, "The request was not valid. Reload the page and try again."
                ),
                (409 if refused.reason_code in REFUSALS else 400),
            )
        else:
            error, status, _result = _run(request, user, command, REFUSALS)
            if status == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
            if error is None:
                # A literal, not the posted value.
                return HttpResponseRedirect(f"{here}?saved={'map' if action == 'map' else 'unmap'}")
    try:
        mappings = mapping.current_mappings(org, item.pk)
        changes = mapping.history(org, item.pk)
        choices, ambiguous_choices = _choices(org)
    except DatabaseError:
        logger.error("catalog mapping unavailable")
        return _unavailable(request, item)
    for change in changes:
        change.variant_label = (
            _variant_label(change.catalog_variant) if change.catalog_variant else None
        )
    rows = [
        {
            "mapping": current,
            "variant_label": (
                _variant_label(current.catalog_variant) if current.catalog_variant else None
            ),
        }
        for current in mappings
    ]
    return render(
        request,
        "inventory/item_catalog_map.html",
        {
            "title": f"Catalog items: {item.label}",
            "item": item,
            "mappings": rows,
            "history": changes,
            "choices": choices,
            "ambiguous_choices": ambiguous_choices,
            "choice_limit": CHOICE_LIMIT,
            "saved": SAVED.get(request.GET.get("saved", "")),
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )
