"""Multi-item receiving (SPEC 10.8 MOV-1, 10.7 LED-5, CST-1 to CST-3, CAT-8; issue #587).

A receipt has a header (the source: a supplier or another source named in text; the receipt
type, one of the agency's own types (issue #668); the date on the document; an optional reference and notes; the receiver) and lines
(item or variant, unit, quantity, location, lot and expiry as LOT-1 requires, optional cost per
entered unit). It is **drafted**, then **posted** as one RECEIPT ledger transaction (MOV-1), or
discarded. Every change is an audited command with an operation id (AUD-1, REC-4).

**Drafts hold nothing (LED-5).** A draft changes no balance and reserves no stock; a discarded
draft is kept and never posts. Saving a draft validates what it can (the catalog, units, lot and
expiry policies, locations, the source and the receiver), and posting validates everything again
against the state at that moment.

**Permissions (IAZ-1, IAZ-2).**
- Drafting, editing and discarding need *manage stock* at every location the draft names, before
  and after the change; an empty draft needs it at one active location or more.
- Giving a line's cost at all (even its saved value), or removing a costed line, needs
  *financial manage* at that line's location (CST-3). A line that omits ``unit_cost`` keeps the cost of the draft line it names
  (``line_id``) when its item, variant, unit and location are unchanged. Changing those on a
  costed line, or removing a costed line, needs *financial manage* at the old location and the
  new one. So a user without financial rights can edit a costed draft but never change its costs.
- Posting needs *manage stock* at every line's location (MOV-1), and everything ledger posting
  enforces: active items, variants, units and locations, the lot and expiry policies and the
  usable-through date (LOT-1, LOT-3), and *financial manage* where a line carries a known cost,
  unless that cost is finance-authored (CST-3; owner decisions 2026-12-16, options A and B).
  A user without it is denied without any mention of costs.

**Cost authorship (MOV-1, CST-3, option B, issue #667).** Each line with a known cost records its
*cost author*: the user who gave the cost, who needs financial manage at the line's location to
give it. Giving the cost (``unit_cost`` present, even with the saved value; on the page, a
financial manager saving the cost field) is entering it, and makes it current. Any later change to
the line's quantity, lot or expiry, by anyone, financial managers included, and even back to the
old value, makes the cost *stale* until it is given again (a changed item, variant, unit or
location drops the cost). A known cost is *finance-authored* when it has an author and is not
stale; a user with manage stock but without financial manage may post a draft whose every known
cost is finance-authored. Posting it is not changing it. Lines saved before #667 have no author.
- Receivers never add suppliers: only catalog managers do (owner decision 2026-12-16; CAT-8).

**Receipt types (MOV-1, issue #668).** The type is one of the agency's receipt types
(cya.inventory.receipt_types). A new receipt, and a draft whose type changes, take an active type
only. A draft keeps a type deactivated after it was chosen: it may be saved with that type
unchanged and posted with it. An unknown id, or a type of another agency, is
``INVALID_RECEIPT_TYPE``; an inactive type is ``RECEIPT_TYPE_INACTIVE``.

**History.** Each command appends one ``inventory_receipt_event`` with the header and all lines
after the change, costs, cost authors and staleness included, so every accepted change is
recoverable from consecutive events. The command's audit snapshots carry the same header and
lines with each line's cost author but without costs, which are financial data (CST-3); the
audit's actor is the poster.

**Posting.** ``post_receipt`` writes exactly one RECEIPT ledger transaction, whose lines are the
receipt's lines in order, with one cost layer per line (CST-2), and marks the receipt posted, in
one database transaction and one command (cya.inventory.ledger.prepare_posting). The posting is
effective when it is posted, or earlier under the agency's backdating window (LCR-3, issue #597);
``received_on`` is the document's date and is informational only. A posted receipt never
changes; a correction is a linked ledger transaction (LCR-1, issue #596). Imports of receipts
are issue #605.

Commands hold the agency lock (the authorizer locks the agency) and check the receipt's
revision, so concurrent edits cannot both apply.
"""

import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from cya.accounts.fields import new_id
from cya.accounts.models import Organization, User
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import backdating, ledger, stock, units
from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    MAX_RECEIPT_NOTES,
    MAX_RECEIPT_REFERENCE,
    MAX_RECEIPT_SOURCE_TEXT,
    RECEIPT_SOURCE_TYPES,
    InventoryReceipt,
    InventoryReceiptEvent,
    InventoryReceiptLine,
    ReceiptType,
    StorageLocation,
    Supplier,
)

HEADER_FIELDS = frozenset(
    {
        "source_type",
        "supplier_id",
        "source_text",
        "receipt_type",
        "received_on",
        "reference",
        "notes",
        "receiver_id",
    }
)
LINE_FIELDS = (ledger.LINE_FIELDS - {"destination_location_id"}) | {"line_id"}
MAX_LINES = ledger.MAX_LINES


# Access ---------------------------------------------------------------------------------------


class Access:
    """One user's Inventory permissions by location (IAZ-1, IAZ-4), from live grants."""

    def __init__(self, user):
        rows = list(
            StorageLocation.objects.filter(organization_id=user.organization_id).values_list(
                "pk", "parent_id", "state"
            )
        )
        self.parents = {str(pk): (str(parent) if parent else None) for pk, parent, _ in rows}
        self.active = sorted(str(pk) for pk, _parent, state in rows if state == "ACTIVE")
        if user.active and user.organization.active:
            self.roles = current_role_ids(user)
            self.entries = current_entries(
                organization_id=user.organization_id, role_ids=self.roles
            )
        else:
            self.roles, self.entries = frozenset(), ()
        self.decisions = {}

    def _path(self, location_id):
        path, seen, current = [], set(), location_id
        while current is not None:
            if current in seen or current not in self.parents:
                raise ValueError("invalid location hierarchy")
            seen.add(current)
            path.append(current)
            current = self.parents[current]
        return (*path, None)

    def known(self, location_id):
        return str(location_id) in self.parents

    def may(self, permission, location_id):
        location_id = str(location_id)
        if location_id not in self.parents:
            return False
        key = (permission, location_id)
        if key not in self.decisions:
            self.decisions[key] = resolve_access(
                role_ids=self.roles,
                permission=permission,
                location_path=self._path(location_id),
                entries=self.entries,
            ).allowed
        return self.decisions[key]

    def anywhere(self, permission):
        """At one active location or more (a grant at the agency root covers them all)."""
        return any(self.may(permission, pk) for pk in self.active)


def may_draft(access, locations):
    """Drafting: manage stock at every named location; an empty draft, at an active one."""
    if not locations:
        return access.anywhere("manage_stock")
    return all(access.may("manage_stock", location_id) for location_id in locations)


def may_edit(access, status, locations):
    return status == "DRAFT" and may_draft(access, locations)


def may_view(access, status, locations):
    """A draft is seen by those who may edit it; a posted or discarded receipt by those who may
    view stock at one of its lines' locations (IAZ-1). Others find it absent (IAZ-5)."""
    if status == "DRAFT" or not locations:
        return may_draft(access, locations)
    return any(access.may("view_stock", location_id) for location_id in locations)


def line_locations(receipt_ids):
    """Each receipt's line locations: {receipt id: set of location ids}."""
    found = {str(receipt_id): set() for receipt_id in receipt_ids}
    for receipt_id, location_id in InventoryReceiptLine.objects.filter(
        receipt_id__in=list(found)
    ).values_list("receipt_id", "location_id"):
        found[str(receipt_id)].add(str(location_id))
    return found


# Values ---------------------------------------------------------------------------------------


def _plain(value):
    """A request value as JSON for the request digest."""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    if isinstance(value, datetime.date | Decimal):
        return str(value)
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return repr(type(value))


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CommandRefused("INVALID_REVISION")
    return value


def _date(value):
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.date.fromisoformat(value.strip())
        except ValueError:
            pass
    raise CommandRefused("INVALID_RECEIVED_ON")


def _optional_id(value, reason):
    if value is None or value == "":
        return None
    return ledger._id(value, reason)


def _header(values):
    """The header, checked for form (MOV-1); references are checked against the agency later."""
    if not isinstance(values, dict) or set(values) - HEADER_FIELDS:
        raise CommandRefused("INVALID_RECEIPT")
    source_type = values.get("source_type")
    if source_type not in RECEIPT_SOURCE_TYPES:
        raise CommandRefused("INVALID_SOURCE_TYPE")
    supplier_id = _optional_id(values.get("supplier_id"), "SUPPLIER_NOT_FOUND")
    source_text = ledger._text(
        values.get("source_text"), limit=MAX_RECEIPT_SOURCE_TEXT, reason="INVALID_SOURCE_TEXT"
    )
    if source_type == "SUPPLIER":
        if supplier_id is None:
            raise CommandRefused("SUPPLIER_REQUIRED")
        if source_text:
            raise CommandRefused("INVALID_SOURCE_TEXT")
    else:
        if supplier_id is not None:
            raise CommandRefused("SUPPLIER_NOT_ALLOWED")
        if not source_text:
            raise CommandRefused("SOURCE_TEXT_REQUIRED")
    receipt_type = values.get("receipt_type")
    if receipt_type is None:
        raise CommandRefused("INVALID_RECEIPT_TYPE")
    receipt_type = ledger._id(receipt_type, "INVALID_RECEIPT_TYPE")
    return {
        "source_type": source_type,
        "supplier_id": supplier_id,
        "source_text": source_text,
        "receipt_type": receipt_type,
        "received_on": _date(values.get("received_on")),
        "reference": ledger._text(
            values.get("reference"), limit=MAX_RECEIPT_REFERENCE, reason="INVALID_REFERENCE"
        ),
        "notes": ledger._text(
            values.get("notes"), limit=MAX_RECEIPT_NOTES, reason="INVALID_NOTES", multiline=True
        ),
        "receiver_id": _optional_id(values.get("receiver_id"), "RECEIVER_NOT_FOUND"),
    }


def _lines(values):
    """Each line checked for form, like a ledger line (LED-2); quantities are whole and positive."""
    if not isinstance(values, list | tuple) or len(values) > MAX_LINES:
        raise CommandRefused("INVALID_LINES")
    cleaned = []
    for value in values:
        if not isinstance(value, dict) or set(value) - LINE_FIELDS:
            raise CommandRefused("INVALID_LINE")
        line = ledger._line(
            {key: item for key, item in value.items() if key != "line_id"}, "RECEIPT"
        )
        quantity = line["quantity"]
        if (
            isinstance(quantity, bool)
            or not isinstance(quantity, int)
            or not 1 <= quantity <= units.MAX_ENTERED_QUANTITY
        ):
            raise CommandRefused("INVALID_QUANTITY")
        line["line_id"] = _optional_id(value.get("line_id"), "INVALID_LINE")
        line["cost_given"] = "unit_cost" in value
        cleaned.append(line)
    return cleaned


def _identity(line):
    if isinstance(line, InventoryReceiptLine):
        return (
            str(line.item_id),
            str(line.variant_id) if line.variant_id else None,
            str(line.unit_conversion_id) if line.unit_conversion_id else None,
            str(line.location_id),
        )
    return (line["item_id"], line["variant_id"], line["unit_conversion_id"], line["location_id"])


def _cost_affecting(line):
    """The fields whose change makes a finance-entered cost stale (MOV-1, issue #667)."""
    if isinstance(line, InventoryReceiptLine):
        return (*_identity(line), line.quantity, line.lot, line.expiry)
    return (*_identity(line), line["quantity"], line["lot"], line["expiry"])


def _resolve_costs(lines, existing, actor_id):
    """Each line's cost (CST-1) and its authorship, and the locations where a cost is entered or
    changed (CST-3).

    A line without ``unit_cost`` keeps the cost of the draft line it names when the goods and
    location are unchanged. Anything else that touches a cost needs financial manage:
    - giving ``unit_cost`` at all, even null or equal to the saved cost, at the line's location
      (so its outcome can never reveal a saved cost);
    - changing the item, variant, unit or location of a costed line, at its old location and
      its new one (its cost would otherwise be lost);
    - removing a costed line, at its location.
    A saved line keeps its cost once; a second line naming it starts with an unknown cost.

    Authorship (MOV-1, option B, issue #667). Giving a known cost (``unit_cost`` present, even
    equal to the saved one) is entering it: the actor, whom ``_require_drafting`` then requires
    to have financial manage there, becomes the cost author and the cost is current. A kept
    cost keeps its author, and becomes stale when its quantity, lot or expiry differs from the
    saved line's (a changed item, variant, unit or location drops the cost altogether), whoever
    makes the change; a stale cost stays stale, even when the values are later restored, until
    the cost is given again. An unknown cost has no author.
    """
    previous = {str(row.pk): row for row in existing}
    kept = set()
    changed = set()
    for line in lines:
        before = None
        if line["line_id"] is not None:
            row = previous.get(line["line_id"])
            if row is None:
                raise CommandRefused("INVALID_LINE")
            if line["line_id"] not in kept:
                kept.add(line["line_id"])
                if _identity(row) == _identity(line):
                    before = row
                elif row.unit_cost is not None:
                    changed.update({str(row.location_id), line["location_id"]})
        if line["cost_given"]:
            changed.add(line["location_id"])
            known = line["unit_cost"] is not None
            line["cost_author_id"] = actor_id if known else None
            line["cost_stale"] = False
        elif before is not None and before.unit_cost is not None:
            line["unit_cost"] = before.unit_cost
            line["cost_author_id"] = (
                str(before.cost_author_id) if before.cost_author_id is not None else None
            )
            line["cost_stale"] = before.cost_stale or _cost_affecting(before) != _cost_affecting(
                line
            )
        else:
            line["unit_cost"] = None
            line["cost_author_id"] = None
            line["cost_stale"] = False
    for row in existing:
        if row.unit_cost is not None and str(row.pk) not in kept:
            changed.add(str(row.location_id))
    return changed


def authored_costs(lines):
    """The indexes of the lines whose known cost a user without financial manage may post:
    entered or last changed by a user with financial manage at the line's location, and not
    stale since (MOV-1, CST-3, issue #667). Lines are a draft's saved lines, in order."""
    return frozenset(
        index
        for index, line in enumerate(lines)
        if line.unit_cost is not None and line.cost_author_id is not None and not line.cost_stale
    )


def _require_drafting(actor, access, lines, existing, cost_locations):
    """Manage stock at every location named before and after; financial manage for costs."""
    locations = {line["location_id"] for line in lines} | {str(row.location_id) for row in existing}
    for location_id in sorted(locations):
        if not access.known(location_id):
            raise CommandRefused("LOCATION_NOT_FOUND")
    if not may_draft(access, locations):
        raise CommandDenied(actor)
    for location_id in sorted(cost_locations):
        if not access.may("financial_manage", location_id):
            raise CommandDenied(actor)


def _check_supplier(org_id, supplier_id):
    if supplier_id is None:
        return
    row = Supplier.objects.filter(organization_id=org_id, pk=supplier_id).first()
    if row is None:
        raise CommandRefused("SUPPLIER_NOT_FOUND")
    if not row.active:
        raise CommandRefused("SUPPLIER_INACTIVE")


def _check_receipt_type(org_id, receipt_type_id, kept=None):
    """A type of this agency (MOV-1); active, unless it is the draft's own type ``kept``."""
    row = ReceiptType.objects.filter(organization_id=org_id, pk=receipt_type_id).first()
    if row is None:
        raise CommandRefused("INVALID_RECEIPT_TYPE")
    if not row.active and str(row.pk) != kept:
        raise CommandRefused("RECEIPT_TYPE_INACTIVE")


def _check_header(org_id, organization, header, receiver_id, kept_type=None):
    """References and dates against the agency: not after its today (TIME-5).

    ``kept_type`` is the draft's saved type, which it may keep after the type is deactivated.
    """
    if header["received_on"] > stock.agency_today(organization):
        raise CommandRefused("RECEIVED_ON_IN_FUTURE")
    _check_supplier(org_id, header["supplier_id"])
    _check_receipt_type(org_id, header["receipt_type"], kept_type)
    if not User.objects.filter(organization_id=org_id, pk=receiver_id, active=True).exists():
        raise CommandRefused("RECEIVER_NOT_FOUND")


def _validate_lines(org_id, lines, instant, zone):
    """Catalog, units, locations, lot and expiry policies as a receipt posted now would need."""
    if not lines:
        return
    targets = ledger._targets(org_id, lines, "RECEIPT")
    rows = ledger._locations(org_id, lines, "RECEIPT")
    keys = set()
    for movement in ledger._movements(lines, targets, rows, "RECEIPT", instant, zone):
        key = ledger.group_key(
            item_id=movement["item"].pk,
            variant_id=movement["variant"].pk if movement["variant"] else None,
            location_id=movement["location_id"],
            lot=movement["lot"],
            expiry=movement["expiry"],
        )
        if key in keys:
            raise CommandRefused("DUPLICATE_STOCK_GROUP")
        keys.add(key)


def _write_lines(org_id, receipt_id, lines):
    InventoryReceiptLine.objects.bulk_create(
        InventoryReceiptLine(
            organization_id=org_id,
            receipt_id=receipt_id,
            line_number=number,
            item_id=line["item_id"],
            variant_id=line["variant_id"],
            unit_conversion_id=line["unit_conversion_id"],
            quantity=line["quantity"],
            location_id=line["location_id"],
            lot=line["lot"],
            expiry=line["expiry"],
            unit_cost=line["unit_cost"],
            cost_author_id=line["cost_author_id"],
            cost_stale=line["cost_stale"],
        )
        for number, line in enumerate(lines, start=1)
    )


def _locked(org_id, receipt_id, expected):
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        InventoryReceipt.objects.select_for_update()
        .filter(organization_id=org_id, pk=receipt_id)
        .first()
    )
    if row is None:
        raise CommandRefused("RECEIPT_NOT_FOUND")
    if row.status != "DRAFT":
        raise CommandRefused("RECEIPT_NOT_DRAFT")
    if row.revision != expected:
        raise CommandRefused("STALE_REVISION")
    return row, list(row.lines.order_by("line_number"))


def _zone(actor):
    return ZoneInfo(actor.user.organization.station_zone)


def _run(context, command_type, request, build):
    canonical_id(context["actor_id"])
    return run_command(
        organization_id=context["organization_id"],
        operation_id=context["operation_id"],
        command_type=command_type,
        request_digest=digest(_plain(request)),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(context["organization_id"], context["actor_id"]),
        prepare=build,
    )


def instant(value):
    """A stored instant as the snapshot writes it: UTC with microseconds, or None."""
    if value is None:
        return None
    return value.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def snapshot(row, lines, *, costs):
    """The header and all lines of a receipt; with ``costs`` only for the event history (CST-3).

    The shape is fixed, and the database binds an event's snapshot to the live rows
    (``cya_inv_receipt_evt_bi``): thirteen header keys, and ``lines`` ordered by line number,
    each with twelve keys (ten without costs: no ``unit_cost`` and no ``cost_stale``).
    ``receipt_type`` is the type's id (issue #668; events written before it hold the old fixed
    value). ``cost_author`` is the user who entered or last changed the line's known cost and
    ``cost_stale`` whether a cost-affecting field changed since (issue #667; events written
    before it have neither). The audit snapshot names the cost author, as CST-3 requires, but no
    cost. Ids are strings, dates ISO dates, ``posted_at`` an UTC instant with microseconds, a
    cost its stored decimal as a string; absent values are null.
    """

    def text(value):
        return None if value is None else str(value)

    def line_values(line):
        values = {
            "line_id": str(line.pk),
            "line_number": line.line_number,
            "item_id": str(line.item_id),
            "variant_id": text(line.variant_id),
            "unit_conversion_id": text(line.unit_conversion_id),
            "quantity": line.quantity,
            "location_id": str(line.location_id),
            "lot": line.lot,
            "expiry": line.expiry.isoformat() if line.expiry else None,
            "cost_author": text(line.cost_author_id),
        }
        if costs:
            values["unit_cost"] = text(line.unit_cost)
            values["cost_stale"] = line.cost_stale
        return values

    return {
        "status": row.status,
        "revision": row.revision,
        "source_type": row.source_type,
        "supplier_id": text(row.supplier_id),
        "source_text": row.source_text,
        "receipt_type": str(row.receipt_type_id),
        "received_on": row.received_on.isoformat(),
        "reference": row.reference,
        "notes": row.notes,
        "receiver_id": str(row.receiver_id),
        "posted_transaction_id": text(row.posted_transaction_id),
        "posted_at": instant(row.posted_at),
        "lines": [line_values(line) for line in lines],
    }


def _write_event(receipt, current, row, event_type, audit):
    """Append the receipt's event with its state after the change, and fill the audit snapshot.

    ``audit`` is the plan's ``new_snapshot`` values, filled here because the receipt's state is
    known only once ``apply`` has written it; the audit row is appended after ``apply``.
    """
    lines = list(InventoryReceiptLine.objects.filter(receipt=row).order_by("line_number"))
    previous = InventoryReceiptEvent.objects.filter(receipt=row).order_by("-sequence").first()
    InventoryReceiptEvent.objects.create(
        organization_id=row.organization_id,
        receipt=row,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=snapshot(row, lines, costs=True),
        recorded_at=receipt.recorded_at,
    )
    audit.update(snapshot(row, lines, costs=False))


def _plan(receipt_id, apply, audit, prior=None, body=None):
    return Plan(
        response_body={"receipt_id": receipt_id, **(body or {})},
        apply=apply,
        target_type="INVENTORY_RECEIPT",
        target_id=receipt_id,
        prior_snapshot=(None if prior is None else {"schema_version": 1, "values": prior}),
        new_snapshot={"schema_version": 1, "values": audit},
    )


# Commands -------------------------------------------------------------------------------------


def create_receipt(*, header, lines=(), **context):
    """Create a draft receipt with its header and any lines; the receiver defaults to the actor."""
    org_id = context["organization_id"]
    receipt_id = new_id()

    def build(actor):
        values = _header(header)
        cleaned = _lines(lines)
        access = Access(actor.user)
        cost_locations = _resolve_costs(cleaned, [], str(actor.user.pk))
        _require_drafting(actor, access, cleaned, [], cost_locations)
        receiver_id = values["receiver_id"] or str(actor.user.pk)
        _check_header(org_id, actor.user.organization, values, receiver_id)

        audit = {}

        def apply(receipt, current):
            _validate_lines(org_id, cleaned, receipt.recorded_at, _zone(current))
            row = InventoryReceipt.objects.create(
                id=receipt_id,
                organization_id=org_id,
                source_type=values["source_type"],
                supplier_id=values["supplier_id"],
                source_text=values["source_text"],
                receipt_type_id=values["receipt_type"],
                received_on=values["received_on"],
                reference=values["reference"],
                notes=values["notes"],
                receiver_id=receiver_id,
                created_by=current.user,
                created_at=receipt.recorded_at,
            )
            _write_lines(org_id, receipt_id, cleaned)
            _write_event(receipt, current, row, "CREATED", audit)

        return _plan(receipt_id, apply, audit)

    return _run(context, "INVENTORY_RECEIPT_CREATE", {"header": header, "lines": lines}, build)


def update_receipt(*, receipt_id, revision, header, lines, **context):
    """Replace a draft's header and all its lines; drafts only, at the current revision."""
    receipt_id = canonical_id(receipt_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        values = _header(header)
        cleaned = _lines(lines)
        row, existing = _locked(org_id, receipt_id, expected)
        access = Access(actor.user)
        cost_locations = _resolve_costs(cleaned, existing, str(actor.user.pk))
        _require_drafting(actor, access, cleaned, existing, cost_locations)
        receiver_id = values["receiver_id"] or str(row.receiver_id)
        _check_header(
            org_id, actor.user.organization, values, receiver_id, str(row.receipt_type_id)
        )
        prior = snapshot(row, existing, costs=False)
        audit = {}

        def apply(receipt, current):
            _validate_lines(org_id, cleaned, receipt.recorded_at, _zone(current))
            InventoryReceiptLine.objects.filter(receipt=row).delete()
            _write_lines(org_id, receipt_id, cleaned)
            for field in ("source_type", "source_text", "received_on"):
                setattr(row, field, values[field])
            row.receipt_type_id = values["receipt_type"]
            row.supplier_id = values["supplier_id"]
            row.reference = values["reference"]
            row.notes = values["notes"]
            row.receiver_id = receiver_id
            row.revision += 1
            row.save(
                update_fields=[
                    "source_type",
                    "supplier",
                    "source_text",
                    "receipt_type",
                    "received_on",
                    "reference",
                    "notes",
                    "receiver",
                    "revision",
                ]
            )
            _write_event(receipt, current, row, "UPDATED", audit)

        return _plan(receipt_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_RECEIPT_UPDATE",
        {"receipt_id": receipt_id, "revision": revision, "header": header, "lines": lines},
        build,
    )


def discard_receipt(*, receipt_id, revision, **context):
    """Discard a draft: it is kept, never posts and holds nothing (LED-5)."""
    receipt_id = canonical_id(receipt_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, receipt_id, expected)
        _require_drafting(actor, Access(actor.user), [], existing, set())
        prior = snapshot(row, existing, costs=False)
        audit = {}

        def apply(receipt, current):
            row.status = "DISCARDED"
            row.revision += 1
            row.save(update_fields=["status", "revision"])
            _write_event(receipt, current, row, "DISCARDED", audit)

        return _plan(receipt_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_RECEIPT_DISCARD",
        {"receipt_id": receipt_id, "revision": revision},
        build,
    )


def post_receipt(*, receipt_id, revision, effective_at=None, reason="", **context):
    """Post a draft as one RECEIPT ledger transaction, revalidated now (MOV-1, LED-5).

    The transaction's lines are the receipt's lines in order, each with its cost layer (CST-2);
    it is effective now, or at ``effective_at`` under the agency's backdating window, with
    ``reason`` beyond it (LCR-3, cya.inventory.backdating). The receipt is marked posted in the
    same database transaction; ``received_on`` stays the document's own date.
    """
    receipt_id = canonical_id(receipt_id)
    org_id = context["organization_id"]
    transaction_id = new_id()

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, receipt_id, expected)
        if not existing:
            raise CommandRefused("RECEIPT_HAS_NO_LINES")
        # MOV-1: manage stock at every line's location; the ledger checks it again, with
        # financial manage wherever a line carries a cost that finance did not author or that
        # went stale since (CST-3, option B, issue #667). A refusal is the same denial either
        # way, so it reveals nothing about costs.
        _require_drafting(actor, Access(actor.user), [], existing, set())
        _check_supplier(org_id, row.supplier_id)
        post = ledger.prepare_posting(
            actor,
            org_id,
            transaction_id,
            transaction_type="RECEIPT",
            lines=[
                {
                    "item_id": str(line.item_id),
                    "variant_id": str(line.variant_id) if line.variant_id else None,
                    "location_id": str(line.location_id),
                    "quantity": line.quantity,
                    "unit_conversion_id": (
                        str(line.unit_conversion_id) if line.unit_conversion_id else None
                    ),
                    "lot": line.lot,
                    "expiry": line.expiry,
                    "unit_cost": line.unit_cost,
                }
                for line in existing
            ],
            authored_costs=authored_costs(existing),
            effective_at=effective_at,
            reason=reason,
        )
        prior = snapshot(row, existing, costs=False)
        audit = {}

        def apply(receipt, current):
            post(receipt, current)
            row.status = "POSTED"
            row.posted_transaction_id = transaction_id
            row.posted_at = receipt.recorded_at
            row.revision += 1
            row.save(update_fields=["status", "posted_transaction", "posted_at", "revision"])
            _write_event(receipt, current, row, "POSTED", audit)

        return _plan(receipt_id, apply, audit, prior, {"transaction_id": transaction_id})

    return _run(
        context,
        "INVENTORY_RECEIPT_POST",
        {
            "receipt_id": receipt_id,
            "revision": revision,
            **backdating.request_fields(effective_at, reason),
        },
        build,
    )


# Reading --------------------------------------------------------------------------------------

LIST_SCAN = 2000


def visible_receipts(user, status, *, limit=200, show_archived=True):
    """Receipts of one status that ``user`` may see, newest first (IAZ-5).

    Returns (receipts, more). Only the newest LIST_SCAN receipts of the status are considered.
    """
    from cya.inventory import archive  # archive imports this module's neighbours

    access = Access(user)
    rows = InventoryReceipt.objects.filter(
        organization_id=user.organization_id, status=status
    ).select_related("supplier", "receiver", "receipt_type")
    rows = archive.hide(rows, user.organization_id, "RECEIPT", show_archived=show_archived)
    rows = list(rows.order_by("-created_at", "-id")[:LIST_SCAN])
    locations = line_locations([row.pk for row in rows])
    shown = [row for row in rows if may_view(access, row.status, locations[str(row.pk)])]
    return shown[:limit], len(shown) > limit or len(rows) == LIST_SCAN
