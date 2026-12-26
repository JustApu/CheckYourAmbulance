"""Transfers between locations (SPEC 10.8 MOV-2, MOV-3, MOV-7, MOV-8, 10.7 LED-4, LED-5;
issues #591 and #592).

A transfer names a **source** and a **destination** storage location on its header, and its
**lines** each name the item or variant moved, the quantity (in the base unit or an active
packaging unit) and the stock groups at the source the user confirmed (MOV-2). It is **drafted**,
then **posted** as one TRANSFER ledger transaction, or discarded (MOV-3). Every change is an
audited command with an operation id (AUD-1, REC-4). An in-transit location is never a source
or a destination (``LOCATION_NOT_POSTABLE``).

**Two stages (MOV-8, issue #592).** A draft's ``mode`` is IMMEDIATE (posted as above) or
TWO_STAGE. A two-stage draft is **dispatched**: one TRANSFER transaction moves every confirmed
group into the transfer's own new in-transit location, which no other record shares and which is
named after the transfer. **Receipts** then move what arrived on to the destination, any part of
each group still in transit, and the transfer is RECEIVED when nothing is left. Or it is
**closed** with a reason: one TRANSIT_SHORTFALL transaction writes off what never arrived, one
shortfall row and one TRANSFER_SHORT discrepancy at the destination per group, and the transfer
is CLOSED. Either way the in-transit location is retired, empty, in the same command. Stock in
transit counts in agency totals but is usable at neither end (LOT-4); its lot, expiry and cost
layers follow it through both legs. Stock later found is returned with a link to its shortfall
(MOV-9, ``returns``). A dispatched transfer is never edited or discarded, and there is no recall.

**Drafts hold nothing (LED-5).** A draft changes no balance and reserves no stock. Saving a draft
checks each line's confirmed groups against current stock (``allocation.validate``): only groups of
the line's item or variant at the source, usable for this move (LOT-3, LOT-4), each no larger than
its balance, together exactly the line's quantity. A transfer never moves less than it says, so a
line whose groups fall short is refused (``SELECTION_SHORT``), and so is a line with none
(``SELECTION_REQUIRED``). Posting validates everything again under the agency lock.

**What moves (MOV-7, CST-2).** Each confirmed group gives up its quantity at the source and the
same lot and expiry arrive at the destination in the same transaction: two ledger lines per
group, each naming the other location as its counterpart. Cost layers follow the stock through the
ledger's own transfer replay; nothing here touches costs.

**Usability (LOT-3).** Expired stock moves only into a quarantine location. Stock leaves a
quarantine location only when it is not expired, and only for a user who may *adjust* there.

**Permissions (IAZ-1, IAZ-5).** Drafting, editing, discarding and posting need *manage stock* at
both the source and the destination, *view stock* at the source to see its groups, and *adjust*
at a quarantine source; an edit needs them at the locations before and after the change. A
two-stage draft and its dispatch need them at the source only: the destination must be an
active location of the agency, but the dispatcher needs no right there (MOV-8). Receiving and
closing need *manage stock* at the destination. Others find a draft absent; any other transfer
is seen only with *view stock* at both ends. The one exception (OQ-108) is the **incoming
delivery**: a user who may receive at the destination sees, while the transfer is in transit,
its reference, when it was dispatched and by whom, the source and the destination, and each
group still in transit (item or variant, lot, expiry and remaining quantity), and nothing else
(``incoming``).
"""

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import allocation, backdating, discrepancies, ledger, units
from cya.inventory.models import (
    MAX_TRANSFER_NOTES,
    TRANSFER_MODES,
    InventoryTransfer,
    InventoryTransferEvent,
    InventoryTransferLine,
    InventoryTransferPick,
    InventoryTransferReceipt,
    InventoryTransferReceiptLine,
    InventoryTransferShortfall,
    LedgerTransaction,
    StorageLocation,
)
from cya.inventory.receiving import Access, _plain, _revision, _run, instant

HEADER_FIELDS = frozenset({"source_location_id", "destination_location_id", "notes", "mode"})
RECEIPT_LINE_FIELDS = frozenset({"pick_id", "quantity"})
MAX_CLOSE_REASON = 2000
LINE_FIELDS = frozenset({"item_id", "variant_id", "unit_conversion_id", "quantity", "picks"})
MAX_LINES = 50


# Access ---------------------------------------------------------------------------------------


def may_draft(access, source, destination, *, quarantine_source=False, mode="IMMEDIATE"):
    """Manage stock and view stock at the source, adjust at a quarantine source, and manage
    stock at the destination unless the draft is two-stage (MOV-7, MOV-8, LOT-3, IAZ-1)."""
    return (
        access.may("manage_stock", source)
        and access.may("view_stock", source)
        and (mode == "TWO_STAGE" or access.may("manage_stock", destination))
        and (not quarantine_source or access.may("adjust", source))
    )


def may_view(access, row, *, quarantine_source=None):
    """A draft is seen by those who may edit it; any other transfer by those who may view stock
    at both ends (IAZ-5: a transfer needs the permission at both endpoints). Others, including
    those who may view stock at only one end, find it absent. A receiver at the destination sees
    only the incoming delivery (``may_receive``, ``incoming``)."""
    source, destination = str(row.source_location_id), str(row.destination_location_id)
    if row.status == "DRAFT":
        if quarantine_source is None:
            quarantine_source = row.source_location.kind == "QUARANTINE"
        return may_draft(
            access, source, destination, quarantine_source=quarantine_source, mode=row.mode
        )
    return access.may("view_stock", source) and access.may("view_stock", destination)


def may_receive(access, row):
    """Receive or close a transfer in transit: manage stock at its destination (MOV-8)."""
    return row.status == "IN_TRANSIT" and access.may(
        "manage_stock", str(row.destination_location_id)
    )


# Values ---------------------------------------------------------------------------------------


def _optional_id(value, reason):
    if value is None or value == "":
        return None
    return ledger._id(value, reason)


def _header(values):
    """The header, checked for form; the locations are checked against the agency later."""
    if not isinstance(values, dict) or set(values) - HEADER_FIELDS:
        raise CommandRefused("INVALID_TRANSFER")
    source = _optional_id(values.get("source_location_id"), "LOCATION_NOT_FOUND")
    destination = _optional_id(values.get("destination_location_id"), "LOCATION_NOT_FOUND")
    if source is None:
        raise CommandRefused("SOURCE_REQUIRED")
    if destination is None:
        raise CommandRefused("DESTINATION_REQUIRED")
    if source == destination:
        raise CommandRefused("TRANSFER_SAME_LOCATION")
    mode = values.get("mode", "IMMEDIATE")
    if mode not in TRANSFER_MODES:
        raise CommandRefused("INVALID_TRANSFER_MODE")
    return {
        "source_location_id": source,
        "destination_location_id": destination,
        "mode": mode,
        "notes": ledger._text(
            values.get("notes"), limit=MAX_TRANSFER_NOTES, reason="INVALID_NOTES", multiline=True
        ),
    }


def _picks(values):
    if not isinstance(values, list | tuple) or len(values) > ledger.MAX_LINES:
        raise CommandRefused("INVALID_PICKS")
    cleaned = []
    for value in values:
        if not isinstance(value, dict) or set(value) != {"balance_id", "quantity"}:
            raise CommandRefused("INVALID_PICKS")
        cleaned.append(
            {
                "balance_id": ledger._id(value["balance_id"], "STOCK_GROUP_NOT_FOUND"),
                "quantity": allocation._quantity(value["quantity"]),
            }
        )
    return cleaned


def _lines(values):
    """Each line checked for form; quantities are whole and positive."""
    if not isinstance(values, list | tuple) or len(values) > MAX_LINES:
        raise CommandRefused("INVALID_LINES")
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
        cleaned.append(
            {
                "item_id": ledger._id(value.get("item_id"), "ITEM_NOT_FOUND"),
                "variant_id": _optional_id(value.get("variant_id"), "VARIANT_NOT_FOUND"),
                "unit_conversion_id": _optional_id(
                    value.get("unit_conversion_id"), "UNIT_NOT_FOUND"
                ),
                "quantity": quantity,
                "picks": _picks(value.get("picks", ())),
            }
        )
    return cleaned


def _require_drafting(actor, access, pairs):
    """Permission for every (source, destination, mode) named before and after (MOV-7)."""
    named = sorted({location_id for pair in pairs for location_id in pair[:2]})
    for location_id in named:
        if not access.known(location_id):
            raise CommandRefused("LOCATION_NOT_FOUND")
    kinds = dict(StorageLocation.objects.filter(pk__in=named).values_list("pk", "kind"))
    kinds = {str(pk): kind for pk, kind in kinds.items()}
    for source, destination, mode in pairs:
        if not may_draft(
            access,
            source,
            destination,
            quarantine_source=kinds.get(source) == "QUARANTINE",
            mode=mode,
        ):
            raise CommandDenied(actor)


def _check_locations(org_id, values):
    """Both ends are the agency's active, postable locations (STO-2, MOV-7)."""
    rows = {
        str(row.pk): row
        for row in StorageLocation.objects.filter(
            organization_id=org_id,
            pk__in=[values["source_location_id"], values["destination_location_id"]],
        )
    }
    for key in ("source_location_id", "destination_location_id"):
        row = rows.get(values[key])
        if row is None:
            raise CommandRefused("LOCATION_NOT_FOUND")
        if row.state != "ACTIVE":
            raise CommandRefused("LOCATION_RETIRED")
        if row.kind == "IN_TRANSIT":
            raise CommandRefused("LOCATION_NOT_POSTABLE")


def _base_quantity(org_id, source, line):
    """The line's quantity in base units, for its stocked target (CAT-2, LED-2)."""
    ((item, variant),) = ledger._targets(
        org_id,
        [{"item_id": line["item_id"], "variant_id": line["variant_id"], "location_id": source}],
        "TRANSFER",
    )
    entered = units.entered_quantity(
        item=item,
        variant=variant,
        quantity=line["quantity"],
        unit_conversion_id=line["unit_conversion_id"],
    )
    return entered["base_quantity"]


def _validate(user, header, line, quantity, picks, effective_at=None):
    # A two-stage transfer's destination is checked but needs no permission (MOV-8).
    operation = "TRANSFER_DISPATCH" if header["mode"] == "TWO_STAGE" else "TRANSFER"
    return allocation.validate(
        user,
        operation=operation,
        item_id=line["item_id"],
        variant_id=line["variant_id"],
        location_id=header["source_location_id"],
        destination_location_id=header["destination_location_id"],
        quantity=quantity,
        picks=picks,
        effective_at=effective_at,
    )


def _select(user, org_id, header, lines, as_of=None):
    """Each line's base quantity and confirmed groups, which must cover it exactly (MOV-2).

    Expiry is judged at ``as_of`` when the draft is chosen for an earlier posting (LCR-3)."""
    groups = set()
    for line in lines:
        line["base_quantity"] = _base_quantity(org_id, header["source_location_id"], line)
        if not line["picks"]:
            raise CommandRefused("SELECTION_REQUIRED")
        selection = _validate(user, header, line, line["base_quantity"], line["picks"], as_of)
        if selection.shortfall:
            raise CommandRefused("SELECTION_SHORT")
        for pick in line["picks"]:
            if pick["balance_id"] in groups:
                raise CommandRefused("DUPLICATE_STOCK_GROUP")
            groups.add(pick["balance_id"])
        line["physical_override"] = selection.physical_override
    # Each group becomes one request line of the TRANSFER posting (LED-4).
    if len(groups) > ledger.MAX_LINES:
        raise CommandRefused("TOO_MANY_STOCK_GROUPS")


def _write_lines(org_id, transfer_id, lines):
    for number, line in enumerate(lines, start=1):
        row = InventoryTransferLine.objects.create(
            organization_id=org_id,
            transfer_id=transfer_id,
            line_number=number,
            item_id=line["item_id"],
            variant_id=line["variant_id"],
            unit_conversion_id=line["unit_conversion_id"],
            quantity=line["quantity"],
            base_quantity=line["base_quantity"],
            physical_override=line["physical_override"],
        )
        InventoryTransferPick.objects.bulk_create(
            InventoryTransferPick(
                organization_id=org_id,
                line=row,
                pick_number=index,
                balance_id=pick["balance_id"],
                quantity=pick["quantity"],
            )
            for index, pick in enumerate(line["picks"], start=1)
        )


def _remove_lines(row):
    InventoryTransferPick.objects.filter(line__transfer=row).delete()
    InventoryTransferLine.objects.filter(transfer=row).delete()


def _lock(org_id, transfer_id):
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        InventoryTransfer.objects.select_for_update()
        .filter(organization_id=org_id, pk=transfer_id)
        .first()
    )
    if row is None:
        raise CommandRefused("TRANSFER_NOT_FOUND")
    return row


def _locked(org_id, transfer_id, expected):
    row = _lock(org_id, transfer_id)
    if row.status != "DRAFT":
        raise CommandRefused("TRANSFER_NOT_DRAFT")
    if row.revision != expected:
        raise CommandRefused("STALE_REVISION")
    return row, _lines_of(row)


def _pair(row):
    return (str(row.source_location_id), str(row.destination_location_id), row.mode)


def _lines_of(row):
    return list(
        InventoryTransferLine.objects.filter(transfer=row)
        .select_related("item", "variant")
        .prefetch_related("picks__balance", "picks__received", "picks__shortfall")
        .order_by("line_number")
    )


def received_quantity(pick):
    """What of a pick its transfer's receipts took in (MOV-8)."""
    return sum(line.quantity for line in pick.received.all())


def short_quantity(pick):
    """What of a pick its transfer's close wrote off as never arriving (MOV-8)."""
    try:
        return pick.shortfall.quantity
    except InventoryTransferShortfall.DoesNotExist:
        return 0


def remaining_quantity(pick):
    """What of a dispatched pick is still in transit."""
    return pick.quantity - received_quantity(pick) - short_quantity(pick)


def _ordered_picks(line):
    return sorted(line.picks.all(), key=lambda pick: pick.pick_number)


# History --------------------------------------------------------------------------------------


def snapshot(row, lines):
    """The header, lines and picks of a transfer.

    The shape is fixed, and the database binds an event's snapshot to the live rows
    (``cya_inv_transfer_evt_bi``): fourteen header keys, ``lines`` ordered by line number with
    nine keys each, and each line's ``picks`` ordered by pick number with five keys (``received``
    and ``short`` are what of the pick arrived and what was written off). Ids are strings,
    instants UTC with microseconds; absent values are null. Events written before issue #592
    have eight header keys and three per pick.
    """

    def text(value):
        return None if value is None else str(value)

    def line_values(line):
        return {
            "line_id": str(line.pk),
            "line_number": line.line_number,
            "item_id": str(line.item_id),
            "variant_id": text(line.variant_id),
            "unit_conversion_id": text(line.unit_conversion_id),
            "quantity": line.quantity,
            "base_quantity": line.base_quantity,
            "physical_override": line.physical_override,
            "picks": [
                {
                    "pick_number": pick.pick_number,
                    "balance_id": str(pick.balance_id),
                    "quantity": pick.quantity,
                    "received": received_quantity(pick),
                    "short": short_quantity(pick),
                }
                for pick in _ordered_picks(line)
            ],
        }

    return {
        "status": row.status,
        "revision": row.revision,
        "source_location_id": str(row.source_location_id),
        "destination_location_id": str(row.destination_location_id),
        "notes": row.notes,
        "posted_transaction_id": text(row.posted_transaction_id),
        "posted_at": instant(row.posted_at),
        "mode": row.mode,
        "transit_location_id": text(row.transit_location_id),
        "dispatch_transaction_id": text(row.dispatch_transaction_id),
        "dispatched_at": instant(row.dispatched_at),
        "closed_at": instant(row.closed_at),
        "close_reason": row.close_reason,
        "lines": [line_values(line) for line in lines],
    }


def _write_event(receipt, current, row, event_type, audit):
    """Append the transfer's event with its state after the change; fill the audit snapshot."""
    lines = _lines_of(row)
    previous = InventoryTransferEvent.objects.filter(transfer=row).order_by("-sequence").first()
    values = snapshot(row, lines)
    history = InventoryTransferEvent.objects.create(
        organization_id=row.organization_id,
        transfer=row,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=values,
        recorded_at=receipt.recorded_at,
    )
    audit.update(values)
    return history


def _plan(transfer_id, apply, audit, prior=None, body=None):
    return Plan(
        response_body={"transfer_id": transfer_id, **(body or {})},
        apply=apply,
        target_type="INVENTORY_TRANSFER",
        target_id=transfer_id,
        prior_snapshot=(None if prior is None else {"schema_version": 1, "values": prior}),
        new_snapshot={"schema_version": 1, "values": audit},
    )


def _header_of(row):
    return {
        "source_location_id": str(row.source_location_id),
        "destination_location_id": str(row.destination_location_id),
        "mode": row.mode,
    }


def _revalidate(user, header, existing, effective_at=None):
    """MOV-3: every line is revalidated against stock now, with expiry judged at the posting's
    effective instant (LCR-3). Under the agency lock no other posting moves these groups, and the
    ledger checks them again as it writes."""
    for line in existing:
        values = {
            "item_id": str(line.item_id),
            "variant_id": str(line.variant_id) if line.variant_id else None,
        }
        picks = [
            {"balance_id": str(pick.balance_id), "quantity": pick.quantity}
            for pick in _ordered_picks(line)
        ]
        if not picks:
            raise CommandRefused("SELECTION_REQUIRED")
        if _validate(user, header, values, line.base_quantity, picks, effective_at).shortfall:
            raise CommandRefused("SELECTION_SHORT")


def _group(pick):
    """A pick's stock group as a ledger request line names it."""
    return {
        "item_id": str(pick.balance.item_id),
        "variant_id": str(pick.balance.variant_id) if pick.balance.variant_id else None,
        "lot": pick.balance.lot,
        "expiry": pick.balance.expiry.isoformat() if pick.balance.expiry else None,
    }


# Commands -------------------------------------------------------------------------------------


def create_transfer(*, header, lines=(), as_of=None, **context):
    """Create a draft transfer between two locations, with any lines (MOV-3, MOV-7).

    ``as_of`` chooses and checks the groups as they were at an earlier instant, for a posting to
    be backdated there (LCR-3); the posting decides its own instant."""
    org_id = context["organization_id"]
    transfer_id = new_id()

    def build(actor):
        values = _header(header)
        cleaned = _lines(lines)
        pair = (values["source_location_id"], values["destination_location_id"], values["mode"])
        _require_drafting(actor, Access(actor.user), [pair])
        _check_locations(org_id, values)
        _select(actor.user, org_id, values, cleaned, backdating.as_of_instant(as_of))
        audit = {}

        def apply(receipt, current):
            row = InventoryTransfer.objects.create(
                id=transfer_id,
                organization_id=org_id,
                created_by=current.user,
                created_at=receipt.recorded_at,
                **values,
            )
            _write_lines(org_id, transfer_id, cleaned)
            _write_event(receipt, current, row, "CREATED", audit)

        return _plan(transfer_id, apply, audit)

    return _run(
        context,
        "INVENTORY_TRANSFER_CREATE",
        {"header": header, "lines": lines, **backdating.as_of_field(as_of)},
        build,
    )


def update_transfer(*, transfer_id, revision, header, lines, as_of=None, **context):
    """Replace a draft's locations, notes and all its lines; drafts only, at the current
    revision."""
    transfer_id = canonical_id(transfer_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        values = _header(header)
        cleaned = _lines(lines)
        row, existing = _locked(org_id, transfer_id, expected)
        pair = (values["source_location_id"], values["destination_location_id"], values["mode"])
        _require_drafting(actor, Access(actor.user), [_pair(row), pair])
        _check_locations(org_id, values)
        _select(actor.user, org_id, values, cleaned, backdating.as_of_instant(as_of))
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            # The picks go first: a new source's groups are checked against the saved header.
            _remove_lines(row)
            for field, value in values.items():
                setattr(row, field, value)
            row.revision += 1
            row.save(update_fields=[*values, "revision"])
            _write_lines(org_id, transfer_id, cleaned)
            _write_event(receipt, current, row, "UPDATED", audit)

        return _plan(transfer_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_TRANSFER_UPDATE",
        {
            "transfer_id": transfer_id,
            "revision": revision,
            "header": header,
            "lines": lines,
            **backdating.as_of_field(as_of),
        },
        build,
    )


def discard_transfer(*, transfer_id, revision, **context):
    """Discard a draft: it is kept, never posts and holds nothing (LED-5)."""
    transfer_id = canonical_id(transfer_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, transfer_id, expected)
        _require_drafting(actor, Access(actor.user), [_pair(row)])
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            row.status = "DISCARDED"
            row.revision += 1
            row.save(update_fields=["status", "revision"])
            _write_event(receipt, current, row, "DISCARDED", audit)

        return _plan(transfer_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_TRANSFER_DISCARD",
        {"transfer_id": transfer_id, "revision": revision},
        build,
    )


def post_transfer(*, transfer_id, revision, effective_at=None, reason="", **context):
    """Post a draft, revalidated now, as one TRANSFER transaction (MOV-3, MOV-7, LED-4).

    Effective now, or at ``effective_at`` under the agency's backdating window, with ``reason``
    beyond it (LCR-3); beyond it, the override is needed at both ends.
    """
    transfer_id = canonical_id(transfer_id)
    org_id = context["organization_id"]
    transaction_id = new_id()

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, transfer_id, expected)
        if not existing:
            raise CommandRefused("TRANSFER_HAS_NO_LINES")
        _require_drafting(actor, Access(actor.user), [_pair(row)])
        if row.mode != "IMMEDIATE":
            raise CommandRefused("TRANSFER_IS_TWO_STAGE")
        header = _header_of(row)
        _check_locations(org_id, header)
        _revalidate(actor.user, header, existing, effective_at)
        picks = [(line, pick) for line in existing for pick in _ordered_picks(line)]
        post = ledger.prepare_posting(
            actor,
            org_id,
            transaction_id,
            transaction_type="TRANSFER",
            lines=[
                {
                    "item_id": str(line.item_id),
                    "variant_id": str(line.variant_id) if line.variant_id else None,
                    "location_id": header["source_location_id"],
                    "destination_location_id": header["destination_location_id"],
                    "quantity": pick.quantity,
                    "lot": pick.balance.lot,
                    "expiry": pick.balance.expiry.isoformat() if pick.balance.expiry else None,
                }
                for line, pick in picks
            ],
            effective_at=effective_at,
            reason=reason,
        )
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            post(receipt, current)
            row.status = "POSTED"
            row.posted_transaction_id = transaction_id
            row.posted_at = receipt.recorded_at
            row.revision += 1
            row.save(update_fields=["status", "posted_transaction", "posted_at", "revision"])
            _write_event(receipt, current, row, "POSTED", audit)

        return _plan(transfer_id, apply, audit, prior, {"transaction_id": transaction_id})

    return _run(
        context,
        "INVENTORY_TRANSFER_POST",
        {
            "transfer_id": transfer_id,
            "revision": revision,
            **backdating.request_fields(effective_at, reason),
        },
        build,
    )


def transit_name(transfer_id):
    """The name of a transfer's in-transit location (MOV-8): after the transfer it belongs to."""
    return f"In transit: transfer {reference(transfer_id)}"


def dispatch_transfer(*, transfer_id, revision, effective_at=None, reason="", **context):
    """Dispatch a two-stage draft, revalidated now (MOV-8, MOV-3, LED-4).

    One TRANSFER transaction moves every confirmed group from the source into the transfer's own
    new in-transit location. It needs the drafting rights at the source only; the destination
    must still be an active location of the agency. It may be backdated (``effective_at``,
    ``reason``, LCR-3); beyond the window the override is needed at the source only.
    """
    transfer_id = canonical_id(transfer_id)
    org_id = context["organization_id"]
    transaction_id = new_id()
    transit_id = new_id()

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, transfer_id, expected)
        if not existing:
            raise CommandRefused("TRANSFER_HAS_NO_LINES")
        _require_drafting(actor, Access(actor.user), [_pair(row)])
        if row.mode != "TWO_STAGE":
            raise CommandRefused("TRANSFER_NOT_TWO_STAGE")
        header = _header_of(row)
        _check_locations(org_id, header)
        _revalidate(actor.user, header, existing, effective_at)
        picks = [pick for line in existing for pick in _ordered_picks(line)]
        post = ledger.prepare_posting(
            actor,
            org_id,
            transaction_id,
            transaction_type="TRANSFER",
            lines=[
                {
                    **_group(pick),
                    "location_id": header["source_location_id"],
                    "destination_location_id": transit_id,
                    "quantity": pick.quantity,
                }
                for pick in picks
            ],
            transit={
                "location_id": transit_id,
                "destination_id": header["destination_location_id"],
                "authority_id": None,
            },
            effective_at=effective_at,
            reason=reason,
        )
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            # Named after the transfer; a top-level name is not unique on its own (STO-1), so
            # the full id is used in the rare case the short one is taken.
            name = transit_name(transfer_id)
            if StorageLocation.objects.filter(
                organization_id=org_id, parent__isnull=True, name=name
            ).exists():
                name = f"In transit: transfer {transfer_id}"
            StorageLocation.objects.create(
                id=transit_id,
                organization_id=org_id,
                parent=None,
                name=name,
                kind="IN_TRANSIT",
                transfer_id=transfer_id,
            )
            post(receipt, current)
            row.status = "IN_TRANSIT"
            row.transit_location_id = transit_id
            row.dispatch_transaction_id = transaction_id
            row.dispatched_at = receipt.recorded_at
            row.revision += 1
            row.save(
                update_fields=[
                    "status",
                    "transit_location",
                    "dispatch_transaction",
                    "dispatched_at",
                    "revision",
                ]
            )
            history = _write_event(receipt, current, row, "DISPATCHED", audit)
            # IRP-1 (issue #602): awaiting receipt at the destination.
            from cya.inventory import notices

            notices.transfer_dispatched(receipt, row, history)

        return _plan(
            transfer_id,
            apply,
            audit,
            prior,
            {"transaction_id": transaction_id, "transit_location_id": transit_id},
        )

    return _run(
        context,
        "INVENTORY_TRANSFER_DISPATCH",
        {
            "transfer_id": transfer_id,
            "revision": revision,
            **backdating.request_fields(effective_at, reason),
        },
        build,
    )


def _locked_in_transit(actor, org_id, transfer_id, expected):
    """The transfer in transit, locked, for a receiver at its destination (MOV-8, IAZ-5).

    Anyone who may neither receive it nor view it finds it absent; a user who may view it but
    not receive it is denied.
    """
    row = _lock(org_id, transfer_id)
    access = Access(actor.user)
    if not access.may("manage_stock", str(row.destination_location_id)):
        if row.status != "DRAFT" and may_view(access, row):
            raise CommandDenied(actor)
        raise CommandRefused("TRANSFER_NOT_FOUND")
    if row.status != "IN_TRANSIT":
        raise CommandRefused("TRANSFER_NOT_IN_TRANSIT")
    if row.revision != expected:
        raise CommandRefused("STALE_REVISION")
    return row, _lines_of(row)


def _receipt_lines(values, picks):
    """The received quantity per pick: 0 up to what is still in transit, not all zero."""
    if not isinstance(values, list | tuple) or len(values) > ledger.MAX_LINES:
        raise CommandRefused("INVALID_RECEIPT")
    by_id = {str(pick.pk): pick for pick in picks}
    received = {}
    for value in values:
        if not isinstance(value, dict) or set(value) != RECEIPT_LINE_FIELDS:
            raise CommandRefused("INVALID_RECEIPT")
        pick_id = ledger._id(value["pick_id"], "STOCK_GROUP_NOT_FOUND")
        quantity = value["quantity"]
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0:
            raise CommandRefused("INVALID_QUANTITY")
        pick = by_id.get(pick_id)
        if pick is None:
            raise CommandRefused("STOCK_GROUP_NOT_FOUND")
        if pick_id in received:
            raise CommandRefused("DUPLICATE_STOCK_GROUP")
        if quantity > remaining_quantity(pick):
            raise CommandRefused("RECEIPT_EXCEEDS_TRANSIT")
        received[pick_id] = quantity
    chosen = [(pick, received[str(pick.pk)]) for pick in picks if received.get(str(pick.pk))]
    if not chosen:
        raise CommandRefused("NOTHING_RECEIVED")
    return chosen


def receive_transfer(
    *, transfer_id, revision, lines, notes="", effective_at=None, reason="", **context
):
    """Receive what arrived of a transfer in transit, at its destination (MOV-8).

    ``lines`` give each group's received quantity (``pick_id``, ``quantity``): from 0 up to what
    of it is still in transit, at least one above 0. One TRANSFER transaction moves them from the
    in-transit location to the destination. When nothing is left in transit the transfer is
    RECEIVED and its in-transit location retired, in the same command.

    A receipt may be backdated (``effective_at``, ``reason``, LCR-3), never before the dispatch
    (``EFFECTIVE_BEFORE_DISPATCH``); beyond the window the override is needed at the destination
    only.
    """
    transfer_id = canonical_id(transfer_id)
    org_id = context["organization_id"]
    transaction_id = new_id()
    receipt_id = new_id()

    def build(actor):
        expected = _revision(revision)
        text = ledger._text(notes, limit=MAX_TRANSFER_NOTES, reason="INVALID_NOTES", multiline=True)
        row, existing = _locked_in_transit(actor, org_id, transfer_id, expected)
        dispatched = _after_dispatch(row, effective_at)
        picks = [pick for line in existing for pick in _ordered_picks(line)]
        chosen = _receipt_lines(lines, picks)
        transit_id = str(row.transit_location_id)
        destination = str(row.destination_location_id)
        post = ledger.prepare_posting(
            actor,
            org_id,
            transaction_id,
            transaction_type="TRANSFER",
            lines=[
                {
                    **_group(pick),
                    "location_id": transit_id,
                    "destination_location_id": destination,
                    "quantity": quantity,
                }
                for pick, quantity in chosen
            ],
            transit={
                "location_id": transit_id,
                "destination_id": destination,
                "authority_id": destination,
            },
            effective_at=effective_at,
            reason=reason,
        )
        taken = {str(pick.pk): quantity for pick, quantity in chosen}
        finished = all(remaining_quantity(pick) == taken.get(str(pick.pk), 0) for pick in picks)
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            backdating.not_before(
                effective_at or receipt.recorded_at, dispatched, "EFFECTIVE_BEFORE_DISPATCH"
            )
            post(receipt, current)
            number = InventoryTransferReceipt.objects.filter(transfer=row).count() + 1
            record = InventoryTransferReceipt.objects.create(
                id=receipt_id,
                organization_id=org_id,
                transfer=row,
                receipt_number=number,
                ledger_transaction_id=transaction_id,
                notes=text,
            )
            InventoryTransferReceiptLine.objects.bulk_create(
                InventoryTransferReceiptLine(
                    organization_id=org_id, receipt=record, pick=pick, quantity=quantity
                )
                for pick, quantity in chosen
            )
            fields = ["revision"]
            if finished:
                _retire_transit(row)
                row.status = "RECEIVED"
                row.closed_at = receipt.recorded_at
                fields += ["status", "closed_at"]
            row.revision += 1
            row.save(update_fields=fields)
            _write_event(receipt, current, row, "RECEIVED", audit)

        return _plan(
            transfer_id,
            apply,
            audit,
            prior,
            {"transaction_id": transaction_id, "receipt_id": receipt_id},
        )

    return _run(
        context,
        "INVENTORY_TRANSFER_RECEIVE",
        {
            "transfer_id": transfer_id,
            "revision": revision,
            "lines": lines,
            "notes": notes,
            **backdating.request_fields(effective_at, reason),
        },
        build,
    )


def _after_dispatch(row, effective_at):
    """Refuse a receipt or close effective before the dispatch (MOV-8, LCR-3); return the
    dispatch's instant, for ``apply`` to check a posting effective now against its recorded
    instant, which a clock set back could put before the dispatch."""
    dispatched = (
        LedgerTransaction.objects.filter(pk=row.dispatch_transaction_id)
        .values_list("effective_at", flat=True)
        .first()
    )
    backdating.not_before(effective_at, dispatched, "EFFECTIVE_BEFORE_DISPATCH")
    return dispatched


def _retire_transit(row):
    """Retire the transfer's in-transit location, now empty, in the command that emptied it."""
    StorageLocation.objects.filter(pk=row.transit_location_id, state="ACTIVE").update(
        state="RETIRED"
    )


def close_transfer(*, transfer_id, revision, reason, effective_at=None, **context):
    """Close a transfer in transit short, with a reason (MOV-8, DSC-1).

    One TRANSIT_SHORTFALL transaction writes off what of each group never arrived; each such
    group gets a shortfall row and a TRANSFER_SHORT discrepancy at the destination. The in-transit
    location is retired and the transfer CLOSED, in the same command.

    A close may be backdated (``effective_at``, LCR-3), never before the dispatch or a receipt
    already recorded (``EFFECTIVE_BEFORE_DISPATCH``, ``EFFECTIVE_BEFORE_RECEIPT``); its reason
    serves beyond the window, where the override is needed at the destination only.
    """
    transfer_id = canonical_id(transfer_id)
    org_id = context["organization_id"]
    transaction_id = new_id()

    def build(actor):
        expected = _revision(revision)
        why = ledger._text(
            reason, limit=MAX_CLOSE_REASON, reason="INVALID_CLOSE_REASON", multiline=True
        )
        if not why.strip():
            raise CommandRefused("CLOSE_REASON_REQUIRED")
        row, existing = _locked_in_transit(actor, org_id, transfer_id, expected)
        dispatched = _after_dispatch(row, effective_at)
        latest = (
            row.receipts.order_by("-ledger_transaction__effective_at")
            .values_list("ledger_transaction__effective_at", flat=True)
            .first()
        )
        backdating.not_before(effective_at, latest, "EFFECTIVE_BEFORE_RECEIPT")
        short = [
            (pick, remaining_quantity(pick))
            for line in existing
            for pick in _ordered_picks(line)
            if remaining_quantity(pick) > 0
        ]
        if not short:
            raise CommandRefused("NOTHING_IN_TRANSIT")
        transit_id = str(row.transit_location_id)
        destination = str(row.destination_location_id)
        post = ledger.prepare_posting(
            actor,
            org_id,
            transaction_id,
            transaction_type="TRANSIT_SHORTFALL",
            lines=[
                {**_group(pick), "location_id": transit_id, "quantity": quantity}
                for pick, quantity in short
            ],
            reason=why,
            transit={
                "location_id": transit_id,
                "destination_id": destination,
                "authority_id": destination,
            },
            effective_at=effective_at,
        )
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            # Effective now is the recorded instant, which a clock set back could put first.
            instant = effective_at or receipt.recorded_at
            backdating.not_before(instant, dispatched, "EFFECTIVE_BEFORE_DISPATCH")
            backdating.not_before(instant, latest, "EFFECTIVE_BEFORE_RECEIPT")
            created = post(receipt, current)
            transaction = LedgerTransaction.objects.get(pk=transaction_id)
            location = StorageLocation.objects.get(pk=destination)
            opened = []
            for (pick, quantity), line in zip(short, created, strict=True):
                found = discrepancies.open_discrepancy(
                    receipt,
                    current,
                    kind="TRANSFER_SHORT",
                    location=location,
                    summary=(
                        f"{quantity} never arrived from a transfer in transit, written off when "
                        "it was closed"
                    ),
                    item=pick.balance.item,
                    variant=pick.balance.variant,
                    lot=pick.balance.lot,
                    expiry=pick.balance.expiry,
                    quantity=quantity,
                    source_transaction=transaction,
                )
                InventoryTransferShortfall.objects.create(
                    organization_id=org_id,
                    transfer=row,
                    pick=pick,
                    quantity=quantity,
                    ledger_line=line,
                    discrepancy=found,
                )
                opened.append(found)
            _retire_transit(row)
            row.status = "CLOSED"
            row.closed_at = receipt.recorded_at
            row.close_reason = why
            row.revision += 1
            row.save(update_fields=["status", "closed_at", "close_reason", "revision"])
            history = _write_event(receipt, current, row, "CLOSED", audit)
            if opened:
                from cya.inventory import notices

                notices.transfer_received_short(receipt, row, history, opened)

        return _plan(transfer_id, apply, audit, prior, {"transaction_id": transaction_id})

    return _run(
        context,
        "INVENTORY_TRANSFER_CLOSE",
        {
            "transfer_id": transfer_id,
            "revision": revision,
            "reason": reason,
            **backdating.effective_field(effective_at),
        },
        build,
    )


# Reading --------------------------------------------------------------------------------------

LIST_SCAN = 2000


def visible_transfers(user, status, *, limit=200, show_archived=True):
    """Transfers of one status that ``user`` may see, newest first (IAZ-5).

    Returns (transfers, more). Only the newest LIST_SCAN transfers of the status are considered.
    """
    from cya.inventory import archive  # archive imports this module's neighbours

    access = Access(user)
    rows = InventoryTransfer.objects.filter(
        organization_id=user.organization_id, status=status
    ).select_related("source_location", "destination_location")
    rows = archive.hide(rows, user.organization_id, "TRANSFER", show_archived=show_archived)
    rows = list(rows.order_by("-created_at", "-id")[:LIST_SCAN])
    shown = [row for row in rows if may_view(access, row)]
    return shown[:limit], len(shown) > limit or len(rows) == LIST_SCAN


def in_transit_totals(user):
    """How many transfers in transit ``user`` may see, and how many they may receive, in full."""
    access = Access(user)
    seen = receivable = 0
    for row in InventoryTransfer.objects.filter(
        organization_id=user.organization_id, status="IN_TRANSIT"
    ).iterator():
        seen += may_view(access, row)
        receivable += may_receive(access, row)
    return seen, receivable


def reference(transfer_id):
    """A transfer's short reference, as its pages and its in-transit location name it."""
    return str(transfer_id)[:8]


def incoming_transfers(user, *, limit=200):
    """Transfers in transit that ``user`` may receive, oldest dispatch first (MOV-8, OQ-108).

    Returns (deliveries, more), for the incoming deliveries on the transfer list. The owner's
    decision allows that list exactly four fields of each delivery (LISTED_FIELDS): its reference,
    when it was dispatched, the source and the destination, with the id its receive link needs.
    Never the transfer itself or the dispatcher, which only the receive page shows.
    """
    access = Access(user)
    rows = list(
        InventoryTransfer.objects.filter(organization_id=user.organization_id, status="IN_TRANSIT")
        .select_related(*DELIVERY_RELATED)
        .order_by("dispatched_at", "id")[:LIST_SCAN]
    )
    shown = [
        {field: delivery[field] for field in ("transfer_id", *LISTED_FIELDS)}
        for delivery in (_delivery(row) for row in rows if may_receive(access, row))
    ]
    return shown[:limit], len(shown) > limit or len(rows) == LIST_SCAN


# What the transfer list shows of an incoming delivery (OQ-108, owner 2026-12-17).
LISTED_FIELDS = ("reference", "dispatched_at", "source_name", "destination_name")

DELIVERY_RELATED = (
    "source_location",
    "destination_location",
    "dispatch_transaction__actor_user",
)


def _delivery(row):
    return {
        "transfer_id": str(row.pk),
        "reference": reference(row.pk),
        "dispatched_at": row.dispatched_at,
        "dispatched_by": row.dispatch_transaction.actor_user.display_name,
        "source_location_id": str(row.source_location_id),
        "source_name": row.source_location.name,
        "destination_location_id": str(row.destination_location_id),
        "destination_name": row.destination_location.name,
        "revision": row.revision,
    }


def incoming(user, transfer_id):
    """The incoming delivery of a transfer in transit, for a user who may receive it (OQ-108).

    Exactly (option B): its reference, when it was dispatched and by whom, the source and the
    destination, and for each stock group still in transit its item or variant, lot, expiry and
    remaining quantity (and the pick id and revision a receipt names). Not notes, history, other
    receipts or costs. Returns None when the user may not receive it or it is not in transit:
    absent.
    """
    try:
        transfer_id = canonical_id(transfer_id)
    except ValueError:
        return None
    row = (
        InventoryTransfer.objects.filter(organization_id=user.organization_id, pk=transfer_id)
        .select_related(*DELIVERY_RELATED)
        .first()
    )
    if row is None or not may_receive(Access(user), row):
        return None
    groups = []
    for line in _lines_of(row):
        for pick in _ordered_picks(line):
            remaining = remaining_quantity(pick)
            if remaining > 0:
                groups.append(
                    {
                        "pick_id": str(pick.pk),
                        "item": pick.balance.item,
                        "variant": pick.balance.variant,
                        "lot": pick.balance.lot,
                        "expiry": pick.balance.expiry,
                        "remaining": remaining,
                    }
                )
    return {**_delivery(row), "groups": groups}


__all__ = [
    "Access",
    "close_transfer",
    "create_transfer",
    "discard_transfer",
    "dispatch_transfer",
    "incoming",
    "incoming_transfers",
    "may_draft",
    "may_receive",
    "may_view",
    "post_transfer",
    "receive_transfer",
    "reference",
    "remaining_quantity",
    "snapshot",
    "update_transfer",
    "visible_transfers",
    "_plain",
]
