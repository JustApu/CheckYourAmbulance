"""Catalog pages (SPEC 10.6 CAT-1 to CAT-7; issues #580 and #581).

Both pages need the agency-wide catalog grant (IAZ-2); a refusal is audited (section 3.4).
Writes go through cya.inventory.catalog, which checks the grant again under its own lock.
"""

import logging
import re
import uuid

from django.db import DatabaseError
from django.db.models import Q
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.fields import new_id
from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import (
    CommandDenied,
    CommandRefused,
    OperationConflict,
    OutcomeUnknown,
    RetryLater,
)
from cya.core.audit_transactions import AuditPersistenceFailure
from cya.inventory import catalog, suppliers, units
from cya.inventory.access import effective_access
from cya.inventory.models import (
    CatalogBarcode,
    CatalogEvent,
    CatalogItem,
    CatalogSupplierItem,
    Supplier,
    SupplierQuote,
    UnitConversion,
)
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
PAGE_SIZE = 100
HISTORY_SIZE = 50
MAX_HISTORY_OFFSET = 1000000
SNAPSHOT_LABELS = {
    "internal_id": "Internal ID",
    "base_unit": "Base unit",
    "alternate_names": "Alternate names",
    "tracking_mode": "Tracking",
    "lot_policy": "Lot numbers",
    "expiry_policy": "Expiration dates",
    "expiry_warning_days": "Expiration warnings (days)",
    "variant_id": "Variant ID",
    "supplier_item_id": "Supplier item ID",
    "supplier_id": "Supplier ID",
    "supplier_type": "Type",
    "account_number": "Account number",
    "unit_conversion_id": "Packaging unit ID",
    "base_quantity": "Base units in one",
}
KIND_LABELS = {"INVENTORY": "Inventory (stocked)", "NON_STOCK": "Non-stock", "SERVICE": "Service"}
TRACKING_LABELS = {
    "CONSUMABLE": "Consumable",
    "RETURNABLE": "Returnable quantity",
    "INDIVIDUAL": "Individually tracked",
}
POLICY_LABELS = {"NOT_TRACKED": "Not tracked", "OPTIONAL": "Optional", "REQUIRED": "Required"}
EVENT_LABELS = {
    "ITEM_CREATED": "Item created",
    "ITEM_UPDATED": "Item changed",
    "ITEM_DEACTIVATED": "Item made inactive",
    "ITEM_REACTIVATED": "Item made active",
    "VARIANT_CREATED": "Variant added",
    "VARIANT_UPDATED": "Variant changed",
    "VARIANT_DEACTIVATED": "Variant made inactive",
    "VARIANT_REACTIVATED": "Variant made active",
    "BARCODE_ADDED": "Barcode added",
    "BARCODE_RETIRED": "Barcode retired",
    "SOURCE_ADDED": "Supplier added to the item",
    "SOURCE_UPDATED": "Supplier item code changed",
    "SOURCE_DEACTIVATED": "Supplier no longer used for the item",
    "SOURCE_REACTIVATED": "Supplier used for the item again",
    "UNIT_ADDED": "Packaging unit added",
    "UNIT_RETIRED": "Packaging unit retired",
}
REFUSALS = {
    "SUPPLIER_NOT_FOUND": "That supplier was not found.",
    "SUPPLIER_INACTIVE": "That supplier is inactive. Make it active on the supplier page first.",
    "SUPPLIER_ITEM_EXISTS": "That supplier is already listed for this item or variant.",
    "SUPPLIER_ITEM_NOT_FOUND": "That supplier is not listed for this item.",
    "INVALID_SUPPLIER_ITEM_CODE": "Enter a supplier item code of up to 100 characters.",
    "INVALID_PRICE": "Enter a price of zero or more, with up to 4 decimal places.",
    "INVALID_QUOTE_DATE": "Enter the date of the quote.",
    "QUOTE_DATE_IN_FUTURE": "The date of the quote cannot be in the future.",
    "INTERNAL_ID_EXISTS": "That internal ID is already used by another item or variant.",
    "INVALID_INTERNAL_ID": "Enter an internal ID of up to 64 characters, without spaces.",
    "INVALID_CATALOG_NAME": "Enter a name of up to 200 characters.",
    "INVALID_BASE_UNIT": "Enter a base unit of up to 40 characters, such as each or box.",
    "INVALID_CATALOG_KIND": "Choose whether the item is stocked, non-stock or a service.",
    "INVALID_TRACKING_MODE": "Choose a tracking mode for a stocked item.",
    "INVALID_POLICY": "Choose a lot and an expiry policy.",
    "INVALID_WARNING_DAYS": (
        "Enter up to 5 different whole numbers of days from 1 to 365 for the item's own "
        "expiration warnings, for example 90, 30, 7."
    ),
    "SETTINGS_NEED_INVENTORY_KIND": (
        "Tracking mode and lot and expiry policies apply only to stocked items."
    ),
    "VARIANT_OVERRIDES_NEED_INVENTORY_KIND": (
        "Variant lot and expiry policies apply only to stocked items."
    ),
    "INVALID_CATEGORY": "Enter a category of up to 100 characters.",
    "INVALID_DESCRIPTION": "Enter a description of up to 2,000 characters.",
    "INVALID_NOTES": "Enter notes of up to 2,000 characters.",
    "INVALID_ALTERNATE_NAMES": "Enter up to 20 alternate names, one per line.",
    "INVALID_VARIANT_ATTRIBUTES": (
        "Enter one to 10 attributes, one per line, as a name and a value: Size: M."
    ),
    "VARIANT_ATTRIBUTES_EXIST": "Another variant of this item already has those attributes.",
    "INVALID_BARCODE": "Enter a barcode of up to 128 printable characters, without spaces.",
    "BARCODE_ASSIGNED": (
        "That barcode, or the same GTIN written with more or fewer leading zeros, is already "
        "assigned to an active item or variant."
    ),
    "BARCODE_RESERVED": (
        "That code has the form of a CheckYour label code (CYA and eight letters or digits). "
        "Use the label instead."
    ),
    "BARCODE_NOT_FOUND": "That barcode was not found on this item.",
    "STALE_REVISION": "Someone else changed this record. Reload the page and try again.",
    "NO_CHANGE": "Nothing was changed.",
    "ITEM_IN_OPEN_COUNT": (
        "An open count session counts this item. Finish or cancel it before adding such an "
        "item, changing the item's category, kind or tracking, or adding a variant."
    ),
    "ITEM_HAS_POSTED_TRANSACTIONS": "The item has posted stock transactions, so that cannot change.",
    "CATALOG_ITEM_NOT_FOUND": "That catalog item was not found.",
    "CATALOG_VARIANT_NOT_FOUND": "That variant was not found on this item.",
    "INVALID_UNIT": "Enter a packaging unit name of up to 40 characters, such as box or case.",
    "INVALID_CONVERSION": "Enter how many base units one packaging unit holds: 1 to 1,000,000.",
    "UNIT_IS_BASE_UNIT": "That is the item's base unit. Choose another packaging unit name.",
    "UNIT_EXISTS": "That packaging unit already exists for this item or variant.",
    "UNIT_NOT_FOUND": "That packaging unit was not found on this item.",
    "UNIT_NOT_AVAILABLE": (
        "That packaging unit is retired or does not apply to the chosen item or variant."
    ),
    "UNIT_REPLACES_BARCODED_UNIT": (
        "Barcodes of this variant name the item's unit of that name. Retire them first."
    ),
    "BASE_UNIT_HAS_PACKAGING_UNITS": (
        "The base unit cannot change while the item has packaging units. Retire them first."
    ),
}


class _Unavailable(Exception):
    pass


def _allowed(user):
    try:
        return effective_access(user=user, permission="catalog").allowed
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("catalog access unavailable (%s)", type(error).__name__)
        raise _Unavailable from error


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), "MANAGE_INVENTORY_CATALOG")


def _unavailable(request):
    return render(
        request,
        "inventory/catalog.html",
        {
            "title": "Catalog unavailable",
            "error": "The catalog could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _context(user, operation_id):
    return {
        "organization_id": str(user.organization_id),
        "actor_id": str(user.pk),
        "operation_id": operation_id,
        "correlation_id": str(uuid.uuid4()),
        "request_attempt_id": str(new_id()),
    }


def _operation_id(request):
    value = request.POST.get("operation_id", "")
    try:
        if uuid.UUID(value).version != 4:
            raise ValueError
    except ValueError:
        raise CommandRefused("INVALID_OPERATION_ID") from None
    return value


def _lines(value):
    return [line.strip() for line in str(value or "").splitlines() if line.strip()]


def _item_form(post):
    values = {
        field: post.get(field, "")
        for field in (
            "internal_id",
            "name",
            "base_unit",
            "description",
            "category",
            "notes",
            "kind",
        )
    }
    values["alternate_names"] = _lines(post.get("alternate_names"))
    if values["kind"] == "INVENTORY":
        for field in ("tracking_mode", "lot_policy", "expiry_policy"):
            values[field] = post.get(field, "")
        values["expiry_warning_days"] = _warning_days(post)
    return values


def _warning_context(item):
    """The item's own warning intervals and Inventory's, as text for the page (EXW-1, EXW-4)."""
    from cya.core.expiry_warnings import INVENTORY, effective_days

    own = item.expiry_warning_days
    try:
        inventory_days = effective_days(str(item.organization_id), INVENTORY)
    except DatabaseError:
        inventory_days = None
    return {
        "item_warning_days": ", ".join(str(n) for n in own or []),
        "item_uses_inventory_warnings": own is None,
        "inventory_warning_days": (
            None if inventory_days is None else ", ".join(str(n) for n in inventory_days)
        ),
    }


def _warning_days(post):
    """The item's own warning intervals (EXW-1), or None to use Inventory's."""
    if post.get("warning_source", "inventory") != "own":
        return None
    parts = [part for part in re.split(r"[,\s]+", post.get("warning_days", "").strip()) if part]
    if not all(re.fullmatch(r"[0-9]{1,3}", part) for part in parts):
        raise CommandRefused("INVALID_WARNING_DAYS")
    return [int(part) for part in parts]


def _variant_form(post):
    attributes = {}
    for line in _lines(post.get("attributes")):
        name, separator, value = line.partition(":")
        if not separator:
            raise CommandRefused("INVALID_VARIANT_ATTRIBUTES")
        if name.strip() in attributes:
            raise CommandRefused("INVALID_VARIANT_ATTRIBUTES")
        attributes[name.strip()] = value.strip()
    return {
        "internal_id": post.get("internal_id", ""),
        "attributes": attributes,
        "lot_policy": post.get("lot_policy") or None,
        "expiry_policy": post.get("expiry_policy") or None,
        "notes": post.get("notes", ""),
    }


def _revision(post, name="revision"):
    try:
        return int(post.get(name, ""))
    except ValueError:
        raise CommandRefused("INVALID_REVISION") from None


def _run(request, user, command, refusals=None):
    """Run one command; return (error message, status, result); the error is None on success."""
    try:
        result = command()
    except CommandRefused as error:
        code = error.reason_code
        if code in {"INVALID_OPERATION_ID", "INVALID_REVISION", "INVALID_ACTIVE_STATE"}:
            return "The request was not valid. Reload the page and try again.", 400, None
        messages = REFUSALS if refusals is None else refusals
        return messages.get(code, "The change was refused. Check the details."), 409, None
    except CommandDenied:
        return "denied", 403, None
    except OperationConflict:
        return (
            "That request was already used for different details. Reload and try again.",
            409,
            None,
        )
    except (
        OutcomeUnknown,
        RetryLater,
        AuditPersistenceFailure,
        AuthorizationUnavailable,
        DatabaseError,
    ):
        logger.error("catalog change unavailable")
        return "The change could not be confirmed. Reload the page before trying again.", 503, None
    except ValueError:
        return "The request was not valid. Reload the page and try again.", 400, None
    if result.operation_reused:
        return "That request was already used. No new change was made.", 409, None
    return None, None, result


def _choices():
    return {
        "kinds": tuple(KIND_LABELS.items()),
        "tracking_modes": tuple(TRACKING_LABELS.items()),
        "policies": tuple(POLICY_LABELS.items()),
    }


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "POST"])
def catalog_list(request):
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
            operation_id = _operation_id(request)
            values = _item_form(request.POST)
        except CommandRefused:
            error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            error, status, result = _run(
                request,
                user,
                lambda: catalog.create_item(values=values, **_context(user, operation_id)),
            )
            if status == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
            if error is None:
                target = reverse("inventory-catalog-item", args=[result.body["item_id"]])
                return HttpResponseRedirect(target + "?saved=1")
    query = request.GET.get("q", "").strip()[:100]
    show_inactive = request.GET.get("inactive") == "1"
    try:
        offset = min(max(0, int(request.GET.get("offset", "0"))), 1000000)
    except ValueError:
        offset = 0
    rows = CatalogItem.objects.filter(organization_id=user.organization_id)
    if not show_inactive:
        rows = rows.filter(active=True)
    if query:
        rows = rows.filter(
            Q(name__icontains=query)
            | Q(internal_id__icontains=query)
            | Q(category__icontains=query)
            | Q(alternate_names__icontains=query)
            | Q(variants__internal_id__icontains=query)
            | (Q(barcodes__active_code=query) if catalog.CODE.match(query) else Q(pk__in=[]))
        ).distinct()
    try:
        items = list(rows.order_by("name", "internal_id", "id")[offset : offset + PAGE_SIZE + 1])
    except DatabaseError:
        logger.error("catalog list unavailable")
        return _unavailable(request)
    more = len(items) > PAGE_SIZE
    return render(
        request,
        "inventory/catalog.html",
        {
            "title": "Catalog",
            "items": items[:PAGE_SIZE],
            "more": more,
            "offset": offset,
            "next_offset": offset + PAGE_SIZE,
            "previous_offset": max(0, offset - PAGE_SIZE),
            "query": query,
            "show_inactive": show_inactive,
            "error": error,
            "form": form,
            "kind_labels": KIND_LABELS,
            "operation_id": str(uuid.uuid4()),
            **_choices(),
        },
        status=status or 200,
    )


def history_offset(request):
    """The requested history page start (``?history=``), clamped; a bad value means the newest."""
    try:
        return min(max(0, int(request.GET.get("history", "0"))), MAX_HISTORY_OFFSET)
    except ValueError:
        return 0


def history_page(rows, offset):
    """One page of history, newest first, and the offsets of the pages around it."""
    page = list(rows[offset : offset + HISTORY_SIZE + 1])
    return page[:HISTORY_SIZE], {
        "history_offset": offset,
        "older_history": offset + HISTORY_SIZE if len(page) > HISTORY_SIZE else None,
        "newer_history": max(0, offset - HISTORY_SIZE) if offset else None,
    }


def _shown(value):
    if value is None or value == "" or value == [] or value == {}:
        return "(none)"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return ", ".join(str(part) for part in value)
    if isinstance(value, dict):
        return "; ".join(f"{name}: {part}" for name, part in value.items())
    return str(value)


def recorded_values(snapshot):
    """The complete record an event stored, as (label, text) pairs for the history (CAT-5)."""
    if not isinstance(snapshot, dict):
        return []
    return [
        (SNAPSHOT_LABELS.get(key, key.replace("_", " ").capitalize()), _shown(value))
        for key, value in snapshot.items()
    ]


def _active(post):
    """The requested active state: exactly "1" or "0"; anything else is a bad request."""
    value = post.get("active")
    if value not in {"0", "1"}:
        raise CommandRefused("INVALID_ACTIVE_STATE")
    return value == "1"


def _item_command(request, user, item):
    action = request.POST.get("action", "")
    operation_id = _operation_id(request)
    context = _context(user, operation_id)
    item_id = str(item.pk)
    post = request.POST
    if action == "update_item":
        values = _item_form(post)
        return lambda: catalog.update_item(
            item_id=item_id, revision=_revision(post), values=values, **context
        )
    if action == "set_item_active":
        active = _active(post)
        return lambda: catalog.set_item_active(
            item_id=item_id, revision=_revision(post), active=active, **context
        )
    if action == "add_variant":
        values = _variant_form(post)
        return lambda: catalog.create_variant(item_id=item_id, values=values, **context)
    if action == "update_variant":
        values = _variant_form(post)
        return lambda: catalog.update_variant(
            item_id=item_id,
            variant_id=post.get("variant_id", ""),
            revision=_revision(post),
            values=values,
            **context,
        )
    if action == "set_variant_active":
        active = _active(post)
        return lambda: catalog.set_variant_active(
            item_id=item_id,
            variant_id=post.get("variant_id", ""),
            revision=_revision(post),
            active=active,
            **context,
        )
    if action == "add_barcode":
        return lambda: catalog.add_barcode(
            item_id=item_id,
            variant_id=post.get("variant_id") or None,
            code=post.get("code", ""),
            unit_conversion_id=post.get("unit_conversion_id") or None,
            **context,
        )
    if action == "add_unit":
        return lambda: units.add_unit(
            item_id=item_id,
            variant_id=post.get("variant_id") or None,
            unit=post.get("unit", ""),
            base_quantity=units.whole_number(post.get("base_quantity")),
            **context,
        )
    if action == "retire_unit":
        return lambda: units.retire_unit(
            item_id=item_id, unit_conversion_id=post.get("unit_conversion_id", ""), **context
        )
    if action == "add_supplier_item":
        return lambda: suppliers.add_supplier_item(
            item_id=item_id,
            supplier_id=post.get("supplier_id", ""),
            variant_id=post.get("variant_id") or None,
            supplier_item_code=post.get("supplier_item_code", ""),
            **context,
        )
    if action == "update_supplier_item":
        return lambda: suppliers.update_supplier_item(
            item_id=item_id,
            supplier_item_id=post.get("supplier_item_id", ""),
            revision=_revision(post),
            supplier_item_code=post.get("supplier_item_code", ""),
            **context,
        )
    if action == "set_supplier_item_active":
        active = _active(post)
        return lambda: suppliers.set_supplier_item_active(
            item_id=item_id,
            supplier_item_id=post.get("supplier_item_id", ""),
            revision=_revision(post),
            active=active,
            **context,
        )
    if action == "add_quoted_price":
        return lambda: suppliers.add_quoted_price(
            item_id=item_id,
            supplier_item_id=post.get("supplier_item_id", ""),
            price=post.get("price", "").strip(),
            quoted_on=post.get("quoted_on", ""),
            **context,
        )
    if action == "retire_barcode":
        return lambda: catalog.retire_barcode(
            item_id=item_id, barcode_id=post.get("barcode_id", ""), **context
        )
    raise CommandRefused("INVALID_OPERATION_ID")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "POST"])
def catalog_item(request, item_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not _allowed(user):
            return _deny(request, user)
    except _Unavailable:
        return _unavailable(request)
    try:
        uuid.UUID(item_id)
        item = CatalogItem.objects.filter(organization_id=user.organization_id, pk=item_id).first()
    except ValueError:
        item = None
    except DatabaseError:
        logger.error("catalog item unavailable")
        return _unavailable(request)
    if item is None:
        raise Http404
    error = status = None
    if request.method == "POST":
        try:
            command = _item_command(request, user, item)
        except CommandRefused as refused:
            error, status = (
                REFUSALS.get(
                    refused.reason_code, "The request was not valid. Reload the page and try again."
                ),
                (409 if refused.reason_code in REFUSALS else 400),
            )
        else:
            error, status, _result = _run(request, user, command)
            if status == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-catalog-item", args=[item.pk]) + "?saved=1"
                )
        item.refresh_from_db()
    try:
        variants = list(item.variants.order_by("internal_id", "id"))
        barcodes = list(
            CatalogBarcode.objects.filter(organization_id=user.organization_id, item=item)
            .select_related("variant", "unit_conversion")
            .order_by("state", "code", "id")
        )
        unit_conversions = list(
            UnitConversion.objects.filter(organization_id=user.organization_id, item=item)
            .select_related("variant")
            .order_by("state", "variant_key", "base_quantity", "unit_key", "id")
        )
        supplier_items = list(
            CatalogSupplierItem.objects.filter(organization_id=user.organization_id, item=item)
            .select_related("supplier", "variant")
            .order_by("-active", "supplier__name", "variant_key", "id")
        )
        supplier_choices = list(
            Supplier.objects.filter(organization_id=user.organization_id, active=True).order_by(
                "name", "id"
            )
        )
        # CAT-8, IAZ-2: quoted prices only with financial view at the agency root.
        can_view_quotes = suppliers.may_at_root(user, "financial_view")
        can_add_quotes = suppliers.may_at_root(user, "financial_manage")
        quotes = {}
        if can_view_quotes:
            for quote in SupplierQuote.objects.filter(
                organization_id=user.organization_id, supplier_item__item=item
            ).order_by("-quoted_on", "-sequence"):
                quotes.setdefault(quote.supplier_item_id, []).append(quote)
        for link in supplier_items:
            link.quote_list = quotes.get(link.pk, [])
        events, history = history_page(
            CatalogEvent.objects.filter(organization_id=user.organization_id, item=item)
            .select_related(
                "actor_user", "variant", "barcode", "supplier_item__supplier", "unit_conversion"
            )
            .order_by("-sequence"),
            history_offset(request),
        )
    except DatabaseError:
        logger.error("catalog item detail unavailable")
        return _unavailable(request)
    for variant in variants:
        variant.settings = catalog.effective_settings(item, variant)
        variant.attribute_lines = "\n".join(
            f"{name}: {value}" for name, value in variant.attributes.items()
        )
    for event in events:
        event.label = EVENT_LABELS.get(event.event_type, event.event_type)
        event.values = recorded_values(event.snapshot)
    return render(
        request,
        "inventory/catalog_item.html",
        {
            "title": item.name,
            "item": item,
            "alternate_name_lines": "\n".join(item.alternate_names),
            **_warning_context(item),
            "variants": variants,
            "barcodes": barcodes,
            "unit_conversions": unit_conversions,
            "active_units": [row for row in unit_conversions if row.state == "ACTIVE"],
            "supplier_items": supplier_items,
            "supplier_choices": supplier_choices,
            "can_view_quotes": can_view_quotes,
            "can_add_quotes": can_add_quotes,
            "events": events,
            **history,
            "error": error,
            "kind_labels": KIND_LABELS,
            "tracking_labels": TRACKING_LABELS,
            "policy_labels": POLICY_LABELS,
            "operation_id": str(uuid.uuid4()),
            **_choices(),
        },
        status=status or 200,
    )
