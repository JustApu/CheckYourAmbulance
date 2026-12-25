"""Stock dispositions (SPEC 10.8 MOV-3, MOV-11, 10.7 LED-5, CST-2; issue #594).

A disposition records stock written off a location: expired, damaged, discarded, returned to a
supplier, or another reason the agency defines. It is **drafted**, then **posted** as one
DISPOSITION ledger transaction, or discarded (MOV-3). Every change is an audited command with an
operation id (AUD-1, REC-4).

**Picks, not overdraw.** Each line names the stock groups the user confirmed (MOV-2). A
disposition has no overdraw: saving and posting require the picks to cover the line exactly and
to be no larger than their groups hold, or the command refuses. Unlike a routine withdrawal, a
disposition may take usable, expired, held or quarantined stock, but never in-transit stock
(LOT-3/4, MOV-12). The ledger rechecks this at posting.

**Reasons and suppliers.** The header names an agency disposition reason (MOV-11, IAZ-2). Only
the seeded ``RETURNED_TO_SUPPLIER`` reason names a supplier; the supplier is active when chosen,
and a draft keeps a reason/supplier deactivated later. The ledger reason is an immutable string
built from the reason and supplier names; the document and its events keep ids and names.

**Permissions (IAZ-1, IAZ-5).** Drafting, editing, discarding and posting need *adjust* at every
line's location and *view stock* there to see its groups; an empty draft needs adjust at one
active location or more. Others find a draft absent; a posted or discarded disposition is seen
with view stock at one of its lines' locations. Reason settings need *inventory settings* at the
agency root.

**History and cost.** Each command appends one ``inventory_disposition_event`` with the header,
lines and picks after the change. Posting consumes the confirmed groups' layers first in, first
out through the existing ``costs``/ledger replay (CST-2); no cost table is written here.
"""

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import allocation, backdating, ledger, units
from cya.inventory.models import (
    MAX_DISPOSITION_NOTES,
    InventoryDisposition,
    InventoryDispositionEvent,
    InventoryDispositionLine,
    InventoryDispositionPick,
    InventoryDispositionReason,
    LedgerTransaction,
    Supplier,
)
from cya.inventory.receiving import Access, _revision, _run, instant

HEADER_FIELDS = frozenset({"reason_id", "supplier_id", "notes"})
LINE_FIELDS = frozenset(
    {"item_id", "variant_id", "unit_conversion_id", "quantity", "location_id", "picks"}
)
MAX_LINES = 50


# Access ---------------------------------------------------------------------------------------


def may_draft(access, locations):
    """Adjust (and view stock, to see the groups) at every named location (MOV-11, IAZ-1)."""
    if not locations:
        return access.anywhere("adjust")
    return all(
        access.may("adjust", location_id) and access.may("view_stock", location_id)
        for location_id in locations
    )


def may_view(access, status, locations):
    """A draft is seen by those who may edit it; a posted/discarded one by view stock (IAZ-5)."""
    if status == "DRAFT" or not locations:
        return may_draft(access, locations)
    return any(access.may("view_stock", location_id) for location_id in locations)


def line_locations(disposition_ids):
    """Each disposition's line locations: {disposition id: set of location ids}."""
    found = {str(disposition_id): set() for disposition_id in disposition_ids}
    for disposition_id, location_id in InventoryDispositionLine.objects.filter(
        disposition_id__in=list(found)
    ).values_list("disposition_id", "location_id"):
        found[str(disposition_id)].add(str(location_id))
    return found


# Values ---------------------------------------------------------------------------------------


def _optional_id(value, reason):
    if value is None or value == "":
        return None
    return ledger._id(value, reason)


def _header(org_id, values, current=None):
    """The reason, optional supplier and notes, checked against the agency (MOV-11)."""
    if not isinstance(values, dict) or set(values) - HEADER_FIELDS:
        raise CommandRefused("INVALID_DISPOSITION")
    reason_id = _optional_id(values.get("reason_id"), "DISPOSITION_REASON_NOT_FOUND")
    if reason_id is None:
        raise CommandRefused("DISPOSITION_REASON_REQUIRED")
    reason = (
        InventoryDispositionReason.objects.select_for_update()
        .filter(organization_id=org_id, pk=reason_id)
        .first()
    )
    if reason is None:
        raise CommandRefused("DISPOSITION_REASON_NOT_FOUND")
    kept_reason = current is not None and str(current.reason_id) == str(reason.pk)
    if not reason.active and not kept_reason:
        raise CommandRefused("DISPOSITION_REASON_INACTIVE")
    supplier_id = _optional_id(values.get("supplier_id"), "SUPPLIER_NOT_FOUND")
    if reason.supplier_required and supplier_id is None:
        raise CommandRefused("SUPPLIER_REQUIRED")
    if not reason.supplier_required and supplier_id is not None:
        raise CommandRefused("SUPPLIER_NOT_ALLOWED")
    supplier = None
    if supplier_id is not None:
        supplier = (
            Supplier.objects.select_for_update()
            .filter(organization_id=org_id, pk=supplier_id)
            .first()
        )
        if supplier is None:
            raise CommandRefused("SUPPLIER_NOT_FOUND")
        kept_supplier = current is not None and str(current.supplier_id) == str(supplier.pk)
        if not supplier.active and not kept_supplier:
            raise CommandRefused("SUPPLIER_INACTIVE")
    return {
        "reason": reason,
        "supplier": supplier,
        "notes": ledger._text(
            values.get("notes"),
            limit=MAX_DISPOSITION_NOTES,
            reason="INVALID_NOTES",
            multiline=True,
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
                "location_id": ledger._id(value.get("location_id"), "LOCATION_NOT_FOUND"),
                "picks": _picks(value.get("picks", ())),
            }
        )
    return cleaned


def _require_drafting(actor, access, lines, existing):
    """Adjust and view stock at every location named before and after (MOV-11, IAZ-1)."""
    locations = {line["location_id"] for line in lines} | {str(row.location_id) for row in existing}
    for location_id in sorted(locations):
        if not access.known(location_id):
            raise CommandRefused("LOCATION_NOT_FOUND")
    if not may_draft(access, locations):
        raise CommandDenied(actor)


def _base_quantity(org_id, line):
    """The line's base quantity for its stocked target (CAT-2, LED-2)."""
    ((item, variant),) = ledger._targets(
        org_id,
        [
            {
                "item_id": line["item_id"],
                "variant_id": line["variant_id"],
                "location_id": line["location_id"],
            }
        ],
        "DISPOSITION",
    )
    return units.entered_quantity(
        item=item,
        variant=variant,
        quantity=line["quantity"],
        unit_conversion_id=line["unit_conversion_id"],
    )["base_quantity"]


def _select(user, org_id, lines):
    """Each line's base quantity and exact picks, checked against current stock (MOV-2)."""
    if sum(len(line["picks"]) for line in lines) > ledger.MAX_LINES:
        raise CommandRefused("INVALID_PICKS")
    groups = set()
    for line in lines:
        base = _base_quantity(org_id, line)
        line["base_quantity"] = base
        if not line["picks"]:
            raise CommandRefused("SELECTION_REQUIRED")
        selection = allocation.validate(
            user,
            operation="DISPOSITION",
            item_id=line["item_id"],
            variant_id=line["variant_id"],
            location_id=line["location_id"],
            quantity=base,
            picks=line["picks"],
        )
        if selection.shortfall:
            raise CommandRefused("SELECTION_SHORT")
        for pick in line["picks"]:
            if pick["balance_id"] in groups:
                raise CommandRefused("DUPLICATE_STOCK_GROUP")
            groups.add(pick["balance_id"])
        line["physical_override"] = selection.physical_override


def _write_lines(org_id, disposition_id, lines):
    for number, line in enumerate(lines, start=1):
        row = InventoryDispositionLine.objects.create(
            organization_id=org_id,
            disposition_id=disposition_id,
            line_number=number,
            item_id=line["item_id"],
            variant_id=line["variant_id"],
            unit_conversion_id=line["unit_conversion_id"],
            quantity=line["quantity"],
            base_quantity=line["base_quantity"],
            location_id=line["location_id"],
            physical_override=line["physical_override"],
        )
        InventoryDispositionPick.objects.bulk_create(
            InventoryDispositionPick(
                organization_id=org_id,
                line=row,
                pick_number=index,
                balance_id=pick["balance_id"],
                quantity=pick["quantity"],
            )
            for index, pick in enumerate(line["picks"], start=1)
        )


def _remove_lines(row):
    InventoryDispositionPick.objects.filter(line__disposition=row).delete()
    InventoryDispositionLine.objects.filter(disposition=row).delete()


def _locked(org_id, disposition_id, expected):
    from cya.accounts.models import Organization

    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        InventoryDisposition.objects.select_for_update()
        .filter(organization_id=org_id, pk=disposition_id)
        .first()
    )
    if row is None:
        raise CommandRefused("DISPOSITION_NOT_FOUND")
    if row.status != "DRAFT":
        raise CommandRefused("DISPOSITION_NOT_DRAFT")
    if row.revision != expected:
        raise CommandRefused("STALE_REVISION")
    return row, _lines_of(row)


def _lines_of(row):
    return list(
        InventoryDispositionLine.objects.filter(disposition=row)
        .select_related("item", "variant", "location")
        .prefetch_related("picks__balance__location")
        .order_by("line_number")
    )


def _ordered_picks(line):
    return sorted(line.picks.all(), key=lambda pick: pick.pick_number)


def _stored_lines(lines):
    """The saved lines as command input, for revalidation at posting."""
    return [
        {
            "item_id": str(line.item_id),
            "variant_id": str(line.variant_id) if line.variant_id else None,
            "unit_conversion_id": (
                str(line.unit_conversion_id) if line.unit_conversion_id else None
            ),
            "quantity": line.quantity,
            "location_id": str(line.location_id),
            "picks": [
                {"balance_id": str(pick.balance_id), "quantity": pick.quantity}
                for pick in _ordered_picks(line)
            ],
        }
        for line in lines
    ]


# History --------------------------------------------------------------------------------------


def snapshot(row, lines):
    """The header, lines and picks of a disposition, with reason and supplier names."""

    def text(value):
        return None if value is None else str(value)

    def pick_values(pick):
        return {
            "pick_number": pick.pick_number,
            "balance_id": str(pick.balance_id),
            "quantity": pick.quantity,
            "removed": pick.removed,
        }

    def line_values(line):
        return {
            "line_id": str(line.pk),
            "line_number": line.line_number,
            "item_id": str(line.item_id),
            "variant_id": text(line.variant_id),
            "unit_conversion_id": text(line.unit_conversion_id),
            "quantity": line.quantity,
            "base_quantity": line.base_quantity,
            "location_id": str(line.location_id),
            "physical_override": line.physical_override,
            "removed": line.removed,
            "picks": [pick_values(pick) for pick in _ordered_picks(line)],
        }

    return {
        "status": row.status,
        "revision": row.revision,
        "reason_id": str(row.reason_id),
        "reason_name": row.reason.name,
        "supplier_id": text(row.supplier_id),
        "supplier_name": row.supplier.name if row.supplier_id else None,
        "notes": row.notes,
        "posted_transaction_id": text(row.posted_transaction_id),
        "posted_at": instant(row.posted_at),
        "lines": [line_values(line) for line in lines],
    }


def _write_event(receipt, current, row, event_type, audit):
    """Append the disposition's event with its state after the change."""
    lines = _lines_of(row)
    previous = (
        InventoryDispositionEvent.objects.filter(disposition=row).order_by("-sequence").first()
    )
    values = snapshot(row, lines)
    InventoryDispositionEvent.objects.create(
        organization_id=row.organization_id,
        disposition=row,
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


def _plan(disposition_id, apply, audit, prior=None, body=None):
    return Plan(
        response_body={"disposition_id": disposition_id, **(body or {})},
        apply=apply,
        target_type="INVENTORY_DISPOSITION",
        target_id=disposition_id,
        prior_snapshot=None if prior is None else {"schema_version": 1, "values": prior},
        new_snapshot={"schema_version": 1, "values": audit},
    )


# Commands -------------------------------------------------------------------------------------


def create_disposition(*, header, lines=(), **context):
    """Create a draft disposition with its reason and any lines (MOV-3, MOV-11)."""
    org_id = context["organization_id"]
    disposition_id = new_id()

    def build(actor):
        cleaned = _lines(lines)
        _require_drafting(actor, Access(actor.user), cleaned, [])
        values = _header(org_id, header)
        _select(actor.user, org_id, cleaned)
        audit = {}

        def apply(receipt, current):
            row = InventoryDisposition.objects.create(
                id=disposition_id,
                organization_id=org_id,
                reason=values["reason"],
                supplier=values["supplier"],
                notes=values["notes"],
                created_by=current.user,
                created_at=receipt.recorded_at,
            )
            _write_lines(org_id, disposition_id, cleaned)
            _write_event(receipt, current, row, "CREATED", audit)

        return _plan(disposition_id, apply, audit)

    return _run(
        context,
        "INVENTORY_DISPOSITION_CREATE",
        {"header": header, "lines": lines},
        build,
    )


def update_disposition(*, disposition_id, revision, header, lines, **context):
    """Replace a draft's reason and all its lines; drafts only, at the current revision."""
    disposition_id = canonical_id(disposition_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        cleaned = _lines(lines)
        row, existing = _locked(org_id, disposition_id, expected)
        _require_drafting(actor, Access(actor.user), cleaned, existing)
        values = _header(org_id, header, row)
        _select(actor.user, org_id, cleaned)
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            _remove_lines(row)
            _write_lines(org_id, disposition_id, cleaned)
            row.reason = values["reason"]
            row.supplier = values["supplier"]
            row.notes = values["notes"]
            row.revision += 1
            row.save(update_fields=["reason", "supplier", "notes", "revision"])
            _write_event(receipt, current, row, "UPDATED", audit)

        return _plan(disposition_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_DISPOSITION_UPDATE",
        {
            "disposition_id": disposition_id,
            "revision": revision,
            "header": header,
            "lines": lines,
        },
        build,
    )


def discard_disposition(*, disposition_id, revision, **context):
    """Discard a draft: it is kept, never posts and holds nothing (LED-5)."""
    disposition_id = canonical_id(disposition_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, disposition_id, expected)
        _require_drafting(actor, Access(actor.user), [], existing)
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            row.status = "DISCARDED"
            row.revision += 1
            row.save(update_fields=["status", "revision"])
            _write_event(receipt, current, row, "DISCARDED", audit)

        return _plan(disposition_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_DISPOSITION_DISCARD",
        {"disposition_id": disposition_id, "revision": revision},
        build,
    )


def _ledger_reason(row):
    """The immutable ledger reason: reason name, with the supplier for a supplier return."""
    if row.reason.supplier_required:
        return f"{row.reason.name}: {row.supplier.name}"
    return row.reason.name


def post_disposition(*, disposition_id, revision, effective_at=None, **context):
    """Post a draft as one DISPOSITION transaction, revalidated now (MOV-11, LED-5).

    It may be backdated (``effective_at``, LCR-3); its own reason serves beyond the agency's
    window.
    """
    disposition_id = canonical_id(disposition_id)
    org_id = context["organization_id"]
    transaction_id = new_id()

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, disposition_id, expected)
        if not existing:
            raise CommandRefused("DISPOSITION_HAS_NO_LINES")
        _require_drafting(actor, Access(actor.user), [], existing)
        stored = _stored_lines(existing)
        _select(actor.user, org_id, stored)
        picks = [(line, pick) for line in existing for pick in _ordered_picks(line)]
        disposed = []
        post = ledger.prepare_posting(
            actor,
            org_id,
            transaction_id,
            transaction_type="DISPOSITION",
            lines=[
                {
                    "item_id": str(line.item_id),
                    "variant_id": str(line.variant_id) if line.variant_id else None,
                    "location_id": str(line.location_id),
                    "quantity": pick.quantity,
                    "lot": pick.balance.lot,
                    "expiry": pick.balance.expiry.isoformat() if pick.balance.expiry else None,
                }
                for line, pick in picks
            ],
            reason=_ledger_reason(row),
            hold_disposals=disposed,
            effective_at=effective_at,
        )
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            created = post(receipt, current)
            if not created:
                raise RuntimeError("disposition stock moved under the agency lock")
            for _line, pick in picks:
                pick.removed = pick.quantity
                pick.save(update_fields=["removed"])
            for line in existing:
                line.removed = line.base_quantity
                line.save(update_fields=["removed"])
            audit["holds_disposed"] = disposed
            row.status = "POSTED"
            row.posted_transaction = LedgerTransaction.objects.get(pk=transaction_id)
            row.posted_at = receipt.recorded_at
            row.revision += 1
            row.save(
                update_fields=[
                    "status",
                    "posted_transaction",
                    "posted_at",
                    "revision",
                ]
            )
            _write_event(receipt, current, row, "POSTED", audit)

        return _plan(disposition_id, apply, audit, prior, {"transaction_id": transaction_id})

    return _run(
        context,
        "INVENTORY_DISPOSITION_POST",
        {
            "disposition_id": disposition_id,
            "revision": revision,
            **backdating.effective_field(effective_at),
        },
        build,
    )


# Reading --------------------------------------------------------------------------------------


def visible_dispositions(user, status, *, limit=200, show_archived=True):
    """The dispositions a user may see in one status, newest first (IAZ-5)."""
    from cya.inventory import archive  # archive imports this module's neighbours

    access = Access(user)
    found = []
    rows = InventoryDisposition.objects.filter(organization_id=user.organization_id, status=status)
    rows = archive.hide(rows, user.organization_id, "DISPOSITION", show_archived=show_archived)
    rows = rows.order_by("-created_at", "-id")[:2000]
    for row in rows:
        locations = line_locations([row.pk])[str(row.pk)]
        if may_view(access, row.status, locations):
            found.append(row)
            if len(found) >= limit:
                break
    return found
