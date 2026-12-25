"""Returns of stock to a location (SPEC 10.8 MOV-9, 10.7 CST-2, LOT-1, LOT-3, LED-1 to LED-4;
issue #593).

A **return** brings stock back into a location: where it came back from (its **source**), and
lines that each name the item or variant, the location, the quantity (in the base unit or an
active packaging unit) and the lot and expiry as LOT-1 requires. It is recorded and posted in one
audited command, ``post_return``, as one RETURN ledger transaction effective now, or earlier under
the agency's backdating window (LCR-3, issue #597); MOV-3 and LED-5 give returns no draft. A
posted return is never changed; a mistake is corrected by a linked correction (LCR-1, issue
#596).

**Source.** One of the MOV-4 kinds, read as where the stock came back from: an ambulance (one of
the agency's vehicles when the agency has vehicle checks, otherwise named in text), training, a
station, an event, a donation, one of the agency's own destinations, or *other* with an
explanation. A new choice takes an active destination or vehicle only; an inactive one is
accepted only when it is the linked withdrawal's own.

**Link to the original withdrawal (MOV-9).** A return may name the posted withdrawal the stock
came from; then every line names a line of that withdrawal, with the same item and variant.
- A line that names one of that line's **picks** returns stock the pick removed: the pick must
  have removed something, the lot and expiry are the pick's stock group's, and all returns against
  the pick add up to at most what it removed.
- A linked line without a pick returns stock the withdrawal line took beyond the record (its
  overdraw, MOV-6): all such returns add up to at most that overdraw, and only LOT-1 applies to
  the lot and expiry.
- The withdrawal is seen only by a user who may see it (``withdrawals.may_view``); for anyone
  else it is ``WITHDRAWAL_NOT_FOUND`` (IAZ-5). The withdrawal, its lines, picks, history and
  transaction are never changed (AC-50 item 4).
The caps are checked here under the agency lock, which every Inventory command holds, and again
by the database when each line is written (migration 0036_return_rules).

**Link to a transfer's shortfall (MOV-8, MOV-9, issue #592).** A line of a return not linked to a
withdrawal may name the shortfall of a closed two-stage transfer: stock written off as never
arriving and found later. It must be that shortfall's item or variant, lot and expiry, wherever
it is found, and all returns of the shortfall add up to at most it. The shortfall is seen only by
a user who may see its transfer (view stock at both ends, ``transfers.may_view``); for anyone
else it is ``SHORTFALL_NOT_FOUND`` (IAZ-5). The transfer and its shortfall never change. The cap
is checked here under the agency lock and by the database, which locks the shortfall row first
(migration 0051_two_stage_transfer_rules).

**New stock lifecycle and cost (MOV-9, CST-2).** Each line posts a RETURN ledger line into the
stock group of its location, lot and expiry, which is created when absent (LED-3, LOT-2), and a
new cost layer of **unknown** cost, received at the return's instant: it is the newest stock of
the group for first-in-first-out. A return linked to its withdrawal also enters at unknown cost:
the consumable issue ended that stock's tracking (LED-6), and only a return linked to a property
assignment brings back its layers (CST-2, PROP-6, issue #613). A user with financial manage may
set the cost afterwards as an audited cost correction (CST-3, ``costs.correct_cost``).

**Permissions (IAZ-1).** *Manage stock* at every line's location (MOV-9); a withdraw-only user is
denied. Only consumable stock is returned here: returnable property comes back through its
assignment (``PROPERTY_RETURN_REQUIRED``), and an individually tracked asset is never stock.
Expired stock enters only a quarantine location (LOT-3, ``STOCK_EXPIRED``).
"""

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import backdating, ledger, transfers, units, withdrawals
from cya.inventory.models import (
    LEDGER_DESTINATIONS,
    MAX_LOT,
    MAX_RETURN_NOTES,
    MAX_RETURN_SOURCE_TEXT,
    InventoryReturn,
    InventoryReturnEvent,
    InventoryReturnLine,
    InventoryTransferShortfall,
    InventoryWithdrawal,
    InventoryWithdrawalLine,
)
from cya.inventory.receiving import Access, _run, instant

COMMAND = "INVENTORY_RETURN_POST"
HEADER_FIELDS = frozenset(
    {"source", "custom_destination_id", "vehicle_id", "source_text", "notes", "withdrawal_id"}
)
LINE_FIELDS = frozenset(
    {
        "item_id",
        "variant_id",
        "unit_conversion_id",
        "quantity",
        "location_id",
        "lot",
        "expiry",
        "withdrawal_line_id",
        "withdrawal_pick_id",
        "transfer_shortfall_id",
    }
)
MAX_LINES = 50
LIST_SCAN = 2000


# Access ---------------------------------------------------------------------------------------


def may_return(access, locations=()):
    """Manage stock at every named location; with none named, at one active location (MOV-9)."""
    if not locations:
        return access.anywhere("manage_stock")
    return all(access.may("manage_stock", location_id) for location_id in locations)


def may_view(access, locations):
    """A return is seen with view stock at one of its lines' locations (IAZ-1, IAZ-5)."""
    return any(access.may("view_stock", location_id) for location_id in locations)


def line_locations(return_ids):
    """Each return's line locations: {return id: set of location ids}."""
    found = {str(return_id): set() for return_id in return_ids}
    for return_id, location_id in InventoryReturnLine.objects.filter(
        inventory_return_id__in=list(found)
    ).values_list("inventory_return_id", "location_id"):
        found[str(return_id)].add(str(location_id))
    return found


# Values ---------------------------------------------------------------------------------------


def _optional_id(value, reason):
    if value is None or value == "":
        return None
    return ledger._id(value, reason)


def _header(values):
    """The header, checked for form (MOV-4 kinds as sources); references are checked later."""
    if not isinstance(values, dict) or set(values) - HEADER_FIELDS:
        raise CommandRefused("INVALID_RETURN")
    source = values.get("source")
    if source not in LEDGER_DESTINATIONS:
        raise CommandRefused("INVALID_SOURCE")
    custom = _optional_id(values.get("custom_destination_id"), "DESTINATION_NOT_FOUND")
    vehicle = _optional_id(values.get("vehicle_id"), "VEHICLE_NOT_FOUND")
    text = ledger._text(
        values.get("source_text"), limit=MAX_RETURN_SOURCE_TEXT, reason="INVALID_SOURCE_TEXT"
    )
    if (custom is not None) != (source == "CUSTOM"):
        raise CommandRefused("DESTINATION_REQUIRED" if custom is None else "INVALID_SOURCE")
    if vehicle is not None and source != "AMBULANCE":
        raise CommandRefused("INVALID_SOURCE")
    if source == "OTHER" and not text:
        raise CommandRefused("SOURCE_EXPLANATION_REQUIRED")
    if text and source not in ("AMBULANCE", "OTHER"):
        raise CommandRefused("INVALID_SOURCE_TEXT")
    return {
        "source": source,
        "custom_destination_id": custom,
        "vehicle_id": vehicle,
        "source_text": text,
        "notes": ledger._text(
            values.get("notes"), limit=MAX_RETURN_NOTES, reason="INVALID_NOTES", multiline=True
        ),
        "withdrawal_id": _optional_id(values.get("withdrawal_id"), "WITHDRAWAL_NOT_FOUND"),
    }


def _lines(values, linked):
    """Each line checked for form; quantities are whole and positive. A linked return's every
    line names a withdrawal line; a pick is named only with its line."""
    if not isinstance(values, list | tuple) or len(values) > MAX_LINES:
        raise CommandRefused("INVALID_LINES")
    if not values:
        raise CommandRefused("RETURN_HAS_NO_LINES")
    cleaned = []
    for value in values:
        if not isinstance(value, dict) or set(value) - LINE_FIELDS:
            raise CommandRefused("INVALID_LINE")
        quantity = value.get("quantity")
        if (
            isinstance(quantity, bool)
            or not isinstance(quantity, int)
            or not 1 <= quantity <= units.MAX_ENTERED_QUANTITY
        ):
            raise CommandRefused("INVALID_QUANTITY")
        item_id = _optional_id(value.get("item_id"), "CATALOG_ITEM_NOT_FOUND")
        location_id = _optional_id(value.get("location_id"), "LOCATION_NOT_FOUND")
        if item_id is None or location_id is None:
            raise CommandRefused("INVALID_LINE")
        withdrawal_line = _optional_id(value.get("withdrawal_line_id"), "WITHDRAWAL_LINE_NOT_FOUND")
        pick = _optional_id(value.get("withdrawal_pick_id"), "WITHDRAWAL_LINE_NOT_FOUND")
        if pick is not None and withdrawal_line is None:
            raise CommandRefused("INVALID_LINE")
        shortfall = _optional_id(value.get("transfer_shortfall_id"), "SHORTFALL_NOT_FOUND")
        if shortfall is not None and (linked or withdrawal_line is not None):
            # A line returns stock from one source: a withdrawal or a transfer's shortfall.
            raise CommandRefused("RETURN_LINK_MISMATCH")
        if linked and withdrawal_line is None:
            raise CommandRefused("RETURN_LINK_REQUIRED")
        if not linked and withdrawal_line is not None:
            raise CommandRefused("RETURN_LINK_MISMATCH")
        cleaned.append(
            {
                "item_id": item_id,
                "variant_id": _optional_id(value.get("variant_id"), "CATALOG_VARIANT_NOT_FOUND"),
                "unit_conversion_id": _optional_id(
                    value.get("unit_conversion_id"), "UNIT_NOT_AVAILABLE"
                ),
                "quantity": quantity,
                "location_id": location_id,
                "lot": ledger._text(value.get("lot"), limit=MAX_LOT, reason="INVALID_LOT"),
                "expiry": ledger._expiry(value.get("expiry")),
                "withdrawal_line_id": withdrawal_line,
                "withdrawal_pick_id": pick,
                "transfer_shortfall_id": shortfall,
            }
        )
    return cleaned


def _require(actor, access, lines):
    """Manage stock at every line's location (MOV-9); an unknown location is not found."""
    locations = {line["location_id"] for line in lines}
    for location_id in sorted(locations):
        if not access.known(location_id):
            raise CommandRefused("LOCATION_NOT_FOUND")
    if not may_return(access, locations):
        raise CommandDenied(actor)


def _withdrawal(org_id, access, withdrawal_id):
    """The linked withdrawal, if the user may see it, with the lines (and their picks) the user
    may see (IAZ-5)."""
    row = InventoryWithdrawal.objects.filter(organization_id=org_id, pk=withdrawal_id).first()
    if row is None:
        raise CommandRefused("WITHDRAWAL_NOT_FOUND")
    lines = list(
        InventoryWithdrawalLine.objects.filter(withdrawal=row).prefetch_related("picks__balance")
    )
    if not withdrawals.may_view(access, row.status, {str(line.location_id) for line in lines}):
        raise CommandRefused("WITHDRAWAL_NOT_FOUND")
    if row.status != "POSTED":
        raise CommandRefused("WITHDRAWAL_NOT_POSTED")
    # IAZ-5: a line, and so its picks, at a location where the user may not view stock is
    # absent, as on the withdrawal page; naming one is WITHDRAWAL_LINE_NOT_FOUND.
    return row, {str(line.pk): line for line in lines if access.may("view_stock", line.location_id)}


def _base_quantities(org_id, lines):
    """Each line's quantity in base units, for its consumable target (CAT-2, LED-2)."""
    targets = ledger._targets(
        org_id,
        [{"item_id": line["item_id"], "variant_id": line["variant_id"]} for line in lines],
        "RETURN",
    )
    for line, (item, variant) in zip(lines, targets, strict=True):
        if item.tracking_mode != "CONSUMABLE":
            # PROP-6: returnable property comes back through its assignment (#613).
            raise CommandRefused("PROPERTY_RETURN_REQUIRED")
        line["base_quantity"] = units.entered_quantity(
            item=item,
            variant=variant,
            quantity=line["quantity"],
            unit_conversion_id=line["unit_conversion_id"],
        )["base_quantity"]


def returned_against(*, pick_ids=(), overdraw_line_ids=()):
    """What earlier returns brought back: by pick, and by withdrawal line for its overdraw."""
    by_pick, by_line = {}, {}
    if pick_ids:
        for pick_id, quantity in InventoryReturnLine.objects.filter(
            withdrawal_pick_id__in=list(pick_ids)
        ).values_list("withdrawal_pick_id", "base_quantity"):
            by_pick[str(pick_id)] = by_pick.get(str(pick_id), 0) + quantity
    if overdraw_line_ids:
        for line_id, quantity in InventoryReturnLine.objects.filter(
            withdrawal_line_id__in=list(overdraw_line_ids), withdrawal_pick__isnull=True
        ).values_list("withdrawal_line_id", "base_quantity"):
            by_line[str(line_id)] = by_line.get(str(line_id), 0) + quantity
    return by_pick, by_line


def _check_links(lines, withdrawal_lines):
    """MOV-9 links: same item and variant; a pick that removed stock, its lot and expiry, and at
    most what it removed; without a pick, at most the line's overdraw. Earlier returns and the
    other lines of this return count against the same cap."""
    pick_ids, overdraw_ids = set(), set()
    for line in lines:
        found = withdrawal_lines.get(line["withdrawal_line_id"])
        if found is None:
            raise CommandRefused("WITHDRAWAL_LINE_NOT_FOUND")
        if (
            str(found.item_id) != line["item_id"]
            or (str(found.variant_id) if found.variant_id else None) != line["variant_id"]
        ):
            raise CommandRefused("RETURN_LINK_MISMATCH")
        line["withdrawal_line"] = found
        if line["withdrawal_pick_id"] is None:
            overdraw_ids.add(line["withdrawal_line_id"])
            continue
        picks = {str(pick.pk): pick for pick in found.picks.all()}
        pick = picks.get(line["withdrawal_pick_id"])
        if pick is None or not pick.removed:
            raise CommandRefused("RETURN_LINK_MISMATCH")
        if pick.balance.lot != line["lot"] or pick.balance.expiry != line["expiry"]:
            raise CommandRefused("RETURN_LOT_MISMATCH")
        line["withdrawal_pick"] = pick
        pick_ids.add(line["withdrawal_pick_id"])
    by_pick, by_line = returned_against(pick_ids=pick_ids, overdraw_line_ids=overdraw_ids)
    for line in lines:
        if line["withdrawal_pick_id"] is not None:
            key = line["withdrawal_pick_id"]
            cap = line["withdrawal_pick"].removed
            total = by_pick[key] = by_pick.get(key, 0) + line["base_quantity"]
        else:
            key = line["withdrawal_line_id"]
            cap = line["withdrawal_line"].overdrawn or 0
            total = by_line[key] = by_line.get(key, 0) + line["base_quantity"]
        if total > cap:
            raise CommandRefused("RETURN_EXCEEDS_WITHDRAWN")


def returned_shortfall(shortfall_ids):
    """What earlier returns brought back of each transfer shortfall (MOV-8, MOV-9)."""
    found = {}
    for shortfall_id, quantity in InventoryReturnLine.objects.filter(
        transfer_shortfall_id__in=list(shortfall_ids)
    ).values_list("transfer_shortfall_id", "base_quantity"):
        found[str(shortfall_id)] = found.get(str(shortfall_id), 0) + quantity
    return found


def _check_shortfalls(org_id, access, lines):
    """MOV-8, MOV-9: a shortfall the user may see (IAZ-5), its stock group's item or variant,
    lot and expiry, and with earlier returns and this return's other lines at most what never
    arrived."""
    named = {line["transfer_shortfall_id"] for line in lines if line["transfer_shortfall_id"]}
    if not named:
        return
    rows = {
        str(row.pk): row
        for row in InventoryTransferShortfall.objects.filter(
            organization_id=org_id, pk__in=list(named)
        ).select_related(
            "transfer__source_location", "transfer__destination_location", "pick__balance"
        )
    }
    for shortfall_id in named:
        row = rows.get(shortfall_id)
        if row is None or not transfers.may_view(access, row.transfer):
            raise CommandRefused("SHORTFALL_NOT_FOUND")
    totals = returned_shortfall(named)
    for line in lines:
        shortfall_id = line["transfer_shortfall_id"]
        if shortfall_id is None:
            continue
        group = rows[shortfall_id].pick.balance
        if (
            str(group.item_id) != line["item_id"]
            or (str(group.variant_id) if group.variant_id else None) != line["variant_id"]
        ):
            raise CommandRefused("RETURN_LINK_MISMATCH")
        if group.lot != line["lot"] or group.expiry != line["expiry"]:
            raise CommandRefused("RETURN_LOT_MISMATCH")
        total = totals[shortfall_id] = totals.get(shortfall_id, 0) + line["base_quantity"]
        if total > rows[shortfall_id].quantity:
            raise CommandRefused("RETURN_EXCEEDS_SHORTFALL")


def _source_at(withdrawal, lines):
    """When what a return returns took effect (MOV-9, LCR-3): its withdrawal, and the latest
    transit shortfall it names; None for neither. The return may never be effective before it."""
    earlier = []
    if withdrawal is not None and withdrawal.posted_transaction_id is not None:
        earlier.append(withdrawal.posted_transaction.effective_at)
    elif withdrawal is not None:
        # All overdraw: it removed no recorded stock and posted no ledger transaction, so it
        # took effect when it was posted.
        earlier.append(withdrawal.posted_at)
    named = {line["transfer_shortfall_id"] for line in lines if line["transfer_shortfall_id"]}
    if named:
        earlier.extend(
            InventoryTransferShortfall.objects.filter(pk__in=list(named)).values_list(
                "ledger_line__effective_at", flat=True
            )
        )
    return max(earlier, default=None)


def _check_source(org_id, values, withdrawal):
    """The source's references against the agency (MOV-4 kinds). An inactive destination or
    vehicle is accepted only when it is the linked withdrawal's own."""
    withdrawals._check_header(
        org_id,
        {
            "destination": values["source"],
            "custom_destination_id": values["custom_destination_id"],
            "vehicle_id": values["vehicle_id"],
            "destination_text": values["source_text"],
        },
        withdrawal,
    )


# History --------------------------------------------------------------------------------------


def snapshot(row, lines):
    """The header and lines of a return.

    The shape is fixed, and the database binds the event's snapshot to the rows
    (``cya_inv_return_evt_bi``): ten header keys, and ``lines`` ordered by line number with
    fourteen keys each (thirteen before issue #592 added ``transfer_shortfall_id``). Ids are
    strings, ``posted_at`` an UTC instant with microseconds, an expiry an ISO date; absent values
    are null.
    """

    def text(value):
        return None if value is None else str(value)

    return {
        "source": row.source,
        "custom_destination_id": text(row.custom_destination_id),
        "vehicle_id": text(row.vehicle_id),
        "source_text": row.source_text,
        "notes": row.notes,
        "withdrawal_id": text(row.withdrawal_id),
        "posted_transaction_id": str(row.posted_transaction_id),
        "posted_by_id": str(row.posted_by_id),
        "posted_at": instant(row.posted_at),
        "lines": [
            {
                "line_id": str(line.pk),
                "line_number": line.line_number,
                "item_id": str(line.item_id),
                "variant_id": text(line.variant_id),
                "unit_conversion_id": text(line.unit_conversion_id),
                "quantity": line.quantity,
                "base_quantity": line.base_quantity,
                "location_id": str(line.location_id),
                "lot": line.lot,
                "expiry": line.expiry.isoformat() if line.expiry else None,
                "withdrawal_line_id": text(line.withdrawal_line_id),
                "withdrawal_pick_id": text(line.withdrawal_pick_id),
                "transfer_shortfall_id": text(line.transfer_shortfall_id),
                "ledger_line_id": str(line.ledger_line_id),
            }
            for line in lines
        ],
    }


# Command --------------------------------------------------------------------------------------


def post_return(*, header, lines, effective_at=None, reason="", **context):
    """Record and post a return as one RETURN transaction, effective now (MOV-9).

    Or at ``effective_at`` under the agency's backdating window, with ``reason`` beyond it
    (LCR-3); never before the withdrawal or transit shortfall it returns
    (``EFFECTIVE_BEFORE_SOURCE``).
    """
    org_id = context["organization_id"]
    return_id = new_id()
    transaction_id = new_id()

    def build(actor):
        values = _header(header)
        cleaned = _lines(lines, values["withdrawal_id"] is not None)
        access = Access(actor.user)
        _require(actor, access, cleaned)
        withdrawal, withdrawal_lines = None, {}
        if values["withdrawal_id"] is not None:
            withdrawal, withdrawal_lines = _withdrawal(org_id, access, values["withdrawal_id"])
        _check_source(org_id, values, withdrawal)
        _base_quantities(org_id, cleaned)
        if withdrawal is not None:
            _check_links(cleaned, withdrawal_lines)
        _check_shortfalls(org_id, access, cleaned)
        source_at = _source_at(withdrawal, cleaned)
        backdating.not_before(effective_at, source_at, "EFFECTIVE_BEFORE_SOURCE")
        post = ledger.prepare_posting(
            actor,
            org_id,
            transaction_id,
            transaction_type="RETURN",
            lines=[
                {
                    "item_id": line["item_id"],
                    "variant_id": line["variant_id"],
                    "location_id": line["location_id"],
                    "quantity": line["quantity"],
                    "unit_conversion_id": line["unit_conversion_id"],
                    "lot": line["lot"],
                    "expiry": line["expiry"].isoformat() if line["expiry"] else None,
                }
                for line in cleaned
            ],
            effective_at=effective_at,
            reason=reason,
        )
        audit = {}

        def apply(receipt, current):
            # A return effective now takes effect at its recorded instant, which a clock set
            # back could put before its source.
            backdating.not_before(
                effective_at or receipt.recorded_at, source_at, "EFFECTIVE_BEFORE_SOURCE"
            )
            created = post(receipt, current)
            row = InventoryReturn.objects.create(
                id=return_id,
                organization_id=org_id,
                source=values["source"],
                custom_destination_id=values["custom_destination_id"],
                vehicle_id=values["vehicle_id"],
                source_text=values["source_text"],
                notes=values["notes"],
                withdrawal_id=values["withdrawal_id"],
                posted_transaction_id=transaction_id,
                posted_by=current.user,
                posted_at=receipt.recorded_at,
            )
            # One row at a time: the database checks each line's cap against the lines before it.
            written = [
                InventoryReturnLine.objects.create(
                    organization_id=org_id,
                    inventory_return=row,
                    line_number=number,
                    item_id=line["item_id"],
                    variant_id=line["variant_id"],
                    unit_conversion_id=line["unit_conversion_id"],
                    quantity=line["quantity"],
                    base_quantity=line["base_quantity"],
                    location_id=line["location_id"],
                    lot=line["lot"],
                    expiry=line["expiry"],
                    withdrawal_line_id=line["withdrawal_line_id"],
                    withdrawal_pick_id=line["withdrawal_pick_id"],
                    transfer_shortfall_id=line["transfer_shortfall_id"],
                    ledger_line=ledger_line,
                )
                for number, (line, ledger_line) in enumerate(
                    zip(cleaned, created, strict=True), start=1
                )
            ]
            values_now = snapshot(row, written)
            InventoryReturnEvent.objects.create(
                organization_id=org_id,
                inventory_return=row,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                sequence=1,
                event_type="POSTED",
                snapshot=values_now,
                recorded_at=receipt.recorded_at,
            )
            audit.update(values_now)

        return Plan(
            response_body={"return_id": return_id, "transaction_id": transaction_id},
            apply=apply,
            target_type="INVENTORY_RETURN",
            target_id=return_id,
            new_snapshot={"schema_version": 1, "values": audit},
        )

    request = {"header": header, "lines": lines, **backdating.request_fields(effective_at, reason)}
    return _run(context, COMMAND, request, build)


# Reading --------------------------------------------------------------------------------------


def visible_returns(user, *, limit=200, show_archived=True):
    """Returns ``user`` may see, newest first (IAZ-5); (returns, more).

    Only the newest LIST_SCAN returns are considered.
    """
    from cya.inventory import archive  # archive imports this module's neighbours

    access = Access(user)
    rows = InventoryReturn.objects.filter(organization_id=user.organization_id).select_related(
        "custom_destination", "posted_by"
    )
    rows = archive.hide(rows, user.organization_id, "RETURN", show_archived=show_archived)
    rows = list(rows.order_by("-posted_at", "-id")[:LIST_SCAN])
    locations = line_locations([row.pk for row in rows])
    shown = [row for row in rows if may_view(access, locations[str(row.pk)])]
    return shown[:limit], len(shown) > limit or len(rows) == LIST_SCAN


def proposed_lines(withdrawal_lines):
    """What a return of a posted withdrawal proposes (MOV-9): one line per pick that removed
    stock, with that pick's lot and expiry, and one for any overdrawn part; each at the quantity
    still returnable, in base units, at the withdrawal line's location. Lines with nothing left
    are left out."""
    lines = list(withdrawal_lines)
    picks = [pick for line in lines for pick in line.picks.all() if pick.removed]
    by_pick, by_line = returned_against(
        pick_ids={str(pick.pk) for pick in picks},
        overdraw_line_ids={str(line.pk) for line in lines if line.overdrawn},
    )
    proposed = []
    for line in sorted(lines, key=lambda found: found.line_number):
        for pick in sorted(line.picks.all(), key=lambda found: found.pick_number):
            left = (pick.removed or 0) - by_pick.get(str(pick.pk), 0)
            if left > 0:
                proposed.append(
                    {
                        "line": line,
                        "pick": pick,
                        "lot": pick.balance.lot,
                        "expiry": pick.balance.expiry,
                        "quantity": left,
                    }
                )
        left = (line.overdrawn or 0) - by_line.get(str(line.pk), 0)
        if left > 0:
            proposed.append(
                {"line": line, "pick": None, "lot": "", "expiry": None, "quantity": left}
            )
    return proposed


def load(user, return_id):
    """The return and its lines in the user's agency, or None; visibility is the caller's."""
    try:
        return_id = canonical_id(return_id)
    except (TypeError, ValueError):
        return None, []
    row = (
        InventoryReturn.objects.filter(organization_id=user.organization_id, pk=return_id)
        .select_related("custom_destination", "posted_by", "withdrawal")
        .first()
    )
    if row is None:
        return None, []
    lines = list(
        InventoryReturnLine.objects.filter(inventory_return=row)
        .select_related("item", "variant", "unit_conversion", "location")
        .order_by("line_number")
    )
    return row, lines


__all__ = [
    "Access",
    "line_locations",
    "load",
    "may_return",
    "may_view",
    "post_return",
    "proposed_lines",
    "returned_against",
    "snapshot",
    "visible_returns",
]
