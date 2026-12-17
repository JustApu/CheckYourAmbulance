"""Transfer pages (SPEC 10.8 MOV-2, MOV-3, MOV-7, 10.7 LED-5, IAZ-1, IAZ-5; issue #591).

The list shows the drafts a user may edit and the posted or discarded transfers with an end where
they may view stock. A transfer the user may not see is not found (IAZ-5). Every change goes
through cya.inventory.transfers, which checks the grants again.

The header names the source and the destination. A line names what moves and how much; its
**stock groups** at the source are confirmed by the user (MOV-2). When a line is saved for the
first time, or its item, quantity, unit or the source changed, the page fills its groups from the
FEFO/FIFO suggestion (``allocation.suggest``), the same base quantity the service computes. On a
saved draft each group's quantity can be changed (zero removes it) and another group at the source
added. A draft holds nothing (LED-5). A refused list or new transfer page is audited (section
3.4); reading is not.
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
from cya.inventory import allocation, ledger, scanning, stock, transfers, units
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    InventoryTransfer,
    InventoryTransferEvent,
    InventoryTransferLine,
    StockBalance,
    StorageLocation,
    UnitConversion,
)
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
EMPTY_ROWS = 5
MORE_ROWS = 5
STATUS_LABELS = {"DRAFT": "Draft", "POSTED": "Posted", "DISCARDED": "Discarded"}
EVENT_LABELS = {
    "CREATED": "Created",
    "UPDATED": "Saved",
    "DISCARDED": "Discarded",
    "POSTED": "Posted",
}
NEW_ACTIONS = frozenset({"save", "more", "scan"})
TRANSFER_ACTIONS = frozenset({"save", "more", "scan", "post", "discard"})
FILTERS = {"drafts": "DRAFT", "posted": "POSTED", "discarded": "DISCARDED"}
WHOLE = re.compile(r"^-?[0-9]{1,12}$")
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
REFUSALS = {
    "TRANSFER_NOT_FOUND": "That transfer was not found.",
    "TRANSFER_NOT_DRAFT": "This transfer is no longer a draft.",
    "STALE_REVISION": "Someone changed this transfer. Review the latest details and try again.",
    "TRANSFER_HAS_NO_LINES": "Add at least one line before posting.",
    "INVALID_TRANSFER": "The transfer details were not valid.",
    "SOURCE_REQUIRED": "Choose the location the stock moves from.",
    "DESTINATION_REQUIRED": "Choose the location the stock moves to.",
    "TRANSFER_SAME_LOCATION": "Choose two different locations.",
    "INVALID_NOTES": "Enter notes of up to 2,000 characters.",
    "INVALID_LINES": "A transfer has at most 50 lines.",
    "INVALID_LINE": "A line was not valid. Choose an item on every line you fill.",
    "INVALID_QUANTITY": "Enter each quantity as a whole number greater than zero.",
    "INVALID_PICKS": "A line's stock groups were not valid. Reload the page and try again.",
    "ITEM_NOT_FOUND": "Choose an item on every line you fill.",
    "VARIANT_NOT_FOUND": "A variant was not found for its item.",
    "UNIT_NOT_FOUND": "A unit was not found.",
    "CATALOG_ITEM_NOT_FOUND": "An item was not found in the catalog.",
    "CATALOG_VARIANT_NOT_FOUND": "A variant was not found for its item.",
    "VARIANT_REQUIRED": "Choose a variant for an item that has variants.",
    "ITEM_NOT_STOCKED": "Only inventory items are transferred.",
    "ITEM_IS_ASSET": "Individually tracked property is not transferred as stock.",
    "UNIT_NOT_AVAILABLE": "A unit is not available for its item.",
    "LOCATION_NOT_FOUND": "A location was not found.",
    "LOCATION_RETIRED": "A location is retired.",
    "LOCATION_NOT_POSTABLE": "An in-transit location is not used for an immediate transfer.",
    "LOCATION_QUARANTINED": "Stock in quarantine moves only with adjust permission there.",
    "STOCK_GROUP_NOT_FOUND": "A stock group is no longer at the source. Choose another group.",
    "DUPLICATE_STOCK_GROUP": "A stock group is named twice. Combine its quantities.",
    "INSUFFICIENT_STOCK": "A stock group holds less than the quantity confirmed from it.",
    "SELECTION_EXCEEDS_REQUEST": "A line's groups add up to more than the quantity moved.",
    "SELECTION_REQUIRED": "Confirm the stock groups moved on every line.",
    "SELECTION_SHORT": (
        "A line's groups add up to less than the quantity moved. A transfer moves only stock "
        "that is recorded at the source."
    ),
    "STOCK_EXPIRED": "Expired stock moves only into a quarantine location.",
    "STOCK_HELD": "A stock group is held and cannot be moved.",
    "STOCK_NOT_USABLE": "A stock group cannot be moved to that destination.",
    "TOO_MANY_STOCK_GROUPS": "There are too many stock groups to move in one transfer.",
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
            "title": "Transfers unavailable",
            "error": "Transfers could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _label(row):
    row.route_label = f"{row.source_location.name} to {row.destination_location.name}"
    row.status_label = STATUS_LABELS[row.status]
    return row


def _may_transfer(user, access):
    """Manage stock somewhere, or at the agency root before any location exists (IAZ-1)."""
    return access.anywhere("manage_stock") or stock.allowed_at_root(user, "manage_stock")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def transfer_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = transfers.Access(user)
        may_transfer = _may_transfer(user, access)
        if not (
            may_transfer
            or access.anywhere("view_stock")
            or stock.allowed_at_root(user, "view_stock")
        ):
            return _deny(request, user, "VIEW_INVENTORY_TRANSFERS")
        shown = request.GET.get("show", "drafts")
        if shown not in FILTERS:
            shown = "drafts"
        rows, more = transfers.visible_transfers(user, FILTERS[shown])
        rows = [_label(row) for row in rows]
        creators = {
            str(found.pk): found.display_name
            for found in User.objects.filter(
                organization_id=user.organization_id, pk__in={row.created_by_id for row in rows}
            )
        }
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("transfer list unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/transfers.html")
    for row in rows:
        row.creator_name = creators.get(str(row.created_by_id), "")
    return render(
        request,
        "inventory/transfers.html",
        {
            "title": "Transfers",
            "rows": rows,
            "more": more,
            "shown": shown,
            "may_transfer": may_transfer,
        },
    )


# Forms ----------------------------------------------------------------------------------------


def _choices(user, access, lines=(), row=None):
    """What the editor offers: stocked targets, units and the locations at each end."""
    org_id = user.organization_id
    named_items = {str(line.item_id) for line in lines}
    named_variants = {str(line.variant_id) for line in lines if line.variant_id}
    named_units = {str(line.unit_conversion_id) for line in lines if line.unit_conversion_id}
    items = [
        item
        for item in CatalogItem.objects.filter(organization_id=org_id, kind="INVENTORY")
        .exclude(tracking_mode="INDIVIDUAL")
        .order_by("name", "internal_id")
        if item.active or str(item.pk) in named_items
    ]
    variants = {}
    for variant in CatalogVariant.objects.filter(organization_id=org_id, item__in=items).order_by(
        "internal_id"
    ):
        variants.setdefault(variant.item_id, []).append(variant)
    targets = []
    for item in items:
        if item.pk in variants:
            for variant in variants[item.pk]:
                if variant.active or str(variant.pk) in named_variants:
                    targets.append(
                        (f"{item.pk}/{variant.pk}", f"{item.name} — {variant.internal_id}")
                    )
        else:
            targets.append((str(item.pk), f"{item.name} ({item.internal_id})"))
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
    current = {str(row.source_location_id), str(row.destination_location_id)} if row else set()
    sources, destinations = [], []
    for found in StorageLocation.objects.filter(organization_id=org_id).order_by("name", "id"):
        key = str(found.pk)
        postable = found.state == "ACTIVE" and found.kind != "IN_TRANSIT"
        label = found.name + (" (quarantine)" if found.kind == "QUARANTINE" else "")
        if (
            postable
            and access.may("manage_stock", key)
            and access.may("view_stock", key)
            and (found.kind != "QUARANTINE" or access.may("adjust", key))
        ) or key in current:
            sources.append((key, label))
        if (postable and access.may("manage_stock", key)) or key in current:
            destinations.append((key, label))
    return {
        "targets": targets,
        "base_units": {str(item.pk): item.base_unit for item in items},
        "units": unit_choices,
        "sources": sources,
        "destinations": destinations,
    }


def _header_form(post):
    """The header as entered, to show it again."""
    return {
        field: post.get(field, "")
        for field in ("source_location_id", "destination_location_id", "notes")
    }


def _header_command(form):
    return {
        "source_location_id": form["source_location_id"] or None,
        "destination_location_id": form["destination_location_id"] or None,
        "notes": form["notes"],
    }


def _header_of(row):
    return {
        "source_location_id": str(row.source_location_id),
        "destination_location_id": str(row.destination_location_id),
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


def _basis(row, source):
    """What a line's confirmed groups were chosen for; a change re-suggests them."""
    return "|".join((row["target"], row["quantity"].strip(), row["unit"], source))


def _blank():
    return {"target": "", "quantity": "", "unit": "", "basis": "", "picks": [], "override": False}


def _posted_rows(post):
    """The editor's rows as entered, to show them again."""
    rows = []
    for index in range(_count(post, "row_count", transfers.MAX_LINES + MORE_ROWS)):
        prefix = f"line-{index}-"
        row = {
            field: post.get(prefix + field, "") for field in ("target", "quantity", "unit", "basis")
        }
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


def _suggested_picks(user, header, line):
    """The suggestion for a line, in base units as the service computes them; none on error.

    Where the usable stock falls short, the other groups this move may take fill the rest in the
    same order (LOT-3): quarantined stock leaving a quarantine source, and expired stock going
    into a quarantine destination, which a suggestion never holds (LOT-4). An error is left to the
    service, which refuses the line with its reason.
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
        where = {
            "operation": "TRANSFER",
            "item_id": line["item_id"],
            "variant_id": line["variant_id"],
            "location_id": header["source_location_id"],
            "destination_location_id": header["destination_location_id"],
        }
        selection = allocation.suggest(user, quantity=base, **where)
        picks = [
            {"balance_id": found.balance_id, "quantity": found.quantity}
            for found in selection.lines
        ]
        remaining = selection.shortfall
        if remaining > 0:
            taken = {pick["balance_id"] for pick in picks}
            for found in allocation.choices(user, **where):
                if remaining <= 0:
                    break
                if found.balance_id in taken:
                    continue
                quantity = min(remaining, found.quantity)
                picks.append({"balance_id": found.balance_id, "quantity": quantity})
                remaining -= quantity
    except (CommandRefused, CommandDenied, TypeError, ValueError):
        return []
    return picks


def _line_values(user, header, rows):
    """The filled rows as command lines; a row with no item and no quantity is skipped.

    A row whose groups were chosen for what it still says, at the same source, keeps them (a zero
    quantity removes one); otherwise its groups are the suggestion for it now (MOV-2).
    """
    source = header["source_location_id"] or ""
    lines = []
    for row in rows:
        if not (row["target"].strip() or row["quantity"].strip()):
            continue
        item_id, _slash, variant_id = row["target"].partition("/")
        line = {
            "item_id": item_id or None,
            "variant_id": variant_id or None,
            "quantity": _whole(row["quantity"]),
            "unit_conversion_id": row["unit"] or None,
        }
        if row["basis"] and row["basis"] == _basis(row, source) and not row.get("resuggest"):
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
            line["picks"] = _suggested_picks(user, header, line)
        lines.append(line)
    return lines


def _saved_rows(row, lines):
    rows = []
    for line in lines:
        found = {
            "target": str(line.item_id) + (f"/{line.variant_id}" if line.variant_id else ""),
            "quantity": str(line.quantity),
            "unit": str(line.unit_conversion_id or ""),
            "override": line.physical_override,
            "picks": [
                {"balance": str(pick.balance_id), "quantity": str(pick.quantity)}
                for pick in sorted(line.picks.all(), key=lambda pick: pick.pick_number)
            ],
        }
        found["basis"] = _basis(found, str(row.source_location_id))
        rows.append(found)
    return rows


def _blank_rows(rows, count):
    return [*rows, *(_blank() for _ in range(count))]


def _group_text(lot, expiry):
    return f"Lot {lot or 'none'}, expires {expiry.isoformat() if expiry else 'unknown'}"


def _decorate(user, access, header, rows, base_units):
    """Each row's groups described, and the other groups at the source it may take from (MOV-2).

    Only groups at a location where the user may view stock are described (IAZ-5).
    """
    source = header.get("source_location_id") or ""
    destination = header.get("destination_location_id") or ""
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
        if (
            not row["basis"]
            or row["basis"] != _basis(row, source)
            or not item_id
            or not source
            or not destination
        ):
            continue
        try:
            found_groups = allocation.choices(
                user,
                operation="TRANSFER",
                item_id=item_id,
                variant_id=variant_id or None,
                location_id=source,
                destination_location_id=destination,
            )
        except (CommandRefused, CommandDenied, TypeError, ValueError):
            continue
        picked = {pick["balance"] for pick in row["picks"]}
        # Every group this move may take, the unusable ones it allows named as such (LOT-3).
        row["candidates"] = [
            (
                found.balance_id,
                f"{_group_text(found.lot, found.expiry)}: {found.quantity} {row['base_unit']}"
                + "".join(
                    f" ({stock.REASON_LABELS[reason].lower()})" for reason in found.unusable_reasons
                ),
            )
            for found in found_groups
            if found.balance_id not in picked
        ]
    return rows


def _editor(user, access, header, rows, lines=(), row=None):
    choices = _choices(user, access, lines, row)
    return {
        "header": header,
        "rows": _decorate(user, access, header, rows, choices["base_units"]),
        "row_count": len(rows),
        **choices,
    }


def _scan(user, header, rows, raw):
    """Fill a row, or an empty end of the transfer, from a scanned code; returns
    (header, rows, message, error)."""
    try:
        result = scanning.resolve(user, raw)
    except scanning.ScanError as error:
        return header, rows, None, SCAN_ERRORS.get(error.reason_code, SCAN_ERRORS["INVALID_CODE"])
    if result is None:
        return header, rows, None, "No item or location you may see has that code."
    if result.kind == "LOCATION":
        for field, name in (("source_location_id", "From"), ("destination_location_id", "To")):
            if not header.get(field):
                header[field] = str(result.location.pk)
                return header, rows, f"{name}: {result.location.name}.", None
        return header, rows, None, "Both locations are chosen. Change them in the lists."
    item = result.item
    if item is None:
        return header, rows, None, "That code does not name an item."
    if item.kind != "INVENTORY" or item.tracking_mode == "INDIVIDUAL":
        return header, rows, None, "Only stocked items that are not tracked one by one move here."
    if (
        result.variant is None
        and CatalogVariant.objects.filter(organization_id=user.organization_id, item=item).exists()
    ):
        return header, rows, None, f"{item.name} has variants. Choose the variant in a row."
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
    name = item.name + (f" — {result.variant.internal_id}" if result.variant else "")
    return header, rows, f"Row {number}: {name} added. Check the quantity.", None


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def transfer_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = transfers.Access(user)
        if not access.anywhere("manage_stock"):
            return _deny(request, user, "CREATE_INVENTORY_TRANSFER")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("transfer form unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/transfer.html")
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
                header, rows, message, error = _scan(
                    user, header, rows, request.POST.get("scan_code", "")
                )
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/transfer.html")
        elif error is None:
            try:
                context = _context(user, _operation_id(request))
                values = _header_command(header)
                lines = _line_values(user, values, rows)
            except (CommandRefused, ValueError):
                error, status = INVALID_REQUEST, 400
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/transfer.html")
            else:
                error, refused, result = _run(
                    request,
                    user,
                    lambda: transfers.create_transfer(header=values, lines=lines, **context),
                    REFUSALS,
                )
                if refused == 403:
                    return _forbidden(request)
                if error is None:
                    target = reverse("inventory-transfer", args=[result.body["transfer_id"]])
                    return HttpResponseRedirect(target + "?saved=1")
                status = refused
    else:
        header = {}
        rows = _blank_rows([], EMPTY_ROWS)
    try:
        editor = _editor(user, access, header, rows)
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("transfer form unavailable")
        return _unavailable(request, "inventory/transfer.html")
    return render(
        request,
        "inventory/transfer.html",
        {
            "title": "New transfer",
            "editing": True,
            "new": True,
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "message": message,
            **editor,
        },
        status=status,
    )


# A transfer -----------------------------------------------------------------------------------


def _visible(user, access, transfer_id):
    """The transfer and its lines, if ``user`` may see it; otherwise not found (IAZ-5)."""
    try:
        transfer_id = canonical_id(transfer_id)
    except (TypeError, ValueError):
        raise Http404 from None
    row = (
        InventoryTransfer.objects.filter(organization_id=user.organization_id, pk=transfer_id)
        .select_related("source_location", "destination_location", "created_by")
        .first()
    )
    if row is None or not transfers.may_view(access, row):
        raise Http404
    lines = list(
        InventoryTransferLine.objects.filter(transfer=row)
        .select_related("item", "variant", "unit_conversion")
        .prefetch_related("picks__balance")
        .order_by("line_number")
    )
    return _label(row), lines


def _may_edit(access, row):
    return row.status == "DRAFT" and transfers.may_view(access, row)


def _shown_lines(lines):
    for line in lines:
        line.ordered_picks = sorted(line.picks.all(), key=lambda pick: pick.pick_number)
        for pick in line.ordered_picks:
            pick.label = _group_text(pick.balance.lot, pick.balance.expiry)
    return lines


def _history(row, access):
    """The transfer's events, oldest first, each with its header and lines.

    Within one event every line moves between that event's two ends, so a viewer who may view
    stock at either end sees all of it. A draft's ends can change, so an earlier event may name
    other ends: one at locations where the viewer may view stock at neither end shows only who
    changed what when, without its ends, notes or lines (IAZ-5)."""
    events = list(
        InventoryTransferEvent.objects.filter(transfer=row)
        .select_related("actor_user")
        .order_by("sequence")
    )
    org_id = row.organization_id
    ids = {"item": set(), "variant": set(), "unit": set(), "location": set(), "balance": set()}
    for event in events:
        values = event.snapshot
        ids["location"].update((values["source_location_id"], values["destination_location_id"]))
        for line in values["lines"]:
            ids["item"].add(line["item_id"])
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
    shown = []
    for event in events:
        values = event.snapshot
        entry = {
            "sequence": event.sequence,
            "label": EVENT_LABELS[event.event_type],
            "recorded_at": event.recorded_at,
            "actor": event.actor_user.display_name,
            "status": STATUS_LABELS[values["status"]],
        }
        if not (
            access.may("view_stock", values["source_location_id"])
            or access.may("view_stock", values["destination_location_id"])
        ):
            shown.append({**entry, "withheld": True})
            continue
        lines = []
        for line in values["lines"]:
            item = items.get(line["item_id"])
            variant = variants.get(line["variant_id"] or "")
            unit = unit_rows.get(line["unit_conversion_id"] or "")
            picks = []
            for pick in line["picks"]:
                balance = balances.get(pick["balance_id"])
                picks.append(
                    {
                        "label": _group_text(balance.lot, balance.expiry)
                        if balance
                        else "Stock group",
                        "quantity": pick["quantity"],
                    }
                )
            lines.append(
                {
                    "number": line["line_number"],
                    "item": item.name if item else "",
                    "variant": variant.internal_id if variant else "",
                    "quantity": line["quantity"],
                    "unit": unit.unit if unit else (item.base_unit if item else ""),
                    "base_quantity": line["base_quantity"],
                    "base_unit": item.base_unit if item else "",
                    "override": line["physical_override"],
                    "picks": picks,
                }
            )
        source = locations.get(values["source_location_id"])
        destination = locations.get(values["destination_location_id"])
        shown.append(
            {
                **entry,
                "withheld": False,
                "source": source.name if source else "",
                "destination": destination.name if destination else "",
                "notes": values["notes"],
                "lines": lines,
            }
        )
    return shown


def _command(request, user, row, action):
    context = _context(user, _operation_id(request))
    revision = int(request.POST.get("revision") or 0)
    if action == "save":
        header = _header_command(_header_form(request.POST))
        values = _line_values(user, header, _posted_rows(request.POST))
        return lambda: transfers.update_transfer(
            transfer_id=str(row.pk), revision=revision, header=header, lines=values, **context
        )
    if action == "post":
        return lambda: transfers.post_transfer(
            transfer_id=str(row.pk), revision=revision, **context
        )
    if action == "discard":
        return lambda: transfers.discard_transfer(
            transfer_id=str(row.pk), revision=revision, **context
        )
    raise CommandRefused("INVALID_ACTION")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def transfer_detail(request, transfer_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status, message = None, 200, None
    rows = None
    header = None
    try:
        access = transfers.Access(user)
        row, lines = _visible(user, access, transfer_id)
        can_edit = _may_edit(access, row)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("transfer unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/transfer.html")
    if request.method == "POST":
        action = request.POST.get("action", "")
        if not can_edit:
            return _forbidden(request)
        if action not in TRANSFER_ACTIONS:
            # Only the page's own buttons act; anything else changes nothing.
            error, status = INVALID_REQUEST, 400
        elif action in ("more", "scan"):
            try:
                rows = _posted_rows(request.POST)
                header = _header_form(request.POST)
                if action == "more":
                    rows = _blank_rows(rows, MORE_ROWS)
                else:
                    header, rows, message, error = _scan(
                        user, header, rows, request.POST.get("scan_code", "")
                    )
            except CommandRefused:
                error, status = INVALID_REQUEST, 400
                rows = header = None
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/transfer.html")
        else:
            try:
                command = _command(request, user, row, action)
            except (CommandRefused, ValueError):
                error, status = INVALID_REQUEST, 400
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/transfer.html")
            else:
                error, refused, _result = _run(request, user, command, REFUSALS)
                if refused == 403:
                    return _forbidden(request)
                if error is None:
                    done = {"post": "posted", "discard": "discarded"}
                    target = reverse("inventory-transfer", args=[row.pk])
                    return HttpResponseRedirect(f"{target}?saved={done.get(action, '1')}")
                status = refused
                if action == "save":
                    # Keep what was entered so it can be corrected.
                    rows = _posted_rows(request.POST)
                    header = _header_form(request.POST)
            try:
                row, lines = _visible(user, access, transfer_id)
                can_edit = _may_edit(access, row)
            except (DatabaseError, AuthorizationUnavailable, ValueError):
                return _unavailable(request, "inventory/transfer.html")
    try:
        context = {
            "title": f"Transfer: {row.route_label}",
            "row": row,
            "lines": _shown_lines(lines),
            "editing": can_edit,
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "message": message,
            "saved": request.GET.get("saved") if error is None and message is None else None,
        }
        if can_edit:
            if rows is None:
                rows = _blank_rows(_saved_rows(row, lines), EMPTY_ROWS)
            context.update(_editor(user, access, header or _header_of(row), rows, lines, row))
        context["history"] = _history(row, access)
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("transfer page unavailable")
        return _unavailable(request, "inventory/transfer.html")
    return render(request, "inventory/transfer.html", context, status=status)
