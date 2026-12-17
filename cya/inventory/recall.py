"""Recall traceability from the posted ledger (SPEC 10.8 MOV-12, issue #595).

A recall trace is a read of history, not a statement about current stock. It lists where an exact
item/lot was issued, transferred and disposed of, as the ledger recorded it. Consumable stock
issued to a destination leaves Inventory (LED-6); nothing here infers what is on a vehicle now.

A two-stage transfer (MOV-8, issue #592) moves stock through its own parentless in-transit
location. Its legs are read through the transfer's actual endpoints, as IAZ-5 reads the transfer:
with *view stock* at both its source and its destination the dispatch (source to in transit), each
receipt (in transit to the destination) and a close-short write-off (TRANSIT_SHORTFALL, with the
close reason) are shown; with either end hidden none of them is.
"""

import datetime

from cya.authorization.backend import canonical_id
from cya.inventory import ledger
from cya.inventory.models import CatalogItem, InventoryTransfer, LedgerLine
from cya.inventory.receiving import Access

MAX_EVENTS = 2000

KIND_LABELS = {
    "AMBULANCE": "Ambulance",
    "TRAINING": "Training",
    "STATION": "Station",
    "EVENT": "Event",
    "DONATION": "Donation",
    "CUSTOM": "Custom destination",
    "OTHER": "Other",
}


EVENT_LABELS = {
    "ISSUE": "Issue",
    "TRANSFER": "Transfer",
    "DISPOSITION": "Disposition",
    "DISPATCH": "Dispatched (in transit)",
    "TRANSFER_RECEIPT": "Received from transit",
    "TRANSIT_SHORTFALL": "Closed short in transit",
}


def _actor(user):
    if user is None:
        return "System"
    return getattr(user, "display_name", "") or user.email


def _destination(transaction):
    label = KIND_LABELS.get(transaction.destination, transaction.destination or "Unknown")
    if transaction.destination_text:
        return f"{label}: {transaction.destination_text}"
    return label


def _identity(line):
    return (
        str(line.item_id),
        str(line.variant_id) if line.variant_id else None,
        line.lot,
        line.expiry,
    )


def _event(line, kind, quantity, *, source, destination, reason="", document=None):
    return {
        "kind": kind,
        "label": EVENT_LABELS[kind],
        "effective_at": line.effective_at,
        "recorded_at": line.ledger_transaction.recorded_at,
        "item": line.item,
        "variant": line.variant,
        "lot": line.lot,
        "expiry": line.expiry,
        "quantity": quantity,
        "unit": line.item.base_unit,
        "source": source,
        "source_name": source.name if hasattr(source, "name") else str(source),
        "destination": destination,
        "destination_name": (
            destination.name if hasattr(destination, "name") else str(destination)
        ),
        "reason": reason,
        "actor": _actor(line.ledger_transaction.actor_user),
        "transaction_id": str(line.ledger_transaction_id),
        "document": document,
    }


def _transits(organization_id, viewable):
    """{in-transit location id: its two-stage transfer} for transfers whose source and destination
    are both viewable (IAZ-5); the in-transit location itself is parentless (MOV-8)."""
    rows = InventoryTransfer.objects.filter(
        organization_id=organization_id,
        transit_location__isnull=False,
        source_location_id__in=viewable,
        destination_location_id__in=viewable,
    ).select_related("source_location", "destination_location")
    return {str(row.transit_location_id): row for row in rows}


def trace(user, *, item_id, lot, variant_id=None, expiry=None, limit=MAX_EVENTS):
    """Historical issues, transfers and disposals of one exact item/lot visible to ``user``.

    ``variant_id=None`` includes every variant of the item. A transfer appears once, and only
    when both of its stock locations are visible; a two-stage transfer's legs, through its
    in-transit location, when both of its endpoints are. Results are ordered like the ledger replay and
    bounded; ``more`` says when the bound was reached.
    """
    try:
        item_id = canonical_id(item_id)
        variant_id = canonical_id(variant_id) if variant_id else None
    except (TypeError, ValueError):
        return [], False
    item = CatalogItem.objects.filter(organization_id=user.organization_id, pk=item_id).first()
    if item is None:
        return [], False
    if not isinstance(lot, str) or len(lot) > 100:
        return [], False
    if expiry is not None:
        if isinstance(expiry, datetime.datetime):
            return [], False
        if isinstance(expiry, str):
            try:
                expiry = datetime.date.fromisoformat(expiry)
            except ValueError:
                return [], False
        elif not isinstance(expiry, datetime.date):
            return [], False
    access = Access(user)
    viewable = {pk for pk in access.parents if access.may("view_stock", pk)}
    if not viewable:
        return [], False
    transits = _transits(user.organization_id, viewable)
    base = ledger.posted_lines().filter(
        organization_id=user.organization_id,
        ledger_transaction__organization_id=user.organization_id,
        item_id=item_id,
        lot=lot,
        location_id__in=viewable | set(transits),
    )
    if variant_id is not None:
        base = base.filter(variant_id=variant_id)
    if expiry is not None:
        base = base.filter(expiry=expiry)
    candidates = list(
        base.select_related(
            "ledger_transaction",
            "ledger_transaction__actor_user",
            "item",
            "variant",
            "location",
            "counterpart_location",
        ).order_by(
            "effective_at",
            "ledger_transaction__recorded_at",
            "ledger_transaction_id",
            "line_number",
        )[: limit + 1]
    )
    more = len(candidates) > limit
    candidates = candidates[:limit]

    transfer_ids = {
        line.ledger_transaction_id
        for line in candidates
        if line.ledger_transaction.transaction_type == "TRANSFER"
    }
    transfer_legs = {}
    if transfer_ids:
        legs = LedgerLine.objects.filter(
            organization_id=user.organization_id,
            ledger_transaction_id__in=transfer_ids,
            item_id=item_id,
            lot=lot,
        ).select_related(
            "ledger_transaction",
            "ledger_transaction__actor_user",
            "item",
            "variant",
            "location",
            "counterpart_location",
        )
        if variant_id is not None:
            legs = legs.filter(variant_id=variant_id)
        if expiry is not None:
            legs = legs.filter(expiry=expiry)
        for leg in legs:
            transfer_legs.setdefault(
                (
                    str(leg.ledger_transaction_id),
                    _identity(leg),
                    str(leg.location_id),
                    str(leg.counterpart_location_id) if leg.counterpart_location_id else None,
                ),
                0,
            )
            transfer_legs[
                (
                    str(leg.ledger_transaction_id),
                    _identity(leg),
                    str(leg.location_id),
                    str(leg.counterpart_location_id) if leg.counterpart_location_id else None,
                )
            ] += leg.base_quantity

    found = []
    for line in candidates:
        transaction = line.ledger_transaction
        kind = transaction.transaction_type
        if kind == "TRANSFER":
            if line.base_quantity >= 0:
                continue
            source_id = str(line.location_id)
            destination_id = (
                str(line.counterpart_location_id) if line.counterpart_location_id else None
            )
            if destination_id is None:
                continue
            quantity = -line.base_quantity
            key = (
                str(line.ledger_transaction_id),
                _identity(line),
                destination_id,
                source_id,
            )
            if transfer_legs.get(key, 0) != quantity:
                continue
            if destination_id in transits:
                # A dispatch: from the source into the transfer's own in-transit location.
                moved = transits[destination_id]
                found.append(
                    _event(
                        line,
                        "DISPATCH",
                        quantity,
                        source=line.location,
                        destination=moved.destination_location,
                    )
                )
            elif source_id in transits:
                # A receipt: from the in-transit location to the transfer's destination.
                moved = transits[source_id]
                found.append(
                    _event(
                        line,
                        "TRANSFER_RECEIPT",
                        quantity,
                        source=moved.source_location,
                        destination=line.counterpart_location,
                    )
                )
            elif source_id in viewable and destination_id in viewable:
                found.append(
                    _event(
                        line,
                        "TRANSFER",
                        quantity,
                        source=line.location,
                        destination=line.counterpart_location,
                    )
                )
        elif (
            kind == "TRANSIT_SHORTFALL"
            and line.base_quantity < 0
            and str(line.location_id) in transits
        ):
            # What of a dispatch never arrived, written off when the transfer was closed short.
            moved = transits[str(line.location_id)]
            found.append(
                _event(
                    line,
                    "TRANSIT_SHORTFALL",
                    -line.base_quantity,
                    source=moved.source_location,
                    destination=moved.destination_location,
                    reason=moved.close_reason or transaction.reason,
                )
            )
        elif kind == "WITHDRAWAL" and line.base_quantity < 0:
            found.append(
                _event(
                    line,
                    "ISSUE",
                    -line.base_quantity,
                    source=line.location,
                    destination=_destination(transaction),
                )
            )
        elif kind == "DISPOSITION" and line.base_quantity < 0:
            found.append(
                _event(
                    line,
                    "DISPOSITION",
                    -line.base_quantity,
                    source=line.location,
                    destination=line.location,
                    reason=transaction.reason,
                )
            )
    found.sort(
        key=lambda row: (
            row["effective_at"],
            row["recorded_at"],
            row["transaction_id"],
        )
    )
    return found, more
