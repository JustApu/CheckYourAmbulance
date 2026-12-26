"""Receiving pages (SPEC 10.8 MOV-1, 10.7 LED-5, CST-3, IAZ-2, IAZ-5; issue #587).

The list shows the drafts a user may edit and the posted or discarded receipts with a line at a
location where they may view stock. A receipt the user may not see is not found (IAZ-5). Every
change goes through cya.inventory.receiving, which checks the grants again. Costs appear only
where the user has *financial view* at the line's location, and are entered only where they also
have *financial manage* (CST-3); others see no cost and no sign of one (IAZ-2), and the forms send
no cost field for them. With financial view, a known cost also shows who entered it and whether
the line changed since (MOV-1, issue #667). A user with manage stock but without financial manage
may post a draft whose known costs finance entered (option B), from a page that shows no cost. A
refused post says only that the user can't post the receipt. Receivers
never add suppliers here: only catalog managers do (CAT-8, owner decision 2026-12-16). The receipt
type select offers the agency's active types, plus a draft's own type when it was deactivated
since (MOV-1, issue #668). A refused list or new-receipt page is audited (section 3.4); reading
is not.
"""

import logging
import re
import uuid

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.models import User
from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import (
    backdating_entry,
    receipt_types,
    receiving,
    stock,
    stock_context,
    suppliers,
)
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.item_labels import (
    ItemChoice,
    choice_options,
    item_label,
    preserve_ambiguous_draft_choices,
)
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    InventoryReceipt,
    InventoryReceiptEvent,
    InventoryReceiptLine,
    ReceiptType,
    StorageLocation,
    Supplier,
    UnitConversion,
)
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
EMPTY_ROWS = 5
MORE_ROWS = 5
SOURCE_LABELS = {"SUPPLIER": "Supplier", "OTHER": "Other source"}
# Receipt events written before agency receipt types (issue #668) hold the old fixed value.
LEGACY_TYPE_LABELS = {"PURCHASE": "Purchase", "DONATION": "Donation", "OTHER": "Other"}
STATUS_LABELS = {"DRAFT": "Draft", "POSTED": "Posted", "DISCARDED": "Discarded"}
EVENT_LABELS = {
    "CREATED": "Created",
    "UPDATED": "Saved",
    "DISCARDED": "Discarded",
    "POSTED": "Posted",
}
POST_DENIED = "You can't post this receipt."
NEW_ACTIONS = frozenset({"save", "more"})
RECEIPT_ACTIONS = frozenset({"save", "more", "post", "discard", "supplier"})
FILTERS = {"drafts": "DRAFT", "posted": "POSTED", "discarded": "DISCARDED"}
WHOLE = re.compile(r"^-?[0-9]{1,9}$")
REFUSALS = {
    **backdating_entry.REFUSALS,
    "RECEIPT_NOT_FOUND": "That receipt was not found.",
    "RECEIPT_NOT_DRAFT": "This receipt is no longer a draft.",
    "STALE_REVISION": "Someone changed this receipt. Review the latest details and try again.",
    "RECEIPT_HAS_NO_LINES": "Add at least one line before posting.",
    "INVALID_RECEIPT": "The receipt details were not valid.",
    "INVALID_SOURCE_TYPE": "Choose a supplier or another source.",
    "SUPPLIER_REQUIRED": "Choose a supplier.",
    "SUPPLIER_NOT_FOUND": "That supplier was not found.",
    "SUPPLIER_INACTIVE": "That supplier is inactive. Choose an active supplier.",
    "SUPPLIER_NOT_ALLOWED": "Choose a supplier or name another source, not both.",
    "SOURCE_TEXT_REQUIRED": "Name the source of the stock.",
    "INVALID_SOURCE_TEXT": "Enter a source of up to 200 characters on one line.",
    "INVALID_RECEIPT_TYPE": "Choose a receipt type.",
    "RECEIPT_TYPE_INACTIVE": "That receipt type is inactive. Choose an active receipt type.",
    "INVALID_RECEIVED_ON": "Enter the date received.",
    "RECEIVED_ON_IN_FUTURE": "The date received cannot be after today.",
    "INVALID_REFERENCE": "Enter a reference of up to 100 characters on one line.",
    "INVALID_NOTES": "Enter notes of up to 2,000 characters.",
    "RECEIVER_NOT_FOUND": "Choose an active user of this agency as the receiver.",
    "INVALID_LINES": "A receipt has at most 200 lines.",
    "INVALID_LINE": "A line was not valid. Choose an item and a location on every line you fill.",
    "INVALID_QUANTITY": "Enter each quantity as a whole number greater than zero.",
    "INVALID_COST": "Enter each cost as an amount of zero or more, with up to 4 decimal places.",
    "INVALID_LOT": "Enter each lot on one line, up to 100 characters.",
    "INVALID_EXPIRY": "Enter each expiration date as a date.",
    "CATALOG_ITEM_NOT_FOUND": "An item was not found in the catalog.",
    "CATALOG_VARIANT_NOT_FOUND": "A variant was not found for its item.",
    "VARIANT_REQUIRED": "Choose a variant for an item that has variants.",
    "ITEM_NOT_STOCKED": "Only inventory items are received.",
    "ITEM_IS_ASSET": "Individually tracked property is not received as stock.",
    "CATALOG_ITEM_INACTIVE": "An item or variant is inactive and cannot be received.",
    "UNIT_NOT_AVAILABLE": "A unit is not available for its item.",
    "LOT_REQUIRED": "An item needs a lot.",
    "LOT_NOT_TRACKED": "An item does not track lots; leave its lot empty.",
    "EXPIRY_REQUIRED": "An item needs an expiration date.",
    "EXPIRY_NOT_TRACKED": "An item does not track expiration dates; leave it empty.",
    "STOCK_EXPIRED": "Expired stock can be received only into a quarantine location.",
    "LOCATION_NOT_FOUND": "A location was not found.",
    "LOCATION_RETIRED": "A location is retired.",
    "LOCATION_NOT_POSTABLE": "Stock cannot be received into an in-transit location.",
    "DUPLICATE_STOCK_GROUP": "Two lines name the same item, location, lot and date. Combine them.",
    "SUPPLIER_NAME_EXISTS": "A supplier with that name already exists.",
    "INVALID_SUPPLIER": "The supplier details were not valid.",
    "INVALID_SUPPLIER_NAME": "Enter the supplier's name.",
    "INVALID_SUPPLIER_EMAIL": "Enter a valid email address.",
    "INVALID_SUPPLIER_WEBSITE": "Enter a website starting with http:// or https://.",
}


def _deny(request, user, action):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), action)


def _unavailable(request, template):
    return render(
        request,
        template,
        {
            "title": "Receiving unavailable",
            "error": "Receipts could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _label(row):
    row.source_label = row.supplier.name if row.supplier_id else row.source_text
    row.type_label = row.receipt_type.name
    row.status_label = STATUS_LABELS[row.status]
    return row


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def receipt_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = receiving.Access(user)
        may_receive = access.anywhere("manage_stock")
        # A grant at the agency root counts even before any location exists (IAZ-1).
        if not (
            may_receive
            or access.anywhere("view_stock")
            or stock.allowed_at_root(user, "view_stock")
            or stock.allowed_at_root(user, "manage_stock")
        ):
            return _deny(request, user, "VIEW_INVENTORY_RECEIPTS")
        shown = request.GET.get("show", "drafts")
        if shown not in FILTERS:
            shown = "drafts"
        show_archived = request.GET.get("archived") == "1"
        rows, more = receiving.visible_receipts(user, FILTERS[shown], show_archived=show_archived)
        backdating_entry.mark_backdated(rows)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("receipt list unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/receipts.html")
    return render(
        request,
        "inventory/receipts.html",
        {
            "title": "Receiving",
            "rows": [_label(row) for row in rows],
            "more": more,
            "shown": shown,
            "show_archived": show_archived,
            "may_receive": may_receive,
        },
    )


# Forms ----------------------------------------------------------------------------------------


def _type_choices(org_id, kept_type_id=None):
    """The receipt type select: active types in list order, then the draft's own type when it
    was deactivated since it was chosen (MOV-1, issue #668)."""
    choices = [(str(row.pk), row.name) for row in receipt_types.active_types(org_id)]
    if kept_type_id is not None and kept_type_id not in {value for value, _ in choices}:
        kept = ReceiptType.objects.filter(organization_id=org_id, pk=kept_type_id).first()
        if kept is not None:
            choices.append((str(kept.pk), f"{kept.name} (inactive)"))
    return tuple(choices)


def _choices(user, access, lines=(), kept_type_id=None):
    """What the editor offers: active stockable targets, units, locations, suppliers, users,
    receipt types."""
    org_id = user.organization_id
    named_units = {str(line.unit_conversion_id) for line in lines if line.unit_conversion_id}
    named_locations = {str(line.location_id) for line in lines}
    items = list(
        CatalogItem.objects.filter(organization_id=org_id, kind="INVENTORY", active=True)
        .exclude(tracking_mode="INDIVIDUAL")
        .order_by("name", "internal_id")
    )
    variants = {}
    for variant in CatalogVariant.objects.filter(
        organization_id=org_id, item__in=items, active=True
    ).order_by("internal_id"):
        variants.setdefault(variant.item_id, []).append(variant)
    target_choices = []
    for item in items:
        if item.pk in variants:
            for variant in variants[item.pk]:
                target_choices.append(ItemChoice(f"{item.pk}/{variant.pk}", item, variant))
        else:
            target_choices.append(ItemChoice(str(item.pk), item))
    targets, ambiguous_targets, ambiguous_target_labels = choice_options(target_choices)
    units = [
        (str(row.pk), f"{row.item.name}: {row.unit} ({row.base_quantity} {row.base_unit})")
        for row in UnitConversion.objects.filter(organization_id=org_id)
        .select_related("item")
        .order_by("item__name", "unit")
        if row.state == "ACTIVE" or str(row.pk) in named_units
    ]
    locations = [
        (str(row.pk), row.name)
        for row in StorageLocation.objects.filter(organization_id=org_id).order_by("name", "id")
        # A two-stage transfer's in-transit location receives nothing but its transfer (MOV-8).
        if (
            row.state == "ACTIVE"
            and row.kind != "IN_TRANSIT"
            and access.may("manage_stock", row.pk)
        )
        or str(row.pk) in named_locations
    ]
    return {
        "targets": targets,
        "ambiguous_targets": ambiguous_targets,
        "ambiguous_target_labels": ambiguous_target_labels,
        "units": units,
        "locations": locations,
        "suppliers": list(
            Supplier.objects.filter(organization_id=org_id, active=True).order_by("name")
        ),
        "users": list(
            User.objects.filter(organization_id=org_id, active=True).order_by("display_name", "id")
        ),
        "source_types": tuple(SOURCE_LABELS.items()),
        "receipt_types": _type_choices(org_id, kept_type_id),
    }


def _header_values(post):
    source_type = post.get("source_type", "")
    return {
        "source_type": source_type,
        "supplier_id": (post.get("supplier_id") or None) if source_type == "SUPPLIER" else None,
        "source_text": post.get("source_text", "") if source_type == "OTHER" else "",
        "receipt_type": post.get("receipt_type", ""),
        "received_on": post.get("received_on", ""),
        "reference": post.get("reference", ""),
        "notes": post.get("notes", ""),
        "receiver_id": post.get("receiver_id") or None,
    }


def _row_count(post):
    try:
        count = int(post.get("row_count", "0"))
    except ValueError:
        raise CommandRefused("INVALID_LINES") from None
    if not 0 <= count <= receiving.MAX_LINES + MORE_ROWS:
        raise CommandRefused("INVALID_LINES")
    return count


def _posted_rows(post):
    """The editor's rows as entered, to show them again."""
    rows = []
    for index in range(_row_count(post)):
        prefix = f"line-{index}-"
        rows.append(
            {
                field: post.get(prefix + field, "")
                for field in (
                    "id",
                    "target",
                    "quantity",
                    "unit",
                    "location",
                    "lot",
                    "expiry",
                    "cost",
                    "cost_shown",
                    "cost_was",
                )
            }
        )
    return rows


def _line_values(rows):
    """The filled rows as command lines; a row with nothing entered is skipped."""
    lines = []
    for row in rows:
        if not any(row[field].strip() for field in ("target", "quantity", "lot", "expiry", "cost")):
            continue
        item_id, _slash, variant_id = row["target"].partition("/")
        quantity = row["quantity"].strip()
        line = {
            "item_id": item_id or None,
            "variant_id": variant_id or None,
            "location_id": row["location"] or None,
            "quantity": int(quantity) if WHOLE.match(quantity) else quantity,
            "unit_conversion_id": row["unit"] or None,
            "lot": row["lot"],
            "expiry": row["expiry"].strip() or None,
        }
        if row["id"]:
            line["line_id"] = row["id"]
        # A cost is sent only from a cost field, which only financial managers get, and only
        # when one is entered or a saved one is cleared; otherwise the saved cost is kept.
        if row["cost_shown"] == "1" and (row["cost"].strip() or row["cost_was"] == "1"):
            line["unit_cost"] = row["cost"].strip() or None
        lines.append(line)
    return lines


def _cost_text(value):
    return "Unknown" if value is None else str(value)


def _author_label(user):
    """How a cost author is named: the display name, else the email (an account may have no
    display name, as the provisioned first administrator does)."""
    return user.display_name or user.email


def _cost_note(unit_cost, author, stale):
    """Who entered a known cost, and whether it went stale (MOV-1, issue #667); shown only with
    financial view at the line's location (CST-3), so it is no sign of a cost to anyone else.
    ``author`` is None only for a cost saved before cost authors were recorded."""
    if unit_cost is None:
        return ""
    if author is None:
        note = "Entered before cost authors were recorded"
    else:
        note = f"Entered by {author or 'a user without a name'}"
    return note + ("; the line changed since" if stale else "")


def _saved_rows(lines, access):
    """A draft's lines as editor rows (CST-3).

    With financial view at the line's location its cost is shown; it is a field only with
    financial manage there too, and read-only text otherwise.
    """
    rows = []
    for line in lines:
        target = str(line.item_id) + (f"/{line.variant_id}" if line.variant_id else "")
        viewable = access.may("financial_view", line.location_id)
        editable = viewable and access.may("financial_manage", line.location_id)
        rows.append(
            {
                "id": str(line.pk),
                "target": target,
                "quantity": str(line.quantity),
                "unit": str(line.unit_conversion_id or ""),
                "location": str(line.location_id),
                "lot": line.lot,
                "expiry": line.expiry.isoformat() if line.expiry else "",
                "cost": "" if line.unit_cost is None or not editable else str(line.unit_cost),
                "cost_shown": "1" if editable else "",
                "cost_was": "1" if editable and line.unit_cost is not None else "",
                "cost_text": _cost_text(line.unit_cost) if viewable and not editable else "",
                "cost_note": (
                    _cost_note(
                        line.unit_cost,
                        _author_label(line.cost_author) if line.cost_author_id else None,
                        line.cost_stale,
                    )
                    if viewable
                    else ""
                ),
            }
        )
    return rows


def _blank_rows(rows, count, access):
    costs = "1" if access.anywhere("financial_manage") else ""
    blank = dict.fromkeys(
        ("id", "target", "quantity", "unit", "location", "lot", "expiry", "cost", "cost_was"), ""
    )
    return [*rows, *({**blank, "cost_shown": costs} for _ in range(count))]


def _editor(user, access, header, rows, lines=(), kept_type_id=None):
    choices = _choices(user, access, lines, kept_type_id)
    return {
        "header": header,
        "rows": preserve_ambiguous_draft_choices(rows, lines, choices["ambiguous_target_labels"]),
        "row_count": len(rows),
        "cost_rows": any(row["cost_shown"] == "1" or row.get("cost_text") for row in rows),
        **choices,
    }


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def receipt_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = receiving.Access(user)
        if not access.anywhere("manage_stock"):
            return _deny(request, user, "CREATE_INVENTORY_RECEIPT")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("receipt form unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/receipt.html")
    error, status = None, 200
    if request.method == "POST":
        action = request.POST.get("action", "")
        header = _header_values(request.POST)
        try:
            rows = _posted_rows(request.POST)
        except CommandRefused:
            rows = []
            error, status = "The request was not valid. Reload the page and try again.", 400
        if error is None and action not in NEW_ACTIONS:
            # Only the editor's own buttons act; anything else changes nothing.
            error, status = "The request was not valid. Reload the page and try again.", 400
        elif error is None and action == "more":
            rows = _blank_rows(rows, MORE_ROWS, access)
        elif error is None:
            try:
                context = _context(user, _operation_id(request))
                lines = _line_values(rows)
            except (CommandRefused, ValueError):
                error, status = "The request was not valid. Reload the page and try again.", 400
            else:
                error, refused, result = _run(
                    request,
                    user,
                    lambda: receiving.create_receipt(header=header, lines=lines, **context),
                    REFUSALS,
                )
                if refused == 403:
                    return render(
                        request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                    )
                if error is None:
                    target = reverse("inventory-receipt", args=[result.body["receipt_id"]])
                    return HttpResponseRedirect(target + "?saved=1")
                status = refused
    else:
        header = {
            "source_type": "SUPPLIER",
            "received_on": stock.agency_today(user.organization).isoformat(),
            "receiver_id": str(user.pk),
        }
        rows = _blank_rows([], EMPTY_ROWS, access)
        try:
            started = stock_context.from_query(user, request.GET)
        except (DatabaseError, AuthorizationUnavailable, ValueError):
            logger.error("receipt form unavailable")
            return _unavailable(request, "inventory/receipt.html")
        if started.item_id:
            # What arrives now may be another lot, so only the item and place are filled in.
            rows[0].update(target=started.target, location=started.location_id)
    try:
        editor = _editor(user, access, header, rows)
        if not header.get("receipt_type") and editor["receipt_types"]:
            # A new receipt starts with the first active type of the agency's list.
            header["receipt_type"] = editor["receipt_types"][0][0]
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("receipt form unavailable")
        return _unavailable(request, "inventory/receipt.html")
    return render(
        request,
        "inventory/receipt.html",
        {
            "title": "New receipt",
            "editing": True,
            "new": True,
            "operation_id": str(uuid.uuid4()),
            "error": error,
            **editor,
        },
        status=status,
    )


# A receipt ------------------------------------------------------------------------------------


def _visible(user, access, receipt_id):
    """The receipt and its lines, if ``user`` may see it; otherwise not found (IAZ-5)."""
    try:
        receipt_id = canonical_id(receipt_id)
    except (TypeError, ValueError):
        raise Http404 from None
    row = (
        InventoryReceipt.objects.filter(organization_id=user.organization_id, pk=receipt_id)
        .select_related("supplier", "receiver", "created_by", "receipt_type")
        .first()
    )
    if row is None:
        raise Http404
    lines = list(
        InventoryReceiptLine.objects.filter(receipt=row)
        .select_related("item", "variant", "unit_conversion", "location", "cost_author")
        .order_by("line_number")
    )
    if not receiving.may_view(access, row.status, {str(line.location_id) for line in lines}):
        raise Http404
    return _label(row), lines


def _shown_lines(access, row, lines):
    """Lines the user may see, each with its cost only where they have financial view."""
    if row.status == "DRAFT":
        shown = lines
    else:
        shown = [line for line in lines if access.may("view_stock", line.location_id)]
    for line in shown:
        line.cost_visible = access.may("financial_view", line.location_id)
        line.cost_note = (
            _cost_note(
                line.unit_cost,
                _author_label(line.cost_author) if line.cost_author_id else None,
                line.cost_stale,
            )
            if line.cost_visible
            else ""
        )
    return shown


def _header_of(row):
    return {
        "source_type": row.source_type,
        "supplier_id": str(row.supplier_id or ""),
        "source_text": row.source_text,
        "receipt_type": str(row.receipt_type_id),
        "received_on": row.received_on.isoformat(),
        "reference": row.reference,
        "notes": row.notes,
        "receiver_id": str(row.receiver_id),
    }


def _may_add_supplier(user):
    """CAT-8: only catalog managers add suppliers; receivers never do (owner, 2026-12-16)."""
    return suppliers.may_at_root(user, "catalog")


def _history(access, row):
    """The receipt's events, oldest first, each with its header and the lines the user may see.

    A line's cost is shown only with financial view at that line's location (CST-3); otherwise
    there is no cost and no sign of one (IAZ-2).
    """
    events = list(
        InventoryReceiptEvent.objects.filter(receipt=row)
        .select_related("actor_user")
        .order_by("sequence")
    )
    org_id = row.organization_id
    ids = {"item": set(), "variant": set(), "unit": set(), "location": set(), "user": set()}
    supplier_ids = set()
    type_ids = set()
    for event in events:
        values = event.snapshot
        ids["user"].add(values["receiver_id"])
        if values["receipt_type"] not in LEGACY_TYPE_LABELS:
            type_ids.add(values["receipt_type"])
        if values["supplier_id"]:
            supplier_ids.add(values["supplier_id"])
        for line in values["lines"]:
            ids["item"].add(line["item_id"])
            ids["location"].add(line["location_id"])
            if line["variant_id"]:
                ids["variant"].add(line["variant_id"])
            if line["unit_conversion_id"]:
                ids["unit"].add(line["unit_conversion_id"])
            # Events written before issue #667 have no cost author.
            if line.get("cost_author"):
                ids["user"].add(line["cost_author"])

    def names(model, key, label):
        rows = model.objects.filter(organization_id=org_id, pk__in=ids[key])
        if model is CatalogVariant:
            rows = rows.select_related("item")
        return {str(found.pk): label(found) for found in rows}

    items = names(CatalogItem, "item", item_label)
    bases = {
        str(found.pk): found.base_unit
        for found in CatalogItem.objects.filter(organization_id=org_id, pk__in=ids["item"])
    }
    variants = names(CatalogVariant, "variant", item_label)
    units = names(UnitConversion, "unit", lambda found: found.unit)
    locations = names(StorageLocation, "location", lambda found: found.name)
    people = names(User, "user", _author_label)
    supplier_names = {
        str(found.pk): found.name
        for found in Supplier.objects.filter(organization_id=org_id, pk__in=supplier_ids)
    }
    type_names = {
        str(found.pk): found.name
        for found in ReceiptType.objects.filter(organization_id=org_id, pk__in=type_ids)
    }
    shown = []
    for event in events:
        values = event.snapshot
        lines = []
        for line in values["lines"]:
            location_id = line["location_id"]
            if row.status != "DRAFT" and not access.may("view_stock", location_id):
                continue
            cost_visible = access.may("financial_view", location_id)
            lines.append(
                {
                    "number": line["line_number"],
                    "item": variants.get(line["variant_id"] or "")
                    or items.get(line["item_id"], ""),
                    "variant": "",
                    "quantity": line["quantity"],
                    "unit": units.get(line["unit_conversion_id"] or "")
                    or bases.get(line["item_id"], ""),
                    "location": locations.get(location_id, ""),
                    "lot": line["lot"],
                    "expiry": line["expiry"] or "",
                    "cost_visible": cost_visible,
                    "cost": _cost_text(line.get("unit_cost")) if cost_visible else "",
                    # MOV-1, CST-3: who entered the cost, only with financial view there.
                    "cost_note": (
                        _cost_note(
                            line.get("unit_cost"),
                            people.get(line["cost_author"], "")
                            if line.get("cost_author")
                            else None,
                            line.get("cost_stale", False),
                        )
                        if cost_visible
                        else ""
                    ),
                }
            )
        shown.append(
            {
                "sequence": event.sequence,
                "label": EVENT_LABELS[event.event_type],
                "recorded_at": event.recorded_at,
                "actor": event.actor_user.display_name,
                "status": STATUS_LABELS[values["status"]],
                "source": (
                    "Supplier: " + supplier_names.get(values["supplier_id"], "")
                    if values["supplier_id"]
                    else values["source_text"]
                ),
                "type": LEGACY_TYPE_LABELS.get(values["receipt_type"])
                or type_names.get(values["receipt_type"], ""),
                "received_on": values["received_on"],
                "reference": values["reference"],
                "notes": values["notes"],
                "receiver": people.get(values["receiver_id"], ""),
                "lines": lines,
                "any_cost_visible": any(line["cost_visible"] for line in lines),
            }
        )
    return shown


def _command(request, user, row, lines, action):
    context = _context(user, _operation_id(request))
    revision = int(request.POST.get("revision") or 0)
    if action == "save":
        header = _header_values(request.POST)
        values = _line_values(_posted_rows(request.POST))
        return lambda: receiving.update_receipt(
            receipt_id=str(row.pk), revision=revision, header=header, lines=values, **context
        )
    if action == "post":
        return lambda: receiving.post_receipt(
            receipt_id=str(row.pk),
            revision=revision,
            **backdating_entry.entered(request.POST),
            **context,
        )
    if action == "discard":
        return lambda: receiving.discard_receipt(
            receipt_id=str(row.pk), revision=revision, **context
        )
    if action == "supplier":
        values = {field: request.POST.get(field, "") for field in suppliers.FIELDS}
        return lambda: suppliers.create_supplier(values=values, **context)
    raise CommandRefused("INVALID_ACTION")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def receipt_detail(request, receipt_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status = None, 200
    rows = None
    header = None
    try:
        access = receiving.Access(user)
        row, lines = _visible(user, access, receipt_id)
        can_edit = receiving.may_edit(access, row.status, {str(line.location_id) for line in lines})
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("receipt unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/receipt.html")
    if request.method == "POST":
        action = request.POST.get("action", "")
        if not can_edit:
            return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
        if action not in RECEIPT_ACTIONS:
            # Only the page's own buttons act; anything else changes nothing.
            error, status = "The request was not valid. Reload the page and try again.", 400
        elif action == "more":
            try:
                rows = _blank_rows(_posted_rows(request.POST), MORE_ROWS, access)
                header = _header_values(request.POST)
            except CommandRefused:
                error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            try:
                command = _command(request, user, row, lines, action)
            except (CommandRefused, ValueError):
                error, status = "The request was not valid. Reload the page and try again.", 400
            else:
                error, refused, _result = _run(request, user, command, REFUSALS)
                if refused == 403 and action == "post":
                    # Options A and B (owner, 2026-12-16): a known cost that finance did not
                    # author, or that went stale, needs financial manage to post. The refusal
                    # names no reason, so it reveals nothing about costs.
                    error = (
                        backdating_entry.DENIED
                        if backdating_entry.backdated(request.POST)
                        else POST_DENIED
                    )
                elif refused == 403:
                    return render(
                        request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                    )
                if error is None:
                    done = {"supplier": "supplier", "post": "posted", "discard": "discarded"}
                    target = reverse("inventory-receipt", args=[row.pk])
                    return HttpResponseRedirect(f"{target}?saved={done.get(action, '1')}")
                status = refused
                if action == "save":
                    # Keep what was entered so it can be corrected.
                    rows = _posted_rows(request.POST)
                    header = _header_values(request.POST)
            try:
                row, lines = _visible(user, access, receipt_id)
                can_edit = receiving.may_edit(
                    access, row.status, {str(line.location_id) for line in lines}
                )
            except (DatabaseError, AuthorizationUnavailable, ValueError):
                return _unavailable(request, "inventory/receipt.html")
    try:
        context = {
            "title": f"Receipt: {row.source_label}",
            "row": row,
            "lines": _shown_lines(access, row, lines),
            "editing": can_edit,
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "saved": request.GET.get("saved") if error is None else None,
        }
        if can_edit:
            if rows is None:
                rows = _blank_rows(_saved_rows(lines, access), EMPTY_ROWS, access)
            context.update(
                _editor(
                    user, access, header or _header_of(row), rows, lines, str(row.receipt_type_id)
                )
            )
            context["may_add_supplier"] = _may_add_supplier(user)
            context.update(backdating_entry.context(user, request.POST))
        context["any_cost_visible"] = any(line.cost_visible for line in context["lines"])
        context["history"] = _history(access, row)
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("receipt page unavailable")
        return _unavailable(request, "inventory/receipt.html")
    return render(request, "inventory/receipt.html", context, status=status)
