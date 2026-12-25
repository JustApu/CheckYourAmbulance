"""Administration pages for an item's alternate names (SPEC 15.4.0 §4.9 LOC-3, §3.3; issue #203).

An Administrator finds an organization-wide item, then adds or removes the other names crews
may search for it by, such as "BVM". Each change is the audited ITEM_ALIAS_CHANGE command in
cya.checklists.aliases, which decides who may act; hiding the pages is a convenience only.
"""

import logging

from django.apps import apps
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from cya.checklists import aliases
from cya.checklists.models import MAX_ALIAS, MAX_ALIASES_PER_ITEM, Item
from cya.core.audit_commands import CommandDenied, OperationConflict
from cya.kits import admin_pages
from cya.kits.views import UNAVAILABLE, _context_ids

logger = logging.getLogger(__name__)


def _catalog_map_link(user):
    """Whether to link the item's catalog mapping page: only while the agency has both modules
    and the user may map (SPEC 10.16 INT-1, INT-2; issue #610). The page checks again."""
    from cya.routing.modules import BOTH, module_is_subscribed

    # The app is missing only in a test install without Inventory (issue #720).
    if not apps.is_installed("cya.inventory") or not module_is_subscribed(BOTH):
        return False
    from cya.inventory.facade import may_map_items

    try:
        return may_map_items(user)
    except Exception as error:  # noqa: BLE001 - a link only; the page reports its own failure
        logger.error("catalog mapping link unavailable (%s)", type(error).__name__)
        return False


DENIAL = "MANAGE_ITEM_ALTERNATE_NAMES"
LIST_LIMIT = 200
MAX_QUERY = 100
SAVED = {"ADD": "Alternate name added.", "REMOVE": "Alternate name removed."}
MESSAGES = {
    "INVALID_NAME": f"Enter an alternate name of 1 to {MAX_ALIAS} characters.",
    "SAME_AS_ITEM_NAME": "That is the item's own name. Enter a different name.",
    "DUPLICATE_NAME": "The item already has that alternate name.",
    "TOO_MANY_NAMES": f"An item can have at most {MAX_ALIASES_PER_ITEM} alternate names. "
    "Remove one first.",
    "UNKNOWN_NAME": "The item no longer has that alternate name. Reload the page.",
}


@never_cache
@require_GET
def item_list(request):
    allowed, refused = admin_pages.allowed(request, aliases.ALIAS_ACTION, DENIAL)
    if refused:
        return refused
    user, _roles = allowed
    org = str(user.organization_id)
    query = " ".join(request.GET.get("q", "").split())[:MAX_QUERY]
    items = Item.objects.filter(organization_id=org)
    if query:
        items = items.filter(label__icontains=query)
    total = items.count()
    found = list(
        items.order_by("-active", "label", "id").values("id", "label", "active")[:LIST_LIMIT]
    )
    names = aliases.names_in_force(org, [row["id"] for row in found])
    for row in found:
        row["names"] = names.get(str(row["id"]), [])
    context = {
        "title": "Item alternate names",
        "query": query,
        "items": found,
        "total": total,
        "list_limit": LIST_LIMIT,
        "searched": "q" in request.GET,
    }
    return render(request, "kits/item_alias_list.html", context)


@never_cache
@require_http_methods(["GET", "POST"])
def item_names(request, item_id):
    allowed, refused = admin_pages.allowed(request, aliases.ALIAS_ACTION, DENIAL)
    if refused:
        return refused
    user, _roles = allowed
    org = str(user.organization_id)
    item = Item.objects.filter(organization_id=org, pk=item_id).first()
    if item is None:
        raise Http404("no such item")
    here = reverse("item-alternate-name-detail", args=[item.pk])

    def page(status=200, errors=None, saved=None, entered=""):
        context = {
            "title": f"Alternate names: {item.label}",
            "item": item,
            "names": aliases.names_in_force(org, [item.pk]).get(str(item.pk), []),
            "history": aliases.history(org, item.pk),
            "max_names": MAX_ALIASES_PER_ITEM,
            "max_length": MAX_ALIAS,
            "operation_id": admin_pages.new_operation_id(),
            "errors": errors or [],
            "saved": saved,
            "entered": entered,
            "catalog_map_link": _catalog_map_link(user),
        }
        return render(request, "kits/item_alias_detail.html", context, status=status)

    if request.method == "GET":
        return page(saved=SAVED.get(request.GET.get("saved", "")))
    operation_id = admin_pages.operation_id_from(request)
    action = request.POST.get("action", "")
    name = request.POST.get("name", "")
    if operation_id is None or action not in SAVED:
        return page(400, ["The form could not be read; reload the page and try again."])
    try:
        result = aliases.change_item_alias(
            item_id=str(item.pk),
            name=name,
            action=action,
            **{**_context_ids(user), "operation_id": operation_id},
        )
    except aliases.AliasError as error:
        message = MESSAGES.get(error.code, "The change could not be made.")
        return page(error.status, [message], entered=name if action == "ADD" else "")
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except OperationConflict:
        return page(409, ["This form was already used; try again."])
    except UNAVAILABLE as error:
        logger.error("item alternate names unavailable (%s)", type(error).__name__)
        return page(503, ["The change could not be completed; nothing was changed. Try again."])
    if result.operation_reused:
        # The same form id already made a different change: nothing was applied now.
        return page(409, [admin_pages.REUSED])
    # A literal, not the posted value (action is already ADD or REMOVE; CodeQL alert 14).
    saved = "ADD" if action == "ADD" else "REMOVE"
    return HttpResponseRedirect(f"{here}?saved={saved}")
