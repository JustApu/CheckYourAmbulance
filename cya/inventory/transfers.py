"""Immediate transfers between locations (SPEC 10.8 MOV-2, MOV-3, MOV-7, 10.7 LED-4, LED-5;
issue #591).

A transfer names a **source** and a **destination** storage location on its header, and its
**lines** each name the item or variant moved, the quantity (in the base unit or an active
packaging unit) and the stock groups at the source the user confirmed (MOV-2). It is **drafted**,
then **posted** as one TRANSFER ledger transaction, or discarded (MOV-3). Every change is an
audited command with an operation id (AUD-1, REC-4). Two-stage transfers through an in-transit
location are issue #592 and not handled here: an in-transit location is never a source or a
destination of an immediate transfer (``LOCATION_NOT_POSTABLE``).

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
at a quarantine source; an edit needs them at the locations before and after the change. Others
find a draft absent; a posted or discarded transfer is seen only with *view stock* at both ends.
"""

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import allocation, ledger, units
from cya.inventory.models import (
    MAX_TRANSFER_NOTES,
    InventoryTransfer,
    InventoryTransferEvent,
    InventoryTransferLine,
    InventoryTransferPick,
    StorageLocation,
)
from cya.inventory.receiving import Access, _plain, _revision, _run, instant

HEADER_FIELDS = frozenset({"source_location_id", "destination_location_id", "notes"})
LINE_FIELDS = frozenset({"item_id", "variant_id", "unit_conversion_id", "quantity", "picks"})
MAX_LINES = 50


# Access ---------------------------------------------------------------------------------------


def may_draft(access, source, destination, *, quarantine_source=False):
    """Manage stock at both ends, view stock at the source and adjust at a quarantine source
    (MOV-7, LOT-3, IAZ-1)."""
    return (
        access.may("manage_stock", source)
        and access.may("view_stock", source)
        and access.may("manage_stock", destination)
        and (not quarantine_source or access.may("adjust", source))
    )


def may_view(access, row, *, quarantine_source=None):
    """A draft is seen by those who may edit it; a posted or discarded transfer by those who may
    view stock at both ends (IAZ-5: a transfer needs the permission at both endpoints). Others,
    including those who may view stock at only one end, find it absent."""
    source, destination = str(row.source_location_id), str(row.destination_location_id)
    if row.status == "DRAFT":
        if quarantine_source is None:
            quarantine_source = row.source_location.kind == "QUARANTINE"
        return may_draft(access, source, destination, quarantine_source=quarantine_source)
    return access.may("view_stock", source) and access.may("view_stock", destination)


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
    return {
        "source_location_id": source,
        "destination_location_id": destination,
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
    """Permission at every (source, destination) pair named before and after (MOV-7)."""
    named = sorted({location_id for pair in pairs for location_id in pair})
    for location_id in named:
        if not access.known(location_id):
            raise CommandRefused("LOCATION_NOT_FOUND")
    kinds = dict(StorageLocation.objects.filter(pk__in=named).values_list("pk", "kind"))
    kinds = {str(pk): kind for pk, kind in kinds.items()}
    for source, destination in pairs:
        if not may_draft(
            access, source, destination, quarantine_source=kinds.get(source) == "QUARANTINE"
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


def _validate(user, header, line, quantity, picks):
    return allocation.validate(
        user,
        operation="TRANSFER",
        item_id=line["item_id"],
        variant_id=line["variant_id"],
        location_id=header["source_location_id"],
        destination_location_id=header["destination_location_id"],
        quantity=quantity,
        picks=picks,
    )


def _select(user, org_id, header, lines):
    """Each line's base quantity and confirmed groups, which must cover it exactly (MOV-2)."""
    groups = set()
    for line in lines:
        line["base_quantity"] = _base_quantity(org_id, header["source_location_id"], line)
        if not line["picks"]:
            raise CommandRefused("SELECTION_REQUIRED")
        selection = _validate(user, header, line, line["base_quantity"], line["picks"])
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


def _locked(org_id, transfer_id, expected):
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        InventoryTransfer.objects.select_for_update()
        .filter(organization_id=org_id, pk=transfer_id)
        .first()
    )
    if row is None:
        raise CommandRefused("TRANSFER_NOT_FOUND")
    if row.status != "DRAFT":
        raise CommandRefused("TRANSFER_NOT_DRAFT")
    if row.revision != expected:
        raise CommandRefused("STALE_REVISION")
    return row, _lines_of(row)


def _pair(row):
    return (str(row.source_location_id), str(row.destination_location_id))


def _lines_of(row):
    return list(
        InventoryTransferLine.objects.filter(transfer=row)
        .select_related("item", "variant")
        .prefetch_related("picks__balance")
        .order_by("line_number")
    )


def _ordered_picks(line):
    return sorted(line.picks.all(), key=lambda pick: pick.pick_number)


# History --------------------------------------------------------------------------------------


def snapshot(row, lines):
    """The header, lines and picks of a transfer.

    The shape is fixed, and the database binds an event's snapshot to the live rows
    (``cya_inv_transfer_evt_bi``): eight header keys, ``lines`` ordered by line number with nine
    keys each, and each line's ``picks`` ordered by pick number with three keys. Ids are strings,
    ``posted_at`` an UTC instant with microseconds; absent values are null.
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
        "lines": [line_values(line) for line in lines],
    }


def _write_event(receipt, current, row, event_type, audit):
    """Append the transfer's event with its state after the change; fill the audit snapshot."""
    lines = _lines_of(row)
    previous = InventoryTransferEvent.objects.filter(transfer=row).order_by("-sequence").first()
    values = snapshot(row, lines)
    InventoryTransferEvent.objects.create(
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


def _plan(transfer_id, apply, audit, prior=None, body=None):
    return Plan(
        response_body={"transfer_id": transfer_id, **(body or {})},
        apply=apply,
        target_type="INVENTORY_TRANSFER",
        target_id=transfer_id,
        prior_snapshot=(None if prior is None else {"schema_version": 1, "values": prior}),
        new_snapshot={"schema_version": 1, "values": audit},
    )


# Commands -------------------------------------------------------------------------------------


def create_transfer(*, header, lines=(), **context):
    """Create a draft transfer between two locations, with any lines (MOV-3, MOV-7)."""
    org_id = context["organization_id"]
    transfer_id = new_id()

    def build(actor):
        values = _header(header)
        cleaned = _lines(lines)
        pair = (values["source_location_id"], values["destination_location_id"])
        _require_drafting(actor, Access(actor.user), [pair])
        _check_locations(org_id, values)
        _select(actor.user, org_id, values, cleaned)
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

    return _run(context, "INVENTORY_TRANSFER_CREATE", {"header": header, "lines": lines}, build)


def update_transfer(*, transfer_id, revision, header, lines, **context):
    """Replace a draft's locations, notes and all its lines; drafts only, at the current
    revision."""
    transfer_id = canonical_id(transfer_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        values = _header(header)
        cleaned = _lines(lines)
        row, existing = _locked(org_id, transfer_id, expected)
        pair = (values["source_location_id"], values["destination_location_id"])
        _require_drafting(actor, Access(actor.user), [_pair(row), pair])
        _check_locations(org_id, values)
        _select(actor.user, org_id, values, cleaned)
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
        {"transfer_id": transfer_id, "revision": revision, "header": header, "lines": lines},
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


def post_transfer(*, transfer_id, revision, **context):
    """Post a draft, revalidated now, as one TRANSFER transaction (MOV-3, MOV-7, LED-4)."""
    transfer_id = canonical_id(transfer_id)
    org_id = context["organization_id"]
    transaction_id = new_id()

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, transfer_id, expected)
        if not existing:
            raise CommandRefused("TRANSFER_HAS_NO_LINES")
        _require_drafting(actor, Access(actor.user), [_pair(row)])
        header = {
            "source_location_id": str(row.source_location_id),
            "destination_location_id": str(row.destination_location_id),
        }
        _check_locations(org_id, header)
        # MOV-3: every line is revalidated against stock now. Under the agency lock no other
        # posting moves these groups, and the ledger checks them again as it writes.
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
            if _validate(actor.user, header, values, line.base_quantity, picks).shortfall:
                raise CommandRefused("SELECTION_SHORT")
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
        {"transfer_id": transfer_id, "revision": revision},
        build,
    )


# Reading --------------------------------------------------------------------------------------

LIST_SCAN = 2000


def visible_transfers(user, status, *, limit=200):
    """Transfers of one status that ``user`` may see, newest first (IAZ-5).

    Returns (transfers, more). Only the newest LIST_SCAN transfers of the status are considered.
    """
    access = Access(user)
    rows = list(
        InventoryTransfer.objects.filter(organization_id=user.organization_id, status=status)
        .select_related("source_location", "destination_location")
        .order_by("-created_at", "-id")[:LIST_SCAN]
    )
    shown = [row for row in rows if may_view(access, row)]
    return shown[:limit], len(shown) > limit or len(rows) == LIST_SCAN


__all__ = [
    "Access",
    "create_transfer",
    "discard_transfer",
    "may_draft",
    "may_view",
    "post_transfer",
    "snapshot",
    "update_transfer",
    "visible_transfers",
    "_plain",
]
