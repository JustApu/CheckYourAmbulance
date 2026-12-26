"""Transfer pages (SPEC 10.8 MOV-2, MOV-3, MOV-7, MOV-8, 10.7 LED-5, IAZ-1, IAZ-5; issues #591,
#592).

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

A draft is either moved now (posted) or sent in two stages (MOV-8): dispatched from the source
into an in-transit location of its own, then received at the destination, perhaps in parts and by
someone else, or closed short. A two-stage draft needs rights only at the source, so it may name
any active location as its destination. Once dispatched, the transfer page needs view stock at
both ends like any other; a user who manages stock at the destination sees only the incoming
delivery, with its source and dispatcher, on its receive page (OQ-108).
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
    ledger,
    scanning,
    stock,
    stock_context,
    transaction_views,
    transfers,
    units,
)
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.item_labels import (
    ItemChoice,
    choice_options,
    item_label,
    preserve_ambiguous_draft_choices,
)
from cya.inventory.models import (
    TRANSFER_DISPATCHED_STATUSES,
    CatalogItem,
    CatalogVariant,
    InventoryTransfer,
    InventoryTransferEvent,
    InventoryTransferLine,
    InventoryTransferReceipt,
    InventoryTransferShortfall,
    StockBalance,
    StorageLocation,
    UnitConversion,
)
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
EMPTY_ROWS = 5
MORE_ROWS = 5
STATUS_LABELS = {
    "DRAFT": "Draft",
    "POSTED": "Posted",
    "DISCARDED": "Discarded",
    "IN_TRANSIT": "In transit",
    "RECEIVED": "Received",
    "CLOSED": "Closed short",
}
EVENT_LABELS = {
    "CREATED": "Created",
    "UPDATED": "Saved",
    "DISCARDED": "Discarded",
    "POSTED": "Posted",
    "DISPATCHED": "Dispatched",
    "RECEIVED": "Received",
    "CLOSED": "Closed short",
}
MODES = (("IMMEDIATE", "Move it now"), ("TWO_STAGE", "Send it in two stages"))
NEW_ACTIONS = frozenset({"save", "more", "scan"})
TRANSFER_ACTIONS = frozenset({"save", "more", "scan", "post", "dispatch", "discard"})
RECEIVE_ACTIONS = frozenset({"receive", "close"})
# Receive-page refusals that only say what was entered is wrong: 400, as for a malformed form. A
# stale revision or a race stays 409.
RECEIVE_FORM_REFUSALS = frozenset(
    {
        "INVALID_RECEIPT",
        "INVALID_QUANTITY",
        "INVALID_NOTES",
        "RECEIPT_EXCEEDS_TRANSIT",
        "NOTHING_RECEIVED",
        "CLOSE_REASON_REQUIRED",
        "INVALID_CLOSE_REASON",
        "INVALID_EFFECTIVE_AT",
        "EFFECTIVE_AT_IN_FUTURE",
        "BACKDATING_REASON_REQUIRED",
        "INVALID_REASON",
        "EFFECTIVE_BEFORE_DISPATCH",
        "EFFECTIVE_BEFORE_RECEIPT",
    }
)
FILTERS = {
    "drafts": "DRAFT",
    "in_transit": "IN_TRANSIT",
    "posted": "POSTED",
    "received": "RECEIVED",
    "closed": "CLOSED",
    "discarded": "DISCARDED",
}
DESTINATION_NOT_MANAGED = (
    "You do not manage stock at that destination. Send the stock in two stages, so that someone "
    "who manages stock there receives it, or choose another destination."
)
WHOLE = re.compile(r"^-?[0-9]{1,12}$")
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
REFUSALS = {
    **backdating_entry.REFUSALS,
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
    "LOCATION_NOT_POSTABLE": "An in-transit location is not a transfer's source or destination.",
    "LOCATION_IN_TRANSIT": "An in-transit location is changed only by its transfer.",
    "LOCATION_QUARANTINED": "Stock in quarantine moves only with adjust permission there.",
    "STOCK_GROUP_NOT_FOUND": "A stock group is no longer at the source. Choose another group.",
    "DUPLICATE_STOCK_GROUP": "A stock group is named twice. Combine its quantities.",
    "INSUFFICIENT_STOCK": (
        "A stock group holds less than the quantity confirmed from it, now or, for a backdated "
        "posting, at some time since."
    ),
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
    "INVALID_TRANSFER_MODE": "Choose whether to move the stock now or send it in two stages.",
    "TRANSFER_IS_TWO_STAGE": "This transfer is sent in two stages. Dispatch it instead.",
    "TRANSFER_NOT_TWO_STAGE": "This transfer moves the stock now. Post it instead.",
    "TRANSFER_NOT_IN_TRANSIT": "This transfer is no longer in transit.",
    "INVALID_RECEIPT": "The receipt was not valid. Reload the page and try again.",
    "RECEIPT_EXCEEDS_TRANSIT": "A quantity is more than what is still in transit for that group.",
    "NOTHING_RECEIVED": "Enter a quantity above zero for at least one group.",
    "CLOSE_REASON_REQUIRED": "Say why the rest will not arrive.",
    "INVALID_CLOSE_REASON": "Enter a reason of up to 2,000 characters.",
    "NOTHING_IN_TRANSIT": "Nothing is left in transit to write off.",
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
        show_archived = request.GET.get("archived") == "1"
        rows, more = transfers.visible_transfers(user, FILTERS[shown], show_archived=show_archived)
        # The list shows the posting, or for a two-stage transfer the dispatch.
        rows = backdating_entry.mark_backdated(
            [_label(row) for row in rows],
            lambda row: row.posted_transaction_id or row.dispatch_transaction_id,
        )
        deliveries, more_deliveries = transfers.incoming_transfers(user)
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
            "show_archived": show_archived,
            "may_transfer": may_transfer,
            "deliveries": deliveries,
            "more_deliveries": more_deliveries,
            "dispatched": request.GET.get("dispatched") == "1",
            "received": request.GET.get("received") == "1",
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
        if postable or key in current:
            # Any active location may receive a two-stage transfer; a move now needs manage
            # stock there too (MOV-7, MOV-8).
            managed = postable and access.may("manage_stock", key)
            destinations.append((key, label if managed else f"{label} (two stages only)"))
    return {
        "targets": targets,
        "ambiguous_targets": ambiguous_targets,
        "ambiguous_target_labels": ambiguous_target_labels,
        "base_units": {str(item.pk): item.base_unit for item in items},
        "units": unit_choices,
        "sources": sources,
        "destinations": destinations,
    }


def _header_form(post):
    """The header as entered, to show it again."""
    return {
        field: post.get(field, "")
        for field in ("source_location_id", "destination_location_id", "notes", "mode")
    }


def _header_command(form):
    return {
        "source_location_id": form["source_location_id"] or None,
        "destination_location_id": form["destination_location_id"] or None,
        "notes": form["notes"],
        "mode": form.get("mode") or "IMMEDIATE",
    }


def _header_of(row):
    return {
        "source_location_id": str(row.source_location_id),
        "destination_location_id": str(row.destination_location_id),
        "notes": row.notes,
        "mode": row.mode,
    }


def _operation(header):
    """The allocation operation a draft's groups are chosen for: a two-stage draft needs no
    rights at its destination (MOV-8)."""
    return "TRANSFER_DISPATCH" if header.get("mode") == "TWO_STAGE" else "TRANSFER"


def _destination_refused(access, values):
    """A move now to a destination the user does not manage, said plainly before the service
    denies it."""
    destination = values["destination_location_id"]
    if values["mode"] != "IMMEDIATE" or not destination:
        return False
    try:
        return not access.may("manage_stock", canonical_id(destination))
    except (TypeError, ValueError):
        return False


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


def _suggested_picks(user, header, line, as_of=None):
    """The suggestion for a line, in base units as the service computes them; none on error.

    Where the usable stock falls short, the other groups this move may take fill the rest in the
    same order (LOT-3): quarantined stock leaving a quarantine source, and expired stock going
    into a quarantine destination, which a suggestion never holds (LOT-4). An error is left to the
    service, which refuses the line with its reason. Expiry is judged as of ``as_of`` when the
    draft is chosen for an earlier posting (LCR-3).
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
            "operation": _operation(header),
            "item_id": line["item_id"],
            "variant_id": line["variant_id"],
            "location_id": header["source_location_id"],
            "destination_location_id": header["destination_location_id"],
            "effective_at": as_of,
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


def _line_values(user, header, rows, as_of=None):
    """The filled rows as command lines; a row with no item and no quantity is skipped.

    A row whose groups were chosen for what it still says, at the same source, keeps them (a zero
    quantity removes one); otherwise its groups are the suggestion for it now, or as of ``as_of``
    (MOV-2, LCR-3).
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
            line["picks"] = stock_context.chosen_picks(user, line, row, source)
            if line["picks"] is None:
                line["picks"] = _suggested_picks(user, header, line, as_of)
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


def _prefill(query):
    """A new transfer started from a replenishment suggestion (RPL-3, issue #600): its source,
    destination and one row, shown for the user to check and save. Nothing is saved, and a value
    that is not valid is left out; saving checks everything again."""

    def valid(value):
        try:
            return canonical_id(value) if value else None
        except (TypeError, ValueError):
            return None

    header = {}
    for field, key in (
        ("source_location_id", "source"),
        ("destination_location_id", "destination"),
    ):
        value = valid(query.get(key))
        if value:
            header[field] = value
    rows = []
    item_id, _slash, variant_id = query.get("target", "").partition("/")
    item_id, quantity = valid(item_id), query.get("quantity", "").strip()
    if item_id and (not variant_id or valid(variant_id)) and re.match(r"^[0-9]{1,12}$", quantity):
        row = _blank()
        row["target"] = item_id + (f"/{valid(variant_id)}" if variant_id else "")
        row["quantity"] = quantity
        rows.append(row)
    return header, _blank_rows(rows, EMPTY_ROWS - len(rows))


def _started_rows(started, rows):
    """``rows`` with the first filled with what the user chose on the stock page (issue #796)."""
    if not started.item_id:
        return rows
    return [{**_blank(), "target": started.target, **started.group_fields()}, *rows[1:]]


def _group_text(lot, expiry):
    return f"Lot {lot or 'none'}, expires {expiry.isoformat() if expiry else 'unknown'}"


def _decorate(user, access, header, rows, base_units, as_of=None):
    """Each row's groups described, and the other groups at the source it may take from (MOV-2),
    as of ``as_of`` when the draft is chosen for an earlier posting (LCR-3).

    Only groups at a location where the user may view stock are described (IAZ-5).
    """
    stock_context.describe_groups(user, rows)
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
                operation=_operation(header),
                item_id=item_id,
                variant_id=variant_id or None,
                location_id=source,
                destination_location_id=destination,
                effective_at=as_of,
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


def _editor(user, access, header, rows, lines=(), row=None, as_of=None):
    choices = _choices(user, access, lines, row)
    return {
        "header": header,
        "rows": _decorate(
            user,
            access,
            header,
            preserve_ambiguous_draft_choices(rows, lines, choices["ambiguous_target_labels"]),
            choices["base_units"],
            as_of,
        ),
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
    name = item_label(item, result.variant)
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
                as_of = backdating_entry.as_of(request.POST)
                lines = _line_values(user, values, rows, as_of)
            except CommandRefused as refusal:
                error = backdating_entry.refusal_message(refusal, INVALID_REQUEST)
                status = 400
            except ValueError:
                error, status = INVALID_REQUEST, 400
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/transfer.html")
            else:
                if _destination_refused(access, values):
                    error, status = DESTINATION_NOT_MANAGED, 400
                else:
                    error, refused, result = _run(
                        request,
                        user,
                        lambda: transfers.create_transfer(
                            header=values, lines=lines, as_of=as_of, **context
                        ),
                        REFUSALS,
                    )
                    if refused == 403:
                        return _forbidden(request)
                    if error is None:
                        target = reverse("inventory-transfer", args=[result.body["transfer_id"]])
                        query = backdating_entry.as_of_query(request.POST)
                        return HttpResponseRedirect(f"{target}?saved=1{query}")
                    status = refused
    else:
        header, rows = _prefill(request.GET)
        if not request.GET.get("quantity"):
            try:
                rows = _started_rows(stock_context.from_query(user, request.GET), rows)
            except (DatabaseError, AuthorizationUnavailable, ValueError):
                logger.error("transfer form unavailable")
                return _unavailable(request, "inventory/transfer.html")
    fields = request.POST if request.method == "POST" else request.GET
    try:
        editor = _editor(user, access, header, rows, as_of=backdating_entry.shown_as_of(fields))
        entry = backdating_entry.context(user, fields)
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
            "modes": MODES,
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "message": message,
            **editor,
            **entry,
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
        .prefetch_related("picks__balance", "picks__received", "picks__shortfall")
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
            pick.received_quantity = transfers.received_quantity(pick)
            pick.short_quantity = transfers.short_quantity(pick)
            pick.remaining_quantity = transfers.remaining_quantity(pick)
    return lines


def _receipts(row):
    """A dispatched transfer's receipts, oldest first, with who received each and when."""
    receipts = list(
        InventoryTransferReceipt.objects.filter(transfer=row)
        .select_related("ledger_transaction__actor_user")
        .prefetch_related("lines")
        .order_by("receipt_number")
    )
    for receipt in receipts:
        receipt.quantity = sum(line.quantity for line in receipt.lines.all())
    return receipts


def _shortfalls(row):
    """What a closed transfer wrote off, each with the discrepancy it opened (MOV-8)."""
    return list(
        InventoryTransferShortfall.objects.filter(transfer=row)
        .select_related(
            "pick__balance__item", "pick__balance__variant", "discrepancy", "ledger_line"
        )
        .order_by("pick__line__line_number", "pick__pick_number")
    )


def _history(row, access):
    """The transfer's events, oldest first, each with its header and lines.

    Within one event every line moves between that event's two ends. The viewer may view stock
    at both of the transfer's current ends, but a draft's ends can change, so an earlier event
    may name other ends: one whose two ends the viewer may not both view is absent, not redacted
    (IAZ-5). The page numbers the events it shows in order, so a missing one leaves no gap."""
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
        if not (
            access.may("view_stock", values["source_location_id"])
            and access.may("view_stock", values["destination_location_id"])
        ):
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
                        # Absent from events written before issue #592.
                        "received": pick.get("received", 0),
                        "short": pick.get("short", 0),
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
                    "override": line["physical_override"],
                    "picks": picks,
                }
            )
        source = locations.get(values["source_location_id"])
        destination = locations.get(values["destination_location_id"])
        shown.append(
            {
                "label": EVENT_LABELS[event.event_type],
                "recorded_at": event.recorded_at,
                "actor": event.actor_user.display_name,
                "status": STATUS_LABELS[values["status"]],
                "source": source.name if source else "",
                "destination": destination.name if destination else "",
                "notes": values["notes"],
                "mode": values.get("mode", "IMMEDIATE"),
                "close_reason": values.get("close_reason") or "",
                "lines": lines,
            }
        )
    return shown


class _NotManaged(Exception):
    """A move now to a destination the user does not manage."""


def _command(request, user, access, row, action):
    context = _context(user, _operation_id(request))
    revision = int(request.POST.get("revision") or 0)
    if action == "save":
        header = _header_command(_header_form(request.POST))
        if _destination_refused(access, header):
            raise _NotManaged
        as_of = backdating_entry.as_of(request.POST)
        values = _line_values(user, header, _posted_rows(request.POST), as_of)
        return lambda: transfers.update_transfer(
            transfer_id=str(row.pk),
            revision=revision,
            header=header,
            lines=values,
            as_of=as_of,
            **context,
        )
    if action == "post":
        return lambda: transfers.post_transfer(
            transfer_id=str(row.pk),
            revision=revision,
            **backdating_entry.entered(request.POST),
            **context,
        )
    if action == "dispatch":
        return lambda: transfers.dispatch_transfer(
            transfer_id=str(row.pk),
            revision=revision,
            **backdating_entry.entered(request.POST),
            **context,
        )
    if action == "discard":
        return lambda: transfers.discard_transfer(
            transfer_id=str(row.pk), revision=revision, **context
        )
    raise CommandRefused("INVALID_ACTION")


def _after_dispatch(user, access, row):
    """Where a dispatcher goes next: the transfer, if they may still see it now that it is in
    transit (view stock at both ends), else the list (IAZ-5)."""
    current = (
        InventoryTransfer.objects.filter(organization_id=user.organization_id, pk=row.pk)
        .select_related("source_location", "destination_location")
        .first()
    )
    if current is not None and transfers.may_view(access, current):
        return reverse("inventory-transfer", args=[row.pk]) + "?saved=dispatched"
    return reverse("inventory-transfers") + "?show=drafts&dispatched=1"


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
                command = _command(request, user, access, row, action)
            except _NotManaged:
                error, status = DESTINATION_NOT_MANAGED, 400
                command = None
            except CommandRefused as refusal:
                error = backdating_entry.refusal_message(refusal, INVALID_REQUEST)
                status = 400
                command = None
            except ValueError:
                error, status = INVALID_REQUEST, 400
                command = None
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/transfer.html")
            if command is None:
                if action == "save" and error != INVALID_REQUEST:
                    # Keep what was entered, a refused effective date and time too.
                    try:
                        rows = _posted_rows(request.POST)
                        header = _header_form(request.POST)
                    except CommandRefused:
                        rows = header = None
            else:
                error, refused, _result = _run(request, user, command, REFUSALS)
                posting = action in ("post", "dispatch")
                if refused == 403 and posting and backdating_entry.backdated(request.POST):
                    error = backdating_entry.DENIED
                elif refused == 403:
                    return _forbidden(request)
                if error is None:
                    if action == "dispatch":
                        try:
                            return HttpResponseRedirect(_after_dispatch(user, access, row))
                        except (DatabaseError, AuthorizationUnavailable, ValueError):
                            return _unavailable(request, "inventory/transfer.html")
                    done = {"post": "posted", "discard": "discarded"}
                    target = reverse("inventory-transfer", args=[row.pk])
                    query = backdating_entry.as_of_query(request.POST) if action == "save" else ""
                    return HttpResponseRedirect(f"{target}?saved={done.get(action, '1')}{query}")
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
            "modes": MODES,
            "dispatched": row.status in TRANSFER_DISPATCHED_STATUSES,
            "may_receive": transfers.may_receive(access, row),
        }
        if context["dispatched"]:
            context["receipts"] = _receipts(row)
            context["shortfalls"] = _shortfalls(row)
            context["viewable"] = transaction_views.viewable(
                user,
                access,
                [row.dispatch_transaction_id]
                + [receipt.ledger_transaction_id for receipt in context["receipts"]],
            )
        if can_edit:
            if rows is None:
                rows = _blank_rows(_saved_rows(row, lines), EMPTY_ROWS)
            fields = request.POST if request.method == "POST" else request.GET
            as_of = backdating_entry.shown_as_of(fields)
            context.update(
                _editor(user, access, header or _header_of(row), rows, lines, row, as_of)
            )
            context.update(backdating_entry.context(user, fields))
        context["history"] = _history(row, access)
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("transfer page unavailable")
        return _unavailable(request, "inventory/transfer.html")
    return render(request, "inventory/transfer.html", context, status=status)


# Receiving --------------------------------------------------------------------------------------


def _delivery(user, transfer_id):
    """The incoming delivery, if ``user`` may receive it now; otherwise not found (OQ-108)."""
    delivery = transfers.incoming(user, transfer_id)
    if delivery is None:
        raise Http404
    for group in delivery["groups"]:
        group["label"] = _group_text(group["lot"], group["expiry"])
        group["name"] = item_label(group["item"], group["variant"])
        group["base_unit"] = group["item"].base_unit
        group["entered"] = str(group["remaining"])
    return delivery


def _entered(post, delivery):
    """The quantities entered against the delivery's groups, to show again and to receive.

    Only the groups on the page are read, by position, and each must still name its group; an
    empty entry counts as zero.
    """
    try:
        count = int(post.get("group_count", ""))
    except ValueError:
        raise CommandRefused("INVALID_RECEIPT") from None
    groups = delivery["groups"]
    if count != len(groups):
        raise CommandRefused("STALE_REVISION")
    lines = []
    for index, group in enumerate(groups):
        if post.get(f"group-{index}-pick", "") != group["pick_id"]:
            raise CommandRefused("STALE_REVISION")
        raw = post.get(f"group-{index}-quantity", "")
        group["entered"] = raw
        quantity = _whole(raw) if raw.strip() else 0
        lines.append({"pick_id": group["pick_id"], "quantity": quantity})
    return lines


def _after_receipt(user, access, transfer_id):
    """Where a receiver goes next: the delivery while something is still in transit, else the
    transfer if they may see it, else the list."""
    if transfers.incoming(user, transfer_id) is not None:
        return reverse("inventory-transfer-receive", args=[transfer_id]) + "?saved=1"
    current = (
        InventoryTransfer.objects.filter(organization_id=user.organization_id, pk=transfer_id)
        .select_related("source_location", "destination_location")
        .first()
    )
    if current is not None and transfers.may_view(access, current):
        return reverse("inventory-transfer", args=[transfer_id]) + "?saved=received"
    return reverse("inventory-transfers") + "?show=drafts&received=1"


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def transfer_receive(request, transfer_id):
    """Receive an incoming delivery, in whole or in part, or close it short (MOV-8).

    Shown only to a user who manages stock at the destination while the stock is in transit, and
    only the incoming delivery (OQ-108); anyone else finds it absent.
    """
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status = None, 200
    try:
        access = transfers.Access(user)
        delivery = _delivery(user, transfer_id)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("transfer receipt unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/transfer_receive.html")
    notes = reason = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        notes = request.POST.get("notes", "")
        reason = request.POST.get("reason", "")
        if action not in RECEIVE_ACTIONS:
            error, status = INVALID_REQUEST, 400
        else:
            try:
                context = _context(user, _operation_id(request))
                revision = int(request.POST.get("revision") or 0)
                if action == "receive":
                    lines = _entered(request.POST, delivery)

                    def command():
                        return transfers.receive_transfer(
                            transfer_id=delivery["transfer_id"],
                            revision=revision,
                            lines=lines,
                            notes=notes,
                            **backdating_entry.entered(request.POST),
                            **context,
                        )

                else:

                    def command():
                        return transfers.close_transfer(
                            transfer_id=delivery["transfer_id"],
                            revision=revision,
                            reason=reason,
                            **backdating_entry.entered(request.POST, reason=False),
                            **context,
                        )

            except CommandRefused as refusal:
                error = REFUSALS.get(refusal.reason_code, INVALID_REQUEST)
                status = 409 if refusal.reason_code == "STALE_REVISION" else 400
            except ValueError:
                error, status = INVALID_REQUEST, 400
            except (DatabaseError, AuthorizationUnavailable):
                return _unavailable(request, "inventory/transfer_receive.html")
            else:
                refusal_codes = []

                def recorded():
                    try:
                        return command()
                    except CommandRefused as refusal:
                        refusal_codes.append(refusal.reason_code)
                        raise

                error, refused, _result = _run(request, user, recorded, REFUSALS)
                if refused == 403 and backdating_entry.backdated(request.POST):
                    error = backdating_entry.DENIED
                elif refused == 403:
                    return _forbidden(request)
                if refused == 409 and refusal_codes and refusal_codes[0] in RECEIVE_FORM_REFUSALS:
                    refused = 400
                if error is None:
                    try:
                        target = _after_receipt(user, access, delivery["transfer_id"])
                    except (DatabaseError, AuthorizationUnavailable, ValueError):
                        return _unavailable(request, "inventory/transfer_receive.html")
                    return HttpResponseRedirect(target)
                status = refused
                if action == "receive":
                    entered = {group["pick_id"]: group["entered"] for group in delivery["groups"]}
                    try:
                        delivery = _delivery(user, transfer_id)
                    except (DatabaseError, AuthorizationUnavailable, ValueError):
                        return _unavailable(request, "inventory/transfer_receive.html")
                    for group in delivery["groups"]:
                        group["entered"] = entered.get(group["pick_id"], group["entered"])
    return render(
        request,
        "inventory/transfer_receive.html",
        {
            "title": f"Incoming delivery {delivery['reference']}",
            "delivery": delivery,
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "notes": notes,
            "reason": reason,
            "saved": request.GET.get("saved") if error is None else None,
            **backdating_entry.context(user, request.POST if request.method == "POST" else None),
        },
        status=status,
    )
