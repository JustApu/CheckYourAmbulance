"""Withdrawal pages (SPEC 10.8 MOV-2 to MOV-6, 10.7 LED-5, IAZ-1, IAZ-5; issue #590).

The list shows the drafts a user may edit and the posted or discarded withdrawals with a line at
a location where they may view stock. A withdrawal the user may not see is not found (IAZ-5).
Every change goes through cya.inventory.withdrawals, which checks the grants again.

A line names what was taken, from where and how much; its **stock groups** are confirmed by the
user (MOV-2). When a line is saved for the first time, or its item, quantity, unit or location
changed, the page fills its groups from the FEFO/FIFO suggestion (``allocation.suggest``), the
same base quantity the service computes; with no usable stock there it sends none, which the
service accepts only while there is none. On a saved draft each group's quantity can be changed
(zero removes it) and another usable group at the location added. A draft holds nothing (LED-5).

Custom destinations are inventory settings at the agency root (IAZ-2). A refused list, new
withdrawal or destinations page is audited (section 3.4); reading is not.

**Linked withdrawals (INT-3, INT-4; issue #610).** While the agency has both modules, the new
withdrawal page with ``?deficiency=<id>`` offers a draft linked to that problem: destination
AMBULANCE to its vehicle, with the lines ``restocking.link_plan`` gives (one valid line, or
none). Creating it is a command like any other; nothing posts by itself. A linked draft keeps its
destination, and while it has no lines its editor shows the plan's unsaved seeded rows with the
suggestion beside them. With either module missing the parameter is ignored and no problem link
is shown (TEN-7).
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
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.inventory import (
    allocation,
    backdating_entry,
    discrepancies,
    ledger,
    restocking,
    scanning,
    stock,
    stock_context,
    units,
    withdrawals,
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
    InventoryDestination,
    InventoryWithdrawal,
    InventoryWithdrawalEvent,
    InventoryWithdrawalLine,
    StockBalance,
    StorageLocation,
    UnitConversion,
)
from cya.routing.modules import INVENTORY, require_module
from cya.vehicle_checks.facade import (
    problem_contexts,
    vehicle_contexts,
    vehicle_labels,
    vehicle_options,
)

logger = logging.getLogger(__name__)
EMPTY_ROWS = 5
MORE_ROWS = 5
DESTINATION_LABELS = {
    "AMBULANCE": "Ambulance",
    "TRAINING": "Training",
    "STATION": "Station use",
    "EVENT": "Event",
    "DONATION": "Donation",
    "CUSTOM": "One of the agency's destinations",
    "OTHER": "Other",
}
STATUS_LABELS = {"DRAFT": "Draft", "POSTED": "Posted", "DISCARDED": "Discarded"}
EVENT_LABELS = {
    "CREATED": "Created",
    "UPDATED": "Saved",
    "DISCARDED": "Discarded",
    "POSTED": "Posted",
}
NEW_ACTIONS = frozenset({"save", "more", "scan"})
WITHDRAWAL_ACTIONS = frozenset({"save", "more", "scan", "post", "discard"})
FILTERS = {"drafts": "DRAFT", "posted": "POSTED", "discarded": "DISCARDED"}
WHOLE = re.compile(r"^-?[0-9]{1,12}$")
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
REFUSALS = {
    **backdating_entry.REFUSALS,
    "WITHDRAWAL_NOT_FOUND": "That withdrawal was not found.",
    "WITHDRAWAL_NOT_DRAFT": "This withdrawal is no longer a draft.",
    "STALE_REVISION": "Someone changed this withdrawal. Review the latest details and try again.",
    "WITHDRAWAL_HAS_NO_LINES": "Add at least one line before posting.",
    "INVALID_WITHDRAWAL": "The withdrawal details were not valid.",
    "INVALID_DESTINATION": "Choose a destination, and fill in only what it needs.",
    "DESTINATION_REQUIRED": "Choose one of the agency's destinations.",
    "DESTINATION_NOT_FOUND": "That destination was not found.",
    "DESTINATION_INACTIVE": "That destination is inactive. Choose an active destination.",
    "DESTINATION_EXPLANATION_REQUIRED": "Explain where the stock went.",
    "INVALID_DESTINATION_TEXT": "Enter up to 200 characters on one line.",
    "VEHICLE_REQUIRED": "Choose the ambulance.",
    "VEHICLE_NOT_FOUND": "That ambulance was not found.",
    "VEHICLE_INACTIVE": "That ambulance is inactive. Choose an active ambulance.",
    "VEHICLE_NOT_OFFERED": "Name the ambulance in text.",
    "AMBULANCE_NAME_REQUIRED": "Name the ambulance.",
    "INVALID_NOTES": "Enter notes of up to 2,000 characters.",
    "INVALID_LINES": "A withdrawal has at most 50 lines.",
    "INVALID_LINE": "A line was not valid. Choose an item and a location on every line you fill.",
    "INVALID_QUANTITY": "Enter each quantity as a whole number greater than zero.",
    "INVALID_PICKS": "A line's stock groups were not valid. Reload the page and try again.",
    "ITEM_NOT_FOUND": "Choose an item on every line you fill.",
    "VARIANT_NOT_FOUND": "A variant was not found for its item.",
    "UNIT_NOT_FOUND": "A unit was not found.",
    "CATALOG_ITEM_NOT_FOUND": "An item was not found in the catalog.",
    "CATALOG_VARIANT_NOT_FOUND": "A variant was not found for its item.",
    "VARIANT_REQUIRED": "Choose a variant for an item that has variants.",
    "ITEM_NOT_STOCKED": "Only inventory items are withdrawn.",
    "ITEM_IS_ASSET": "Individually tracked property is not withdrawn as stock.",
    "PROPERTY_ASSIGNMENT_REQUIRED": "Only consumable stock is withdrawn; property is assigned.",
    "CATALOG_ITEM_INACTIVE": "An item or variant is inactive and cannot be withdrawn.",
    "UNIT_NOT_AVAILABLE": "A unit is not available for its item.",
    "LOCATION_NOT_FOUND": "A location was not found.",
    "LOCATION_RETIRED": "A location is retired.",
    "LOCATION_NOT_POSTABLE": "Stock cannot be withdrawn from an in-transit location.",
    "LOCATION_QUARANTINED": "Stock in quarantine is not withdrawn.",
    "STOCK_GROUP_NOT_FOUND": "A stock group is no longer at that location. Choose another group.",
    "DUPLICATE_STOCK_GROUP": "A stock group is named twice. Combine its quantities.",
    "INSUFFICIENT_STOCK": (
        "A stock group holds less than the quantity confirmed from it, now or, for a backdated "
        "posting, at some time since."
    ),
    "SELECTION_EXCEEDS_REQUEST": "A line's groups add up to more than the quantity taken.",
    "SELECTION_REQUIRED": "Confirm the stock groups taken: usable stock is there.",
    "SELECTION_SHORT": (
        "A line's groups add up to less than the quantity taken while other usable stock is "
        "there. Add the groups taken."
    ),
    "STOCK_EXPIRED": "Expired stock is never withdrawn. Choose another group.",
    "STOCK_HELD": "A stock group is held and cannot be withdrawn.",
    "STOCK_NOT_USABLE": "A stock group is not usable and cannot be withdrawn.",
    "TOO_MANY_STOCK_GROUPS": "There are too many stock groups at that location to choose from.",
    "LINK_NOT_OFFERED": "A withdrawal can be linked to a problem only with Ambulance checks.",
    "DEFICIENCY_NOT_FOUND": "That problem was not found, or its item is not mapped to stock.",
    "LINKED_DESTINATION_FIXED": ("This withdrawal's destination is fixed and cannot be changed."),
}
DESTINATION_REFUSALS = {
    "INVALID_DESTINATION_NAME": "Enter a destination name of up to 100 characters on one line.",
    "DESTINATION_NAME_TAKEN": "Another destination already has that name.",
    "INVALID_SORT_ORDER": "Enter a sort order as a whole number from 0 to 9999.",
    "INVALID_ACTIVE": INVALID_REQUEST,
    "DESTINATION_NOT_FOUND": "That destination was not found.",
    "STALE_REVISION": "Someone else changed this destination. Review it and try again.",
}
SCAN_ERRORS = {
    "INVALID_CODE": "Enter or scan a code.",
    "INVALID_GS1": "That code could not be read. Scan it again or choose the item.",
    "AMBIGUOUS_CODE": "That code names more than one record. Choose the item instead.",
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
            "title": "Withdrawals unavailable",
            "error": "Withdrawals could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _destination_text(destination, custom_name, vehicle_name, text):
    if destination == "CUSTOM":
        return custom_name or DESTINATION_LABELS["CUSTOM"]
    if destination == "AMBULANCE":
        return "Ambulance: " + (vehicle_name or text)
    if destination == "OTHER":
        return "Other: " + text
    return DESTINATION_LABELS.get(destination, destination)


def _label(row, vehicle_name=None):
    if vehicle_name is None and row.vehicle_id:
        vehicle_name = vehicle_labels(row.organization_id, [row.vehicle_id]).get(
            str(row.vehicle_id), ""
        )
    row.destination_label = _destination_text(
        row.destination,
        row.custom_destination.name if row.custom_destination_id else "",
        vehicle_name or "",
        row.destination_text,
    )
    row.status_label = STATUS_LABELS[row.status]
    return row


def _may_manage_destinations(user):
    return discrepancies.allowed_at_root(user, "inventory_settings")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def withdrawal_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = withdrawals.Access(user)
        may_withdraw = access.anywhere("withdraw")
        # A grant at the agency root counts even before any location exists (IAZ-1).
        if not (
            may_withdraw
            or access.anywhere("view_stock")
            or stock.allowed_at_root(user, "view_stock")
            or stock.allowed_at_root(user, "withdraw")
        ):
            return _deny(request, user, "VIEW_INVENTORY_WITHDRAWALS")
        shown = request.GET.get("show", "drafts")
        if shown not in FILTERS:
            shown = "drafts"
        show_archived = request.GET.get("archived") == "1"
        rows, more = withdrawals.visible_withdrawals(
            user, FILTERS[shown], show_archived=show_archived
        )
        labels = vehicle_labels(user.organization_id, [row.vehicle_id for row in rows])
        rows = backdating_entry.mark_backdated(
            [_label(row, labels.get(str(row.vehicle_id), "")) for row in rows]
        )
        creators = {
            str(found.pk): found.display_name
            for found in User.objects.filter(
                organization_id=user.organization_id, pk__in={row.created_by_id for row in rows}
            )
        }
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("withdrawal list unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/withdrawals.html")
    for row in rows:
        row.creator_name = creators.get(str(row.created_by_id), "")
    return render(
        request,
        "inventory/withdrawals.html",
        {
            "title": "Withdrawals",
            "rows": rows,
            "more": more,
            "shown": shown,
            "show_archived": show_archived,
            "may_withdraw": may_withdraw,
        },
    )


# Forms ----------------------------------------------------------------------------------------


def _choices(user, access, lines=(), row=None):
    """What the editor offers: consumable targets, units, locations, destinations, vehicles."""
    org_id = user.organization_id
    named_items = {str(line.item_id) for line in lines}
    named_variants = {str(line.variant_id) for line in lines if line.variant_id}
    named_units = {str(line.unit_conversion_id) for line in lines if line.unit_conversion_id}
    named_locations = {str(line.location_id) for line in lines}
    items = [
        item
        for item in CatalogItem.objects.filter(
            organization_id=org_id, kind="INVENTORY", tracking_mode="CONSUMABLE"
        ).order_by("name", "internal_id")
        if item.active or str(item.pk) in named_items
    ]
    variants = {}
    for variant in CatalogVariant.objects.filter(organization_id=org_id, item__in=items).order_by(
        "internal_id"
    ):
        variants.setdefault(variant.item_id, []).append(variant)
    target_choices = []
    for item in items:
        if item.pk in variants:
            for variant in variants[item.pk]:
                if variant.active or str(variant.pk) in named_variants:
                    target_choices.append(ItemChoice(f"{item.pk}/{variant.pk}", item, variant))
        else:
            target_choices.append(ItemChoice(str(item.pk), item))
    targets, ambiguous_targets, ambiguous_target_labels = choice_options(target_choices)
    unit_choices = [
        (
            str(found.pk),
            f"{found.item.name}: {found.unit} ({found.base_quantity} {found.base_unit})",
        )
        for found in UnitConversion.objects.filter(organization_id=org_id)
        .select_related("item")
        .order_by("item__name", "unit")
        if found.state == "ACTIVE" or str(found.pk) in named_units
    ]
    locations = [
        (str(found.pk), found.name)
        for found in StorageLocation.objects.filter(organization_id=org_id).order_by("name", "id")
        if (
            found.state == "ACTIVE"
            and found.kind == "ORDINARY"
            and access.may("withdraw", found.pk)
            and access.may("view_stock", found.pk)
        )
        or str(found.pk) in named_locations
    ]
    current_custom = str(row.custom_destination_id) if row and row.custom_destination_id else ""
    custom = [
        (str(found.pk), found.name if found.active else f"{found.name} (inactive)")
        for found in withdrawals.destinations(org_id)
        if found.active or str(found.pk) == current_custom
    ]
    offered = withdrawals.vehicles_offered(org_id)
    vehicles = []
    if offered:
        current_vehicle = str(row.vehicle_id) if row and row.vehicle_id else ""
        vehicles = [
            (
                str(found.pk),
                found.display_name if found.active else f"{found.display_name} (inactive)",
            )
            for found in vehicle_options(org_id)
            if found.active or str(found.pk) == current_vehicle
        ]
    return {
        "targets": targets,
        "ambiguous_targets": ambiguous_targets,
        "ambiguous_target_labels": ambiguous_target_labels,
        "base_units": {str(item.pk): item.base_unit for item in items},
        "units": unit_choices,
        "locations": locations,
        "custom_destinations": custom,
        "vehicles_offered": offered,
        "vehicles": vehicles,
        "destinations": tuple(
            (value, label)
            for value, label in DESTINATION_LABELS.items()
            if value != "CUSTOM" or custom
        ),
    }


def _header_form(post):
    """The header as entered, to show it again."""
    return {
        field: post.get(field, "")
        for field in (
            "destination",
            "custom_destination_id",
            "vehicle_id",
            "ambulance_text",
            "other_text",
            "notes",
        )
    }


def _header_command(form, offered):
    """The command header: only the detail the chosen destination uses (MOV-4)."""
    destination = form["destination"]
    text = ""
    if destination == "AMBULANCE" and not offered:
        text = form["ambulance_text"]
    elif destination == "OTHER":
        text = form["other_text"]
    return {
        "destination": destination,
        "custom_destination_id": (form["custom_destination_id"] or None)
        if destination == "CUSTOM"
        else None,
        "vehicle_id": (form["vehicle_id"] or None)
        if destination == "AMBULANCE" and offered
        else None,
        "destination_text": text,
        "notes": form["notes"],
    }


def _header_of(row):
    return {
        "destination": row.destination,
        "custom_destination_id": str(row.custom_destination_id or ""),
        "vehicle_id": str(row.vehicle_id or ""),
        "ambulance_text": row.destination_text if row.destination == "AMBULANCE" else "",
        "other_text": row.destination_text if row.destination == "OTHER" else "",
        "notes": row.notes,
    }


def _count(post, key, limit):
    try:
        count = int(post.get(key, "0"))
    except ValueError:
        raise CommandRefused("INVALID_LINES") from None
    if not 0 <= count <= limit:
        raise CommandRefused("INVALID_LINES")
    return count


def _basis(row):
    """What a line's confirmed groups were chosen for; a change re-suggests them."""
    return "|".join(
        (row["target"], row["quantity"].strip(), row["unit"], row["location"]),
    )


def _blank():
    return {
        "target": "",
        "quantity": "",
        "unit": "",
        "location": "",
        "basis": "",
        "picks": [],
        "override": False,
    }


def _posted_rows(post):
    """The editor's rows as entered, to show them again."""
    rows = []
    for index in range(_count(post, "row_count", withdrawals.MAX_LINES + MORE_ROWS)):
        prefix = f"line-{index}-"
        row = {
            field: post.get(prefix + field, "")
            for field in ("target", "quantity", "unit", "location", "basis")
        }
        row.update(stock_context.posted_group(post, prefix))
        row["resuggest"] = post.get(prefix + "resuggest") == "1"
        row["add_group"] = post.get(prefix + "add_group", "")
        row["add_quantity"] = post.get(prefix + "add_quantity", "")
        row["override"] = False
        row["picks"] = [
            {
                "balance": post.get(f"{prefix}pick-{number}-balance", ""),
                "quantity": post.get(f"{prefix}pick-{number}-quantity", ""),
            }
            for number in range(_count(post, prefix + "pick_count", ledger.MAX_LINES))
        ]
        rows.append(row)
    return rows


def _whole(value):
    value = value.strip()
    return int(value) if WHOLE.match(value) else value


def _suggested_picks(user, line, as_of=None):
    """The suggestion for a line, in base units as the service computes them; none on error.

    An error is left to the service, which refuses the line with its reason.
    """
    try:
        item = CatalogItem.objects.filter(
            organization_id=user.organization_id, pk=canonical_id(line["item_id"])
        ).first()
        variant = None
        if line["variant_id"]:
            variant = CatalogVariant.objects.filter(
                organization_id=user.organization_id, pk=canonical_id(line["variant_id"])
            ).first()
            if variant is None:
                return []
        if item is None:
            return []
        unit = line["unit_conversion_id"]
        base = units.entered_quantity(
            item=item,
            variant=variant,
            quantity=line["quantity"],
            unit_conversion_id=canonical_id(unit) if unit else None,
        )["base_quantity"]
        selection = allocation.suggest(
            user,
            operation="WITHDRAWAL",
            item_id=line["item_id"],
            variant_id=line["variant_id"],
            location_id=line["location_id"],
            quantity=base,
            effective_at=as_of,
        )
    except (CommandRefused, CommandDenied, TypeError, ValueError):
        return []
    return [
        {"balance_id": found.balance_id, "quantity": found.quantity} for found in selection.lines
    ]


def _line_values(user, rows, as_of=None):
    """The filled rows as command lines; a row with no item and no quantity is skipped.

    A row whose groups were chosen for what it still says keeps them (a zero quantity removes
    one); otherwise its groups are the suggestion for it now, or as of ``as_of`` (MOV-2, LCR-3).
    """
    lines = []
    for row in rows:
        if not (row["target"].strip() or row["quantity"].strip()):
            continue
        item_id, _slash, variant_id = row["target"].partition("/")
        line = {
            "item_id": item_id or None,
            "variant_id": variant_id or None,
            "location_id": row["location"] or None,
            "quantity": _whole(row["quantity"]),
            "unit_conversion_id": row["unit"] or None,
        }
        if row["basis"] and row["basis"] == _basis(row) and not row.get("resuggest"):
            picks = []
            for pick in row["picks"]:
                quantity = _whole(pick["quantity"])
                if quantity in ("", 0):
                    continue
                picks.append({"balance_id": pick["balance"], "quantity": quantity})
            if row.get("add_group"):
                picks.append(
                    {"balance_id": row["add_group"], "quantity": _whole(row["add_quantity"])}
                )
            line["picks"] = picks
        else:
            line["picks"] = stock_context.chosen_picks(user, line, row, line["location_id"])
            if line["picks"] is None:
                line["picks"] = _suggested_picks(user, line, as_of)
        lines.append(line)
    return lines


def _saved_rows(lines):
    rows = []
    for line in lines:
        row = {
            "target": str(line.item_id) + (f"/{line.variant_id}" if line.variant_id else ""),
            "quantity": str(line.quantity),
            "unit": str(line.unit_conversion_id or ""),
            "location": str(line.location_id),
            "override": line.physical_override,
            "picks": [
                {"balance": str(pick.balance_id), "quantity": str(pick.quantity)}
                for pick in sorted(line.picks.all(), key=lambda pick: pick.pick_number)
            ],
        }
        row["basis"] = _basis(row)
        rows.append(row)
    return rows


def _blank_rows(rows, count):
    return [*rows, *(_blank() for _ in range(count))]


def _started_rows(started):
    """Empty rows, the first filled with what the user chose on the stock page (issue #796)."""
    if not started.item_id:
        return _blank_rows([], EMPTY_ROWS)
    row = {**_blank(), "target": started.target, "location": started.location_id}
    return _blank_rows([{**row, **started.group_fields()}], EMPTY_ROWS - 1)


def _group_text(lot, expiry):
    return f"Lot {lot or 'none'}, expires {expiry.isoformat() if expiry else 'unknown'}"


def _decorate(user, access, rows, base_units, as_of=None):
    """Each row's groups described, and the other usable groups it may take from (MOV-2), as of
    ``as_of`` when the draft is chosen for an earlier posting (LCR-3).

    Only groups at a location where the user may view stock are described (IAZ-5).
    """
    stock_context.describe_groups(user, rows)
    ids = set()
    for row in rows:
        for pick in row["picks"]:
            try:
                ids.add(canonical_id(pick["balance"]))
            except (TypeError, ValueError):
                continue
    balances = {
        str(found.pk): found
        for found in StockBalance.objects.filter(organization_id=user.organization_id, pk__in=ids)
        if access.may("view_stock", found.location_id)
    }
    for row in rows:
        item_id, _slash, variant_id = row["target"].partition("/")
        row["base_unit"] = base_units.get(item_id, "")
        for pick in row["picks"]:
            found = balances.get(pick["balance"])
            pick["label"] = _group_text(found.lot, found.expiry) if found else "Stock group"
            pick["held"] = found.quantity if found else None
        row["candidates"] = []
        if not row["basis"] or row["basis"] != _basis(row) or not item_id or not row["location"]:
            continue
        try:
            selection = allocation.suggest(
                user,
                operation="WITHDRAWAL",
                item_id=item_id,
                variant_id=variant_id or None,
                location_id=row["location"],
                quantity=allocation.MAX_QUANTITY,
                effective_at=as_of,
            )
        except (CommandRefused, CommandDenied, TypeError, ValueError):
            continue
        picked = {pick["balance"] for pick in row["picks"]}
        row["candidates"] = [
            (
                found.balance_id,
                f"{_group_text(found.lot, found.expiry)}: {found.quantity} {row['base_unit']}",
            )
            for found in selection.lines
            if found.balance_id not in picked
        ]
    return rows


def _editor(user, access, header, rows, lines=(), row=None, as_of=None):
    choices = _choices(user, access, lines, row)
    return {
        "header": header,
        "rows": _decorate(
            user,
            access,
            preserve_ambiguous_draft_choices(rows, lines, choices["ambiguous_target_labels"]),
            choices["base_units"],
            as_of,
        ),
        "row_count": len(rows),
        **choices,
    }


def _scan(user, rows, raw):
    """Fill a row from a scanned code; returns (rows, message, error)."""
    try:
        result = scanning.resolve(user, raw)
    except scanning.ScanError as error:
        return rows, None, SCAN_ERRORS.get(error.reason_code, SCAN_ERRORS["INVALID_CODE"])
    if result is None:
        return rows, None, "No item or location you may see has that code."
    if result.kind == "LOCATION":
        for number, row in enumerate(rows, start=1):
            if row["target"] and not row["location"]:
                row["location"] = str(result.location.pk)
                return rows, f"Row {number}: location set to {result.location.name}.", None
        return rows, None, "Scan an item first, then its location."
    item = result.item
    if item is None:
        return rows, None, "That code does not name an item."
    if item.kind != "INVENTORY" or item.tracking_mode != "CONSUMABLE":
        return rows, None, "Only consumable stock is withdrawn here."
    if (
        result.variant is None
        and CatalogVariant.objects.filter(organization_id=user.organization_id, item=item).exists()
    ):
        return rows, None, f"{item.name} has variants. Choose the variant in a row."
    target = str(item.pk) + (f"/{result.variant.pk}" if result.variant else "")
    empty = [
        index
        for index, found in enumerate(rows)
        if not (found["target"] or found["quantity"].strip())
    ]
    if not empty:
        rows.append(_blank())
        empty = [len(rows) - 1]
    number = empty[0] + 1
    row = rows[empty[0]]
    row["target"] = target
    row["quantity"] = "1"
    row["unit"] = str(result.unit_conversion.pk) if result.unit_conversion else ""
    if result.location is not None:
        row["location"] = str(result.location.pk)
    name = item_label(item, result.variant)
    return rows, f"Row {number}: {name} added. Check the quantity and location.", None


def _linked_new(request, user, link_id):
    """The new page for a draft linked to a problem (INT-3): it shows what the draft will start
    with and creates it on request; nothing posts (INT-4)."""
    try:
        found = withdrawals.linkable_deficiency(user.organization_id, link_id, user=user)
        plan = restocking.link_plan(user, found.pk) if found is not None else None
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("linked withdrawal form unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/withdrawal.html")
    if plan is None:
        raise Http404
    error, status = None, 200
    if request.method == "POST":
        if request.POST.get("action", "") != "link":
            error, status = INVALID_REQUEST, 400
        else:
            try:
                context = _context(user, _operation_id(request))
            except (CommandRefused, ValueError):
                error, status = INVALID_REQUEST, 400
            else:
                error, refused, result = _run(
                    request,
                    user,
                    lambda: withdrawals.create_withdrawal(
                        header=plan.header,
                        lines=plan.lines,
                        deficiency_id=str(found.pk),
                        **context,
                    ),
                    REFUSALS,
                )
                if refused == 403:
                    return _forbidden(request)
                if error is None:
                    target = reverse("inventory-withdrawal", args=[result.body["withdrawal_id"]])
                    return HttpResponseRedirect(target + "?saved=1")
                status = refused
    return render(
        request,
        "inventory/withdrawal.html",
        {
            "title": "New linked withdrawal",
            "link": {
                "deficiency": found,
                "problem_url": reverse("deficiencies-detail", args=[found.pk]),
                "vehicle": vehicle_labels(user.organization_id, [found.vehicle_id]).get(
                    str(found.vehicle_id), ""
                ),
                "described": plan.described,
                "seeds": [seed["mapped"] for seed in plan.seeds],
                "suggestion": plan.suggestion_text,
            },
            "operation_id": str(uuid.uuid4()),
            "error": error,
        },
        status=status,
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def withdrawal_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = withdrawals.Access(user)
        if not withdrawals.may_draft(access, set()):
            return _deny(request, user, "CREATE_INVENTORY_WITHDRAWAL")
        offered = withdrawals.vehicles_offered(user.organization_id)
        link_id = (
            request.POST.get("deficiency_id", "")
            if request.method == "POST"
            else request.GET.get("deficiency", "")
        )
        # TEN-7: with either module missing the link parameter is ignored (INT-1).
        linking = bool(link_id) and withdrawals.links_offered(user.organization_id)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("withdrawal form unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/withdrawal.html")
    if linking:
        return _linked_new(request, user, link_id)
    error, status, message = None, 200, None
    if request.method == "POST":
        action = request.POST.get("action", "")
        header = _header_form(request.POST)
        try:
            rows = _posted_rows(request.POST)
        except CommandRefused:
            rows = []
            error, status = INVALID_REQUEST, 400
        if error is None and action not in NEW_ACTIONS:
            # Only the editor's own buttons act; anything else changes nothing.
            error, status = INVALID_REQUEST, 400
        elif error is None and action == "more":
            rows = _blank_rows(rows, MORE_ROWS)
        elif error is None and action == "scan":
            try:
                rows, message, error = _scan(user, rows, request.POST.get("scan_code", ""))
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/withdrawal.html")
        elif error is None:
            try:
                context = _context(user, _operation_id(request))
                as_of = backdating_entry.as_of(request.POST)
                lines = _line_values(user, rows, as_of)
                values = _header_command(header, offered)
            except CommandRefused as refusal:
                error = backdating_entry.refusal_message(refusal, INVALID_REQUEST)
                status = 400
            except ValueError:
                error, status = INVALID_REQUEST, 400
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/withdrawal.html")
            else:
                error, refused, result = _run(
                    request,
                    user,
                    lambda: withdrawals.create_withdrawal(
                        header=values, lines=lines, as_of=as_of, **context
                    ),
                    REFUSALS,
                )
                if refused == 403:
                    return _forbidden(request)
                if error is None:
                    target = reverse("inventory-withdrawal", args=[result.body["withdrawal_id"]])
                    query = backdating_entry.as_of_query(request.POST)
                    return HttpResponseRedirect(f"{target}?saved=1{query}")
                status = refused
    else:
        header = {"destination": "AMBULANCE"}
        try:
            rows = _started_rows(stock_context.from_query(user, request.GET))
        except (DatabaseError, AuthorizationUnavailable, ValueError):
            logger.error("withdrawal form unavailable")
            return _unavailable(request, "inventory/withdrawal.html")
    fields = request.POST if request.method == "POST" else request.GET
    try:
        editor = _editor(user, access, header, rows, as_of=backdating_entry.shown_as_of(fields))
        may_manage = _may_manage_destinations(user)
        entry = backdating_entry.context(user, fields)
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("withdrawal form unavailable")
        return _unavailable(request, "inventory/withdrawal.html")
    return render(
        request,
        "inventory/withdrawal.html",
        {
            "title": "New withdrawal",
            "editing": True,
            "new": True,
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "message": message,
            "may_manage_destinations": may_manage,
            **editor,
            **entry,
        },
        status=status,
    )


# A withdrawal ---------------------------------------------------------------------------------


def _visible(user, access, withdrawal_id):
    """The withdrawal and its lines, if ``user`` may see it; otherwise not found (IAZ-5)."""
    try:
        withdrawal_id = canonical_id(withdrawal_id)
    except (TypeError, ValueError):
        raise Http404 from None
    row = (
        InventoryWithdrawal.objects.filter(organization_id=user.organization_id, pk=withdrawal_id)
        .select_related("custom_destination", "created_by")
        .first()
    )
    if row is None:
        raise Http404
    lines = list(
        InventoryWithdrawalLine.objects.filter(withdrawal=row)
        .select_related("item", "variant", "unit_conversion", "location")
        .prefetch_related("picks__balance")
        .order_by("line_number")
    )
    if not withdrawals.may_view(access, row.status, {str(line.location_id) for line in lines}):
        raise Http404
    vehicle_name = vehicle_labels(user.organization_id, [row.vehicle_id]).get(
        str(row.vehicle_id), ""
    )
    return _label(row, vehicle_name), lines


def _may_edit(access, row, lines):
    return row.status == "DRAFT" and withdrawals.may_draft(
        access, {str(line.location_id) for line in lines}
    )


def _shown_lines(access, row, lines):
    """Lines the user may see: all of a draft's, and a posted one's where they view stock."""
    if row.status == "DRAFT":
        shown = lines
    else:
        shown = [line for line in lines if access.may("view_stock", line.location_id)]
    for line in shown:
        line.ordered_picks = sorted(line.picks.all(), key=lambda pick: pick.pick_number)
        for pick in line.ordered_picks:
            pick.label = _group_text(pick.balance.lot, pick.balance.expiry)
    return shown


def _history(access, row):
    """The withdrawal's events, oldest first, each with its header and the lines the user may
    see: those at locations where they hold view stock, in every event and whatever the
    withdrawal's status (IAZ-5)."""
    events = list(
        InventoryWithdrawalEvent.objects.filter(withdrawal=row)
        .select_related("actor_user")
        .order_by("sequence")
    )
    org_id = row.organization_id
    ids = {
        "item": set(),
        "variant": set(),
        "unit": set(),
        "location": set(),
        "balance": set(),
        "custom": set(),
        "vehicle": set(),
    }
    for event in events:
        values = event.snapshot
        if values["custom_destination_id"]:
            ids["custom"].add(values["custom_destination_id"])
        if values["vehicle_id"]:
            ids["vehicle"].add(values["vehicle_id"])
        for line in values["lines"]:
            ids["item"].add(line["item_id"])
            ids["location"].add(line["location_id"])
            if line["variant_id"]:
                ids["variant"].add(line["variant_id"])
            if line["unit_conversion_id"]:
                ids["unit"].add(line["unit_conversion_id"])
            for pick in line["picks"]:
                ids["balance"].add(pick["balance_id"])

    def found(model, key):
        return {
            str(hit.pk): hit
            for hit in model.objects.filter(organization_id=org_id, pk__in=ids[key])
        }

    items = found(CatalogItem, "item")
    variants = found(CatalogVariant, "variant")
    unit_rows = found(UnitConversion, "unit")
    locations = found(StorageLocation, "location")
    balances = found(StockBalance, "balance")
    customs = found(InventoryDestination, "custom")
    vehicles = vehicle_contexts(org_id, ids["vehicle"])
    shown = []
    for event in events:
        values = event.snapshot
        lines = []
        for line in values["lines"]:
            location_id = line["location_id"]
            # Every snapshot is filtered, a draft's too: who may edit a draft may see its current
            # lines, not where its earlier lines were (IAZ-5, issue #610 review).
            if not access.may("view_stock", location_id):
                continue
            item = items.get(line["item_id"])
            variant = variants.get(line["variant_id"] or "")
            unit = unit_rows.get(line["unit_conversion_id"] or "")
            location = locations.get(location_id)
            picks = []
            for pick in line["picks"]:
                balance = balances.get(pick["balance_id"])
                picks.append(
                    {
                        "label": _group_text(balance.lot, balance.expiry)
                        if balance
                        else "Stock group",
                        "quantity": pick["quantity"],
                        "removed": pick["removed"],
                    }
                )
            lines.append(
                {
                    "number": line["line_number"],
                    "item": item_label(item, variant) if item else "",
                    "variant": "",
                    "quantity": line["quantity"],
                    "unit": unit.unit if unit else (item.base_unit if item else ""),
                    "base_quantity": line["base_quantity"],
                    "base_unit": item.base_unit if item else "",
                    "location": location.name if location else "",
                    "override": line["physical_override"],
                    "removed": line["removed"],
                    "overdrawn": line["overdrawn"],
                    "discrepancy_id": line["overdraw_discrepancy_id"],
                    "picks": picks,
                }
            )
        custom = customs.get(values["custom_destination_id"] or "")
        vehicle = vehicles.get(values["vehicle_id"] or "")
        shown.append(
            {
                "sequence": event.sequence,
                "label": EVENT_LABELS[event.event_type],
                "recorded_at": event.recorded_at,
                "actor": event.actor_user.display_name,
                "status": STATUS_LABELS[values["status"]],
                "destination": _destination_text(
                    values["destination"],
                    custom.name if custom else "",
                    vehicle.display_name if vehicle else "",
                    values["destination_text"],
                ),
                "notes": values["notes"],
                "lines": lines,
            }
        )
    return shown


def _command(request, user, row, offered, action):
    context = _context(user, _operation_id(request))
    revision = int(request.POST.get("revision") or 0)
    if action == "save":
        # A linked draft's vehicle is fixed (INT-3) and sent back as is, whether or not
        # vehicles are still offered (issue #610 review).
        header = _header_command(
            _header_form(request.POST), offered or row.deficiency_id is not None
        )
        as_of = backdating_entry.as_of(request.POST)
        values = _line_values(user, _posted_rows(request.POST), as_of)
        return lambda: withdrawals.update_withdrawal(
            withdrawal_id=str(row.pk),
            revision=revision,
            header=header,
            lines=values,
            as_of=as_of,
            **context,
        )
    if action == "post":
        return lambda: withdrawals.post_withdrawal(
            withdrawal_id=str(row.pk),
            revision=revision,
            **backdating_entry.entered(request.POST),
            **context,
        )
    if action == "discard":
        return lambda: withdrawals.discard_withdrawal(
            withdrawal_id=str(row.pk), revision=revision, **context
        )
    raise CommandRefused("INVALID_ACTION")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def withdrawal_detail(request, withdrawal_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status, message = None, 200, None
    rows = None
    header = None
    try:
        access = withdrawals.Access(user)
        row, lines = _visible(user, access, withdrawal_id)
        can_edit = _may_edit(access, row, lines)
        offered = withdrawals.vehicles_offered(user.organization_id)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("withdrawal unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/withdrawal.html")
    if request.method == "POST":
        action = request.POST.get("action", "")
        if not can_edit:
            return _forbidden(request)
        if action not in WITHDRAWAL_ACTIONS:
            # Only the page's own buttons act; anything else changes nothing.
            error, status = INVALID_REQUEST, 400
        elif action in ("more", "scan"):
            try:
                rows = _posted_rows(request.POST)
                header = _header_form(request.POST)
                if action == "more":
                    rows = _blank_rows(rows, MORE_ROWS)
                else:
                    rows, message, error = _scan(user, rows, request.POST.get("scan_code", ""))
            except CommandRefused:
                error, status = INVALID_REQUEST, 400
                rows = header = None
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/withdrawal.html")
        else:
            try:
                command = _command(request, user, row, offered, action)
            except CommandRefused as refusal:
                error = backdating_entry.refusal_message(refusal, INVALID_REQUEST)
                status = 400
                if action == "save" and error != INVALID_REQUEST:
                    # Keep what was entered, with the refused effective date and time.
                    try:
                        rows = _posted_rows(request.POST)
                        header = _header_form(request.POST)
                    except CommandRefused:
                        rows = header = None
            except ValueError:
                error, status = INVALID_REQUEST, 400
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/withdrawal.html")
            else:
                error, refused, _result = _run(request, user, command, REFUSALS)
                if refused == 403 and action == "post" and backdating_entry.backdated(request.POST):
                    error = backdating_entry.DENIED
                elif refused == 403:
                    return _forbidden(request)
                if error is None:
                    done = {"post": "posted", "discard": "discarded"}
                    target = reverse("inventory-withdrawal", args=[row.pk])
                    query = backdating_entry.as_of_query(request.POST) if action == "save" else ""
                    return HttpResponseRedirect(f"{target}?saved={done.get(action, '1')}{query}")
                status = refused
                if action == "save":
                    # Keep what was entered so it can be corrected.
                    rows = _posted_rows(request.POST)
                    header = _header_form(request.POST)
            try:
                row, lines = _visible(user, access, withdrawal_id)
                can_edit = _may_edit(access, row, lines)
            except (DatabaseError, AuthorizationUnavailable, ValueError):
                return _unavailable(request, "inventory/withdrawal.html")
    try:
        context = {
            "title": f"Withdrawal: {row.destination_label}",
            "row": row,
            "lines": _shown_lines(access, row, lines),
            "editing": can_edit,
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "message": message,
            "saved": request.GET.get("saved") if error is None and message is None else None,
        }
        # INT-3, TEN-7: the problem link is shown only while the agency has both modules, and
        # only to a user who may view problems (IAZ-5, the problem page's own rule).
        linked = (
            row.deficiency_id is not None
            and withdrawals.links_offered(user.organization_id)
            and withdrawals.may_view_problems(user)
        )
        linked_problem = (
            problem_contexts(user.organization_id, [row.deficiency_id]).get(str(row.deficiency_id))
            if linked
            else None
        )
        if linked_problem is not None:
            context["linked_problem"] = {
                "summary": linked_problem.summary,
                "url": reverse("deficiencies-detail", args=[row.deficiency_id]),
            }
        if can_edit:
            if rows is None:
                seeds = []
                if linked_problem is not None and not lines:
                    plan = restocking.link_plan(user, row.deficiency_id)
                    seeds = plan.seeds if plan is not None else []
                rows = _blank_rows([*seeds, *_saved_rows(lines)], EMPTY_ROWS)
            fields = request.POST if request.method == "POST" else request.GET
            as_of = backdating_entry.shown_as_of(fields)
            context.update(
                _editor(user, access, header or _header_of(row), rows, lines, row, as_of)
            )
            context["may_manage_destinations"] = _may_manage_destinations(user)
            context.update(backdating_entry.context(user, fields))
            # A linked draft keeps its problem's ambulance (INT-3).
            context["destination_fixed"] = row.deficiency_id is not None
        context["history"] = _history(access, row)
        if row.status == "POSTED":
            # MOV-9: returns of this withdrawal, which never change it (issue #593).
            from cya.inventory import return_views, returns

            context["may_return"] = returns.may_return(access)
            context["linked_returns"] = return_views.linked_returns(user, access, row)
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("withdrawal page unavailable")
        return _unavailable(request, "inventory/withdrawal.html")
    return render(request, "inventory/withdrawal.html", context, status=status)


# Custom destinations --------------------------------------------------------------------------


def _destinations_unavailable(request):
    return render(
        request,
        "inventory/destinations.html",
        {
            "title": "Destinations unavailable",
            "error": "The destinations could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _destination_command(request, user, action):
    context = _context(user, _operation_id(request))
    name = request.POST.get("name", "")
    order = _whole(request.POST.get("sort_order", "") or "0")
    if action == "create":
        return lambda: withdrawals.create_destination(name=name, sort_order=order, **context)
    if action == "update":
        revision = int(request.POST.get("revision", ""))
        # Exactly "1" or "0": a missing or malformed state never deactivates a destination.
        state = request.POST.get("active")
        if state not in ("1", "0"):
            raise ValueError("invalid active state")
        destination_id = request.POST.get("destination_id", "")
        return lambda: withdrawals.update_destination(
            destination_id=destination_id,
            revision=revision,
            name=name,
            active=state == "1",
            sort_order=order,
            **context,
        )
    raise ValueError("unknown action")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def destination_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not _may_manage_destinations(user):
            return _deny(request, user, "MANAGE_INVENTORY_DESTINATIONS")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("destinations unavailable (%s)", type(error).__name__)
        return _destinations_unavailable(request)
    error, status = None, 200
    form = {}
    failed_id = None
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            command = _destination_command(request, user, action)
        except (CommandRefused, ValueError):
            error, status = INVALID_REQUEST, 400
        else:
            error, refused, _result = _run(request, user, command, DESTINATION_REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(reverse("inventory-destinations") + "?saved=1")
            status = refused
        if action == "create":
            form = {
                "name": request.POST.get("name", ""),
                "sort_order": request.POST.get("sort_order", ""),
            }
        else:
            failed_id = request.POST.get("destination_id", "")
    try:
        rows = withdrawals.destinations(user.organization_id)
    except DatabaseError:
        logger.error("destinations unavailable")
        return _destinations_unavailable(request)
    return render(
        request,
        "inventory/destinations.html",
        {
            "title": "Withdrawal destinations",
            "rows": rows,
            "error": error,
            "form": form,
            "failed_id": failed_id,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )
