"""Return pages (SPEC 10.8 MOV-9, 10.5 IAZ-1, IAZ-5; issue #593).

The list shows the returns with a line at a location where the user may view stock; a return the
user may not see is not found (IAZ-5). Recording a return goes through cya.inventory.returns,
which checks the grants again and posts it at once: a return has no draft (MOV-3, LED-5).

A return may start from a posted withdrawal (``?withdrawal=<id>``, linked from the withdrawal
page). The form then proposes the withdrawal's source and one line per stock group the withdrawal
removed, with that group's lot and expiry, plus one for any overdrawn part, each at the quantity
still returnable; the user changes the quantities and locations to what actually came back. A
refused list or new-return page is audited (section 3.4); reading is not.

A return may also start from what a two-stage transfer wrote off as never arriving
(``?shortfall=<id>``, linked from the transfer page; MOV-8, issue #592). The form then proposes
one line for that stock group, with its lot and expiry, at the quantity not yet returned, at the
transfer's destination when the user may return stock there. The shortfall is found only by a
user who may see its transfer (IAZ-5).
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
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import backdating_entry, returns, stock, stock_context, transfers, withdrawals
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.item_labels import item_label
from cya.inventory.models import (
    InventoryTransferShortfall,
    InventoryWithdrawal,
    InventoryWithdrawalLine,
    StorageLocation,
)
from cya.inventory.withdrawal_views import (
    DESTINATION_LABELS,
    _choices,
    _count,
    _destination_text,
    _shown_lines,
    _whole,
)
from cya.routing.modules import INVENTORY, require_module
from cya.vehicle_checks.facade import vehicle_labels

logger = logging.getLogger(__name__)
EMPTY_ROWS = 5
MORE_ROWS = 5
SOURCE_LABELS = {
    **DESTINATION_LABELS,
    "STATION": "Station",
    "CUSTOM": "One of the agency's destinations",
}
NEW_ACTIONS = frozenset({"post", "more"})
ROW_FIELDS = (
    "target",
    "quantity",
    "unit",
    "location",
    "lot",
    "expiry",
    "wline",
    "wpick",
    "short",
)
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
REFUSALS = {
    **backdating_entry.REFUSALS,
    "INVALID_RETURN": "The return details were not valid.",
    "INVALID_SOURCE": "Choose where the stock came back from, and fill in only what it needs.",
    "INVALID_SOURCE_TEXT": "Enter up to 200 characters on one line.",
    "SOURCE_EXPLANATION_REQUIRED": "Explain where the stock came back from.",
    "DESTINATION_REQUIRED": "Choose one of the agency's destinations.",
    "DESTINATION_NOT_FOUND": "That destination was not found.",
    "DESTINATION_INACTIVE": "That destination is inactive. Choose an active destination.",
    "VEHICLE_REQUIRED": "Choose the ambulance.",
    "VEHICLE_NOT_FOUND": "That ambulance was not found.",
    "VEHICLE_INACTIVE": "That ambulance is inactive. Choose an active ambulance.",
    "VEHICLE_NOT_OFFERED": "Name the ambulance in text.",
    "AMBULANCE_NAME_REQUIRED": "Name the ambulance.",
    "INVALID_NOTES": "Enter notes of up to 2,000 characters.",
    "RETURN_HAS_NO_LINES": "Fill at least one line.",
    "INVALID_LINES": "A return has at most 50 lines.",
    "INVALID_LINE": "A line was not valid. Choose an item and a location on every line you fill.",
    "INVALID_QUANTITY": "Enter each quantity as a whole number greater than zero.",
    "INVALID_LOT": "Enter a lot of up to 100 characters on one line.",
    "INVALID_EXPIRY": "Enter the expiration date as a date.",
    "WITHDRAWAL_NOT_FOUND": "That withdrawal was not found.",
    "WITHDRAWAL_NOT_POSTED": "Only a posted withdrawal can be returned against.",
    "WITHDRAWAL_LINE_NOT_FOUND": "A line is not a line of that withdrawal.",
    "RETURN_LINK_REQUIRED": "Every line of a return of a withdrawal names a line of it.",
    "RETURN_LINK_MISMATCH": "A line does not match the withdrawal line it names.",
    "RETURN_LOT_MISMATCH": "A returned stock group keeps the lot and expiry it was taken with.",
    "RETURN_EXCEEDS_WITHDRAWN": (
        "A line returns more than the withdrawal took, less what was already returned."
    ),
    "PROPERTY_RETURN_REQUIRED": "Only consumable stock is returned here; property is recovered.",
    "CATALOG_ITEM_NOT_FOUND": "An item was not found in the catalog.",
    "CATALOG_VARIANT_NOT_FOUND": "A variant was not found for its item.",
    "CATALOG_ITEM_INACTIVE": "An item or variant is inactive.",
    "VARIANT_REQUIRED": "Choose a variant for an item that has variants.",
    "ITEM_NOT_STOCKED": "Only inventory items are returned as stock.",
    "ITEM_IS_ASSET": "Individually tracked property is not returned as stock.",
    "UNIT_NOT_AVAILABLE": "A unit is not available for its item.",
    "LOT_REQUIRED": "Enter the lot: the item requires one.",
    "LOT_NOT_TRACKED": "The item does not track lots. Leave the lot empty.",
    "EXPIRY_REQUIRED": "Enter the expiration date: the item requires one.",
    "EXPIRY_NOT_TRACKED": "The item does not track expiration dates. Leave it empty.",
    "STOCK_EXPIRED": "Expired stock is returned only into a quarantine location.",
    "LOCATION_NOT_FOUND": "A location was not found.",
    "LOCATION_RETIRED": "A location is retired.",
    "LOCATION_NOT_POSTABLE": "Stock cannot be returned into an in-transit location.",
    "DUPLICATE_STOCK_GROUP": "Two lines name the same stock group. Combine their quantities.",
    "SHORTFALL_NOT_FOUND": "That stock written off from a transfer was not found.",
    "RETURN_EXCEEDS_SHORTFALL": (
        "A line returns more than the transfer wrote off, less what was already returned."
    ),
    "COST_NOT_ALLOWED": INVALID_REQUEST,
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
            "title": "Returns unavailable",
            "error": "Returns could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _source_text(source, custom_name, vehicle_name, text):
    if source in ("CUSTOM", "AMBULANCE", "OTHER"):
        return _destination_text(source, custom_name, vehicle_name, text)
    return SOURCE_LABELS.get(source, source)


def _label(row, vehicle_name=None):
    if vehicle_name is None and row.vehicle_id:
        vehicle_name = vehicle_labels(row.organization_id, [row.vehicle_id]).get(
            str(row.vehicle_id), ""
        )
    row.source_label = _source_text(
        row.source,
        row.custom_destination.name if row.custom_destination_id else "",
        vehicle_name or "",
        row.source_text,
    )
    return row


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def return_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = returns.Access(user)
        may_return = returns.may_return(access)
        # A grant at the agency root counts even before any location exists (IAZ-1).
        if not (
            may_return
            or access.anywhere("view_stock")
            or stock.allowed_at_root(user, "view_stock")
            or stock.allowed_at_root(user, "manage_stock")
        ):
            return _deny(request, user, "VIEW_INVENTORY_RETURNS")
        show_archived = request.GET.get("archived") == "1"
        rows, more = returns.visible_returns(user, show_archived=show_archived)
        labels = vehicle_labels(user.organization_id, [row.vehicle_id for row in rows])
        rows = backdating_entry.mark_backdated(
            [_label(row, labels.get(str(row.vehicle_id), "")) for row in rows]
        )
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("return list unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/returns.html")
    return render(
        request,
        "inventory/returns.html",
        {
            "title": "Returns",
            "rows": rows,
            "show_archived": show_archived,
            "more": more,
            "may_return": may_return,
        },
    )


# Forms ----------------------------------------------------------------------------------------


def _linked(user, access, withdrawal_id):
    """A posted withdrawal the user may see, with the lines they may see; otherwise None
    (IAZ-5)."""
    try:
        withdrawal_id = canonical_id(withdrawal_id)
    except (TypeError, ValueError):
        return None, []
    row = (
        InventoryWithdrawal.objects.filter(organization_id=user.organization_id, pk=withdrawal_id)
        .select_related("custom_destination")
        .first()
    )
    if row is None or row.status != "POSTED":
        return None, []
    lines = list(
        InventoryWithdrawalLine.objects.filter(withdrawal=row)
        .select_related("item", "variant", "location")
        .prefetch_related("picks__balance")
        .order_by("line_number")
    )
    if not withdrawals.may_view(access, row.status, {str(line.location_id) for line in lines}):
        return None, []
    # IAZ-5: only the lines the user may see, as the withdrawal page shows them; a line at a
    # location without view stock, its picks and its overdraw are absent, not redacted.
    return row, _shown_lines(access, row, lines)


def _shortfalls(user, access, shortfall_ids):
    """The transfer shortfalls named that the user may see, by id (IAZ-5)."""
    ids = set()
    for value in shortfall_ids:
        try:
            ids.add(canonical_id(value))
        except (TypeError, ValueError):
            continue
    rows = InventoryTransferShortfall.objects.filter(
        organization_id=user.organization_id, pk__in=ids
    ).select_related(
        "transfer__source_location",
        "transfer__destination_location",
        "pick__balance__item",
        "pick__balance__variant",
    )
    return {str(row.pk): row for row in rows if transfers.may_view(access, row.transfer)}


def _shortfall_header(shortfall):
    return {
        "source": "OTHER",
        "custom_destination_id": "",
        "vehicle_id": "",
        "ambulance_text": "",
        "other_text": (
            f"Found after transfer {transfers.reference(shortfall.transfer_id)} was closed short"
        ),
        "notes": "",
        "withdrawal_id": "",
    }


def _shortfall_rows(shortfall, locations):
    group = shortfall.pick.balance
    left = shortfall.quantity - returns.returned_shortfall([shortfall.pk]).get(str(shortfall.pk), 0)
    destination = str(shortfall.transfer.destination_location_id)
    return [
        {
            "target": str(group.item_id) + (f"/{group.variant_id}" if group.variant_id else ""),
            "quantity": str(max(left, 0)),
            "unit": "",
            "location": destination if destination in {key for key, _ in locations} else "",
            "lot": group.lot,
            "expiry": group.expiry.isoformat() if group.expiry else "",
            "wline": "",
            "wpick": "",
            "short": str(shortfall.pk),
        }
    ]


def _choices_for(user, access, withdrawal):
    """What the form offers: consumable targets, units, sources, and the locations where the
    user may return stock (ordinary or quarantine; LOT-3)."""
    choices = _choices(user, access, (), withdrawal)
    choices["locations"] = [
        (str(found.pk), found.name if found.kind == "ORDINARY" else f"{found.name} (quarantine)")
        for found in StorageLocation.objects.filter(organization_id=user.organization_id).order_by(
            "name", "id"
        )
        if found.state == "ACTIVE"
        and found.kind in ("ORDINARY", "QUARANTINE")
        and access.may("manage_stock", found.pk)
    ]
    choices["destinations"] = tuple(
        (value, label)
        for value, label in SOURCE_LABELS.items()
        if value != "CUSTOM" or choices["custom_destinations"]
    )
    return choices


def _header_form(post):
    return {
        field: post.get(field, "")
        for field in (
            "source",
            "custom_destination_id",
            "vehicle_id",
            "ambulance_text",
            "other_text",
            "notes",
            "withdrawal_id",
        )
    }


def _header_of(withdrawal):
    """A return of a withdrawal starts from where the stock went (MOV-9)."""
    return {
        "source": withdrawal.destination,
        "custom_destination_id": str(withdrawal.custom_destination_id or ""),
        "vehicle_id": str(withdrawal.vehicle_id or ""),
        "ambulance_text": withdrawal.destination_text
        if withdrawal.destination == "AMBULANCE"
        else "",
        "other_text": withdrawal.destination_text if withdrawal.destination == "OTHER" else "",
        "notes": "",
        "withdrawal_id": str(withdrawal.pk),
    }


def _header_command(form, offered):
    source = form["source"]
    text = ""
    if source == "AMBULANCE" and not offered:
        text = form["ambulance_text"]
    elif source == "OTHER":
        text = form["other_text"]
    return {
        "source": source,
        "custom_destination_id": (form["custom_destination_id"] or None)
        if source == "CUSTOM"
        else None,
        "vehicle_id": (form["vehicle_id"] or None) if source == "AMBULANCE" and offered else None,
        "source_text": text,
        "notes": form["notes"],
        "withdrawal_id": form["withdrawal_id"] or None,
    }


def _blank():
    return {field: "" for field in ROW_FIELDS}


def _posted_rows(post):
    return [
        {field: post.get(f"line-{index}-{field}", "") for field in ROW_FIELDS}
        for index in range(_count(post, "row_count", returns.MAX_LINES + MORE_ROWS))
    ]


def _proposed_rows(lines):
    rows = []
    for found in returns.proposed_lines(lines):
        line = found["line"]
        rows.append(
            {
                "target": str(line.item_id) + (f"/{line.variant_id}" if line.variant_id else ""),
                "quantity": str(found["quantity"]),
                "unit": "",
                "location": str(line.location_id),
                "lot": found["lot"],
                "expiry": found["expiry"].isoformat() if found["expiry"] else "",
                "wline": str(line.pk),
                "wpick": str(found["pick"].pk) if found["pick"] else "",
                "short": "",
            }
        )
    return rows


def _line_values(rows):
    """The filled rows as command lines; a row with no item and no quantity, or a proposed row
    whose quantity was cleared or set to zero, is skipped."""
    lines = []
    for row in rows:
        quantity = row["quantity"].strip()
        if row["wline"] or row["short"]:
            if quantity in ("", "0"):
                continue
        elif not (row["target"].strip() or quantity):
            continue
        item_id, _slash, variant_id = row["target"].partition("/")
        line = {
            "item_id": item_id or None,
            "variant_id": variant_id or None,
            "location_id": row["location"] or None,
            "quantity": _whole(row["quantity"]),
            "unit_conversion_id": row["unit"] or None,
            "lot": row["lot"],
            "expiry": row["expiry"].strip() or None,
        }
        if row["wline"]:
            line["withdrawal_line_id"] = row["wline"]
            line["unit_conversion_id"] = None
        if row["wpick"]:
            line["withdrawal_pick_id"] = row["wpick"]
        if row["short"]:
            line["transfer_shortfall_id"] = row["short"]
            line["unit_conversion_id"] = None
        lines.append(line)
    return lines


def _describe(rows, withdrawal_lines, shortfalls=None):
    """What each proposed row returns against, for the page."""
    by_id = {str(line.pk): line for line in withdrawal_lines}
    shortfalls = shortfalls or {}
    for row in rows:
        shortfall = shortfalls.get(row["short"]) if row["short"] else None
        if shortfall is not None:
            group = shortfall.pick.balance
            name = item_label(group.item, group.variant)
            row["linked"] = True
            row["description"] = (
                f"{name} (lot {row['lot'] or 'none'}, expires {row['expiry'] or 'unknown'}), "
                f"written off when transfer {transfers.reference(shortfall.transfer_id)} was "
                f"closed short, in {group.item.base_unit}"
            )
            continue
        line = by_id.get(row["wline"])
        row["linked"] = line is not None
        if line is None:
            continue
        name = item_label(line)
        if row["wpick"]:
            kind = f"lot {row['lot'] or 'none'}, expires {row['expiry'] or 'unknown'}"
        else:
            kind = "taken beyond the recorded stock"
        row["description"] = f"Line {line.line_number}: {name} ({kind}), in {line.item.base_unit}"
    return rows


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def return_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = returns.Access(user)
        if not returns.may_return(access):
            return _deny(request, user, "CREATE_INVENTORY_RETURN")
        offered = withdrawals.vehicles_offered(user.organization_id)
        source = request.POST if request.method == "POST" else request.GET
        withdrawal, withdrawal_lines = None, []
        wanted = source.get("withdrawal_id") or source.get("withdrawal") or ""
        if wanted:
            withdrawal, withdrawal_lines = _linked(user, access, wanted)
            if withdrawal is None:
                raise Http404
        shortfall = None
        found_short = request.GET.get("shortfall", "") if request.method != "POST" else ""
        if found_short and not wanted:
            shortfall = next(iter(_shortfalls(user, access, [found_short]).values()), None)
            if shortfall is None:
                raise Http404
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("return form unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/return.html")
    error, status = None, 200
    if request.method == "POST":
        action = request.POST.get("action", "")
        header = _header_form(request.POST)
        try:
            rows = _posted_rows(request.POST)
        except CommandRefused:
            rows = []
            error, status = INVALID_REQUEST, 400
        if error is None and action not in NEW_ACTIONS:
            # Only the form's own buttons act; anything else changes nothing.
            error, status = INVALID_REQUEST, 400
        elif error is None and action == "more":
            rows = [*rows, *(_blank() for _ in range(MORE_ROWS))]
        elif error is None:
            try:
                context = _context(user, _operation_id(request))
                lines = _line_values(rows)
                values = _header_command(header, offered)
            except (CommandRefused, ValueError):
                error, status = INVALID_REQUEST, 400
            else:
                error, refused, result = _run(
                    request,
                    user,
                    lambda: returns.post_return(
                        header=values,
                        lines=lines,
                        **backdating_entry.entered(request.POST),
                        **context,
                    ),
                    REFUSALS,
                )
                if refused == 403 and backdating_entry.backdated(request.POST):
                    error = backdating_entry.DENIED
                elif refused == 403:
                    return _forbidden(request)
                if error is None:
                    target = reverse("inventory-return", args=[result.body["return_id"]])
                    return HttpResponseRedirect(target + "?saved=posted")
                status = refused
    elif withdrawal is not None:
        header = _header_of(withdrawal)
        rows = _proposed_rows(withdrawal_lines)
    elif shortfall is not None:
        header = _shortfall_header(shortfall)
        rows = None
    else:
        header = {"source": "AMBULANCE", "withdrawal_id": ""}
        rows = [_blank() for _ in range(EMPTY_ROWS)]
        try:
            started = stock_context.from_query(user, request.GET)
        except (DatabaseError, AuthorizationUnavailable, ValueError):
            logger.error("return form unavailable")
            return _unavailable(request, "inventory/return.html")
        if started.item_id:
            rows[0].update(
                target=started.target,
                location=started.location_id,
                lot=started.lot,
                expiry=started.expiry,
            )
    try:
        choices = _choices_for(user, access, withdrawal)
        if rows is None:
            rows = _shortfall_rows(shortfall, choices["locations"])
        shortfalls = _shortfalls(user, access, {row["short"] for row in rows if row["short"]})
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("return form unavailable")
        return _unavailable(request, "inventory/return.html")
    return render(
        request,
        "inventory/return.html",
        {
            "title": "Return stock",
            "editing": True,
            "withdrawal": withdrawal,
            "header": header,
            "rows": _describe(rows, withdrawal_lines, shortfalls),
            "row_count": len(rows),
            "operation_id": str(uuid.uuid4()),
            "error": error,
            **choices,
            **backdating_entry.context(user, request.POST if request.method == "POST" else None),
        },
        status=status,
    )


# A return -------------------------------------------------------------------------------------


def _visible(user, access, return_id):
    """The return and the lines the user may see, if the user may see it (IAZ-5)."""
    row, lines = returns.load(user, return_id)
    if row is None or not returns.may_view(access, {str(line.location_id) for line in lines}):
        raise Http404
    shown = [line for line in lines if access.may("view_stock", line.location_id)]
    vehicle_name = vehicle_labels(user.organization_id, [row.vehicle_id]).get(
        str(row.vehicle_id), ""
    )
    return _label(row, vehicle_name), shown


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def return_detail(request, return_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = returns.Access(user)
        row, lines = _visible(user, access, return_id)
        withdrawal = None
        if row.withdrawal_id is not None:
            withdrawal, _lines = _linked(user, access, row.withdrawal_id)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("return unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/return.html")
    return render(
        request,
        "inventory/return.html",
        {
            "title": f"Return: {row.source_label}",
            "row": row,
            "lines": lines,
            "withdrawal": withdrawal,
            "saved": request.GET.get("saved"),
        },
    )


def linked_returns(user, access, withdrawal):
    """The returns of a posted withdrawal the user may see, oldest first (MOV-9, IAZ-5)."""
    rows = list(
        withdrawal.returns.select_related("custom_destination", "posted_by").order_by(
            "posted_at", "id"
        )
    )
    locations = returns.line_locations([row.pk for row in rows])
    shown = [row for row in rows if returns.may_view(access, locations[str(row.pk)])]
    labels = vehicle_labels(user.organization_id, [row.vehicle_id for row in shown])
    return [_label(row, labels.get(str(row.vehicle_id), "")) for row in shown]


__all__ = ["linked_returns", "return_detail", "return_list", "return_new"]
