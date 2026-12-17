"""Scan and label pages (SPEC 10.6 CAT-9, VW-4; issue #583).

The scan page reads a code from a camera (where the browser can), a keyboard-emulating scanner
or typing, and says what it identifies; it needs catalog access or a location permission
(IAZ-1), and shows only what the user may see (IAZ-5). The label page issues and prints label
codes; issuing is an audited command that checks its own permission (cya.inventory.scanning).
A refused page is audited (section 3.4).
"""

import logging
import uuid

from django.db import DatabaseError
from django.shortcuts import render
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandRefused
from cya.inventory import scanning
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    ScanLabel,
    StorageLocation,
    UnitConversion,
)
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
SCAN_ERRORS = {
    "INVALID_CODE": "Nothing readable was entered. Scan or type a code of up to 512 characters.",
    "INVALID_GS1": (
        "The code looks like a GS1 barcode but could not be read: an application identifier, "
        "the GTIN check digit or the date is not valid. Nothing was looked up."
    ),
    "AMBIGUOUS_CODE": (
        "That code is assigned to more than one record, so it was not used. Ask someone with "
        "catalog access to retire one of the barcodes."
    ),
}
KIND_LABELS = {
    "ITEM": "Catalog item",
    "VARIANT": "Variant",
    "PACKAGING": "Packaging unit",
    "LOCATION": "Storage location",
    "STOCK_GROUP": "Stock group",
}
SOURCE_LABELS = {
    "LABEL": "a CheckYour label",
    "GS1": "a GS1 barcode",
    "BARCODE": "a barcode assigned in the catalog",
}
LABEL_REFUSALS = {
    "LABEL_EXISTS": "This already has a label.",
    "LABEL_CODE_COLLISION": "A new code could not be made just now. Try again.",
    "CATALOG_ITEM_NOT_FOUND": "That catalog item was not found.",
    "CATALOG_VARIANT_NOT_FOUND": "That variant was not found.",
    "UNIT_NOT_FOUND": "That packaging unit was not found.",
    "LOCATION_NOT_FOUND": "That storage location was not found.",
    "ITEM_NOT_STOCKED": "Only an inventory (stocked) item is held as stock.",
    "ITEM_IS_ASSET": "An individually tracked item is labeled as an asset, not as stock.",
    "VARIANT_REQUIRED": "This item is stocked as its variants. Choose the variant.",
    "LOT_NOT_TRACKED": "This item does not track lot numbers. Leave the lot blank.",
    "EXPIRY_NOT_TRACKED": "This item does not track expiration dates. Leave the date blank.",
    "LOT_REQUIRED": "This item requires a lot number. Enter the lot.",
    "EXPIRY_REQUIRED": "This item requires an expiration date. Enter the date.",
    "INVALID_LOT": "Enter a lot of up to 100 characters, or leave it blank.",
    "INVALID_EXPIRY": "Enter the expiration date as a date, or leave it blank.",
    "INVALID_LABEL": "The request was not valid. Reload the page and try again.",
}


class _Unavailable(Exception):
    pass


def _viewer(user):
    try:
        return scanning.Viewer(user)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("scan access unavailable (%s)", type(error).__name__)
        raise _Unavailable from error


def _deny(request, user, action):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), action)


def _unavailable(request, template):
    return render(
        request,
        template,
        {
            "title": "Scanning unavailable",
            "error": "This page could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _location_name(location):
    """The location's path of names, top level first (STO-1)."""
    names, current, seen = [], location, set()
    while current is not None and current.pk not in seen:
        seen.add(current.pk)
        names.append(current.name)
        current = current.parent
    return " › ".join(reversed(names))


def describe(result):
    """Plain facts about a scan result for the page; never markup."""
    facts = []
    if result.item is not None:
        facts.append(("Item", f"{result.item.name} ({result.item.internal_id})"))
        if not result.item.active:
            facts.append(("Item status", "Inactive: it cannot be received or issued"))
    if result.variant is not None:
        attributes = "; ".join(f"{k}: {v}" for k, v in result.variant.attributes.items())
        facts.append(("Variant", f"{result.variant.internal_id} ({attributes})"))
        if not result.variant.active:
            facts.append(("Variant status", "Inactive"))
    if result.unit_conversion is not None:
        unit = result.unit_conversion
        facts.append(("Packaging unit", f"{unit.unit} = {unit.base_quantity} {unit.base_unit}"))
        if unit.state != "ACTIVE":
            facts.append(("Unit status", "Retired: later transactions use another unit"))
    if result.location is not None:
        facts.append(("Location", _location_name(result.location)))
        if result.location.state != "ACTIVE":
            facts.append(("Location status", "Retired"))
    if getattr(result, "gtin", None):
        facts.append(("GTIN", result.gtin))
    if result.lot:
        facts.append(("Lot", result.lot))
    if result.expiry:
        facts.append(("Expires", result.expiry.isoformat()))
    if getattr(result, "incomplete", False):
        facts.append(
            (
                "Not read",
                "This scanner sent the code without GS1 separators, so the lot and anything "
                "after it could not be read reliably. Enter the lot by hand.",
            )
        )
    return facts


def _shown_code(value):
    """The scanned code as text: a GS1 separator is shown as ⟨GS⟩."""
    return value.replace(scanning.GS, "⟨GS⟩")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "POST"])
def scan(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        viewer = _viewer(user)
        if not viewer.may_scan():
            return _deny(request, user, "SCAN_INVENTORY_CODE")
    except _Unavailable:
        return _unavailable(request, "inventory/scan.html")
    context = {"title": "Scan a code", "can_use_catalog": viewer.catalog}
    status = 200
    if request.method == "POST":
        raw = request.POST.get("code", "")
        context["code"] = _shown_code(raw.strip())
        try:
            result = scanning.resolve(user, raw)
        except scanning.ScanError as error:
            context["error"] = SCAN_ERRORS[error.reason_code]
            status = 400 if error.reason_code != "AMBIGUOUS_CODE" else 409
        except (DatabaseError, AuthorizationUnavailable):
            logger.error("scan lookup unavailable")
            return _unavailable(request, "inventory/scan.html")
        else:
            if result is None:
                # CAT-9: an unknown code is reported, never guessed.
                context["unknown"] = True
            else:
                context.update(
                    result=result,
                    kind_label=KIND_LABELS[result.kind],
                    source_label=SOURCE_LABELS[result.source],
                    facts=describe(result),
                )
    return render(request, "inventory/scan.html", context, status=status)


# Labels -------------------------------------------------------------------------------------


def _uuid(value):
    if not value:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return False


def _target(params):
    """The label target named by query or form fields; False when an id is malformed."""
    target = {
        "item_id": _uuid(params.get("item")),
        "variant_id": _uuid(params.get("variant")),
        "unit_conversion_id": _uuid(params.get("unit")),
        "location_id": _uuid(params.get("location")),
    }
    if False in target.values():
        return None
    return target


def _locations(viewer, permission):
    """Active places a label can go on; a two-stage transfer's in-transit location is no place
    (MOV-8)."""
    rows = list(
        StorageLocation.objects.filter(organization_id=viewer.organization_id, state="ACTIVE")
        .exclude(kind="IN_TRANSIT")
        .select_related("parent")
        .order_by("name", "id")
    )
    return sorted(
        ((row.pk, _location_name(row)) for row in rows if viewer.allowed(permission, row.pk)),
        key=lambda pair: pair[1].casefold(),
    )


def _stock_item(org_id, internal_id):
    """The item or variant an internal id names (CAT-1, CAT-2); (None, None) if none does."""
    internal_id = (internal_id or "").strip()
    variant = (
        CatalogVariant.objects.filter(organization_id=org_id, internal_id=internal_id)
        .select_related("item")
        .first()
    )
    if variant is not None:
        return variant.item, variant
    item = CatalogItem.objects.filter(organization_id=org_id, internal_id=internal_id).first()
    return item, None


def _label_view(label):
    return {
        "label": label,
        "kind_label": KIND_LABELS[label.kind],
        "barcode": mark_safe(scanning.code128_svg(label.code)),  # noqa: S308 (built here, no input)
        "facts": describe(label),
    }


def _may_issue(viewer, kind, location_id):
    if kind in scanning.CATALOG_KINDS:
        return viewer.catalog
    if kind == "LOCATION":
        return viewer.allowed("manage_storage", location_id)
    return viewer.allowed("view_stock", location_id)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "POST"])
def labels(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        viewer = _viewer(user)
        may_label = viewer.catalog or viewer.anywhere(("manage_storage", "view_stock"))
        if not may_label:
            return _deny(request, user, "PRINT_INVENTORY_LABEL")
    except _Unavailable:
        return _unavailable(request, "inventory/labels.html")
    params = request.POST if request.method == "POST" else request.GET
    kind = params.get("kind", "")
    org_id = user.organization_id
    context = {"title": "Labels", "operation_id": str(uuid.uuid4())}
    status = 200
    target = _target(params)
    if kind == "STOCK_GROUP" and target is not None and params.get("internal_id"):
        item, variant = _stock_item(org_id, params.get("internal_id"))
        if item is None:
            context["error"] = "No catalog item or variant has that internal ID."
            status = 409
            kind = ""
        else:
            target["item_id"] = str(item.pk)
            target["variant_id"] = str(variant.pk) if variant else None
    if (kind and kind not in scanning.SCAN_KINDS) or target is None:
        context["error"] = "The request was not valid. Reload the page and try again."
        return render(request, "inventory/labels.html", context, status=400)
    if kind:
        location_id = target["location_id"]
        try:
            if not _may_issue(viewer, kind, location_id):
                return _deny(request, user, "PRINT_INVENTORY_LABEL")
            extra = {}
            if kind == "STOCK_GROUP":
                extra = {
                    "lot": params.get("lot", ""),
                    "expiry": params.get("expiry", "") or None,
                }
            if request.method == "POST":
                try:
                    operation_id = _operation_id(request)
                except CommandRefused:
                    operation_id = None
                if operation_id is None:
                    context["error"] = "The request was not valid. Reload the page and try again."
                    status = 400
                else:
                    error, refused_status, _result = _run(
                        request,
                        user,
                        lambda: scanning.issue_label(
                            kind=kind, **target, **extra, **_context(user, operation_id)
                        ),
                        LABEL_REFUSALS,
                    )
                    if error == "denied":
                        return _deny(request, user, "PRINT_INVENTORY_LABEL")
                    if error and error != LABEL_REFUSALS["LABEL_EXISTS"]:
                        context["error"] = error
                        status = refused_status
                    else:
                        # Issued now, or already: either way the label is shown below.
                        status = 200
            lookup = dict(target)
            if kind == "STOCK_GROUP":
                lookup["lot"] = scanning.clean_lot(extra["lot"])
                lookup["expiry"] = scanning.clean_expiry(extra["expiry"])
            label = scanning.existing_label(org_id, kind, **lookup)
        except (CommandRefused, ValueError):
            label = None
        except (DatabaseError, AuthorizationUnavailable):
            logger.error("label page unavailable")
            return _unavailable(request, "inventory/labels.html")
        context.update(kind=kind, kind_label=KIND_LABELS[kind], target=target, extra=extra)
        if label is not None:
            context.update(_label_view(label))
        else:
            context["describe_target"] = _describe_target(org_id, kind, target, extra)
    try:
        context["storage_locations"] = _locations(viewer, "manage_storage")
        context["stock_locations"] = _locations(viewer, "view_stock")
    except (DatabaseError, AuthorizationUnavailable):
        logger.error("label page unavailable")
        return _unavailable(request, "inventory/labels.html")
    return render(request, "inventory/labels.html", context, status=status)


def _describe_target(org_id, kind, target, extra):
    """What a label not yet issued would name, for the page."""
    item = variant = unit = location = None
    if target.get("item_id"):
        item = CatalogItem.objects.filter(organization_id=org_id, pk=target["item_id"]).first()
    if target.get("variant_id"):
        variant = CatalogVariant.objects.filter(
            organization_id=org_id, pk=target["variant_id"]
        ).first()
    if target.get("unit_conversion_id"):
        unit = UnitConversion.objects.filter(
            organization_id=org_id, pk=target["unit_conversion_id"]
        ).first()
    if target.get("location_id"):
        location = StorageLocation.objects.filter(
            organization_id=org_id, pk=target["location_id"]
        ).first()
    try:
        expiry = scanning.clean_expiry(extra.get("expiry"))
    except CommandRefused:
        expiry = None
    return describe(
        scanning.ScanResult(
            kind=kind,
            source="LABEL",
            code="",
            item=item,
            variant=variant,
            unit_conversion=unit,
            location=location,
            lot=(extra.get("lot") or "").strip(),
            expiry=expiry,
        )
    )


def label_codes(organization_id, **filters):
    """Issued labels of a record, for the catalog page."""
    return list(ScanLabel.objects.filter(organization_id=organization_id, **filters))
