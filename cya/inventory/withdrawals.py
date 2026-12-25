"""Withdrawals and destinations (SPEC 10.8 MOV-2 to MOV-6, 10.7 LED-4, LED-5; issue #590).

A withdrawal names a **destination** (MOV-4): an ambulance, training, a station, an event, a
donation, one of the agency's own destinations, or *other* with an explanation. An ambulance is
chosen from the agency's vehicles only when the agency also has vehicle checks; otherwise it is
named in text. Its **lines** each name the item or variant taken, the source location, the
quantity actually taken (in the base unit or an active packaging unit) and the stock groups the
user confirmed (MOV-2). It is **drafted**, then **posted** as one WITHDRAWAL ledger transaction,
or discarded (MOV-3). Every change is an audited command with an operation id (AUD-1, REC-4).

**Drafts hold nothing (LED-5).** A draft changes no balance and reserves no stock. Saving a draft
checks each line's confirmed groups against current stock (``allocation.validate``): only usable
groups of the line's item or variant at its location (LOT-4), each no larger than its balance.
Confirmed groups may total less than the quantity taken only when no other usable stock is left
there, and a line may confirm none only when there is none (``SELECTION_SHORT``,
``SELECTION_REQUIRED``). Posting validates everything again.

**Permissions (IAZ-1, IAZ-5).** Drafting, editing, discarding and posting need *withdraw* at every
line's location, before and after the change (MOV-5), and *view stock* there to see its groups;
an empty draft needs withdraw at one active location or more. Others find a draft absent; a
posted or discarded withdrawal is seen with view stock at one of its lines' locations.

**Posting and overdraw (MOV-6, LED-4).** A withdrawal posted effective now gives up, from each
confirmed group, its confirmed quantity, or what it holds by then if that is less: its balance
floors at zero (``ledger.prepare_posting(floor_at_zero=True)``). A withdrawal backdated under the
agency's window (``effective_at``, LCR-3; issue #597) never floors: every line must be fully
picked, and each group must have held its pick at the effective instant and at every later one,
or the withdrawal is refused (``INSUFFICIENT_STOCK``, LCR-2) and stays a draft. A group that is
expired at the effective instant (on the agency's date then), or quarantined or in transit now,
is refused, not floored: no override issues expired stock. Each line records what was removed
and what was overdrawn, the quantity taken less what was removed (only a withdrawal effective now
can overdraw); for an overdrawn line an OVERDRAW discrepancy is opened in the same command for
that quantity (DSC-1), naming the posted transaction. When no line removes anything (the record
says there is none) the withdrawal still posts, with no ledger transaction, and its discrepancies
name no transaction; the line links its discrepancy either way, and the history records both.

**INVM-4.** A withdrawal to an ambulance resolves no problem and satisfies no check: nothing here
writes vehicle-check records, and it reads them only to name the vehicle and to check a link.

**Problem links (INT-3, INT-4; issue #610).** While the agency has both modules, a withdrawal may
be created linked to a problem (deficiency) whose inspection item is mapped to catalog items
(``item_catalog_map.current_mappings``). It then goes to that problem's vehicle as an ambulance.
The link is set only on create and kept by every later change; the database repeats both rules
(migration 0042). Posting is the ordinary posting: it never reads or writes the problem, its
obligations or its checks.

**Custom destinations** are inventory settings (IAZ-2): a user with *inventory settings* at the
agency root adds, renames, reorders, activates and deactivates them. They are never deleted. A
draft that names a destination later deactivated keeps it and may be posted unchanged; a new
choice offers active destinations only.
"""

import unicodedata
from zoneinfo import ZoneInfo

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import (
    allocation,
    backdating,
    discrepancies,
    holds,
    item_catalog_map,
    ledger,
    stock,
    units,
)
from cya.inventory.models import (
    LEDGER_DESTINATIONS,
    MAX_DESTINATION_NAME,
    MAX_WITHDRAWAL_DESTINATION_TEXT,
    MAX_WITHDRAWAL_NOTES,
    InventoryDestination,
    InventoryDestinationEvent,
    InventoryWithdrawal,
    InventoryWithdrawalEvent,
    InventoryWithdrawalLine,
    InventoryWithdrawalPick,
    LedgerTransaction,
    StockBalance,
)
from cya.inventory.receiving import Access, _plain, _revision, _run, instant
from cya.routing.modules import BOTH, VEHICLE_CHECKS, agency_modules, has_module
from cya.shell import navigation
from cya.vehicle_checks.facade import problem_contexts, vehicle_contexts, vehicle_labels

HEADER_FIELDS = frozenset(
    {"destination", "custom_destination_id", "vehicle_id", "destination_text", "notes"}
)
LINE_FIELDS = frozenset(
    {"item_id", "variant_id", "unit_conversion_id", "quantity", "location_id", "picks"}
)
MAX_LINES = 50
MAX_SORT_ORDER = 9999


# Access ---------------------------------------------------------------------------------------


def may_draft(access, locations):
    """Withdraw (and view stock, to see the groups) at every named location; an empty draft,
    withdraw at one active location (MOV-5, IAZ-1)."""
    if not locations:
        return access.anywhere("withdraw")
    return all(
        access.may("withdraw", location_id) and access.may("view_stock", location_id)
        for location_id in locations
    )


def may_view(access, status, locations):
    """A draft is seen by those who may edit it; a posted or discarded withdrawal by those who may
    view stock at one of its lines' locations (IAZ-1). Others find it absent (IAZ-5)."""
    if status == "DRAFT" or not locations:
        return may_draft(access, locations)
    return any(access.may("view_stock", location_id) for location_id in locations)


def line_locations(withdrawal_ids):
    """Each withdrawal's line locations: {withdrawal id: set of location ids}."""
    found = {str(withdrawal_id): set() for withdrawal_id in withdrawal_ids}
    for withdrawal_id, location_id in InventoryWithdrawalLine.objects.filter(
        withdrawal_id__in=list(found)
    ).values_list("withdrawal_id", "location_id"):
        found[str(withdrawal_id)].add(str(location_id))
    return found


def vehicles_offered(organization_id):
    """Whether an ambulance is chosen from the agency's vehicles (MOV-4): only with vehicle
    checks."""
    return VEHICLE_CHECKS in agency_modules(organization_id)


def links_offered(organization_id):
    """Whether a withdrawal may be linked to a problem, and a link is shown (INT-1, TEN-7): only
    while the agency has both modules."""
    return has_module(agency_modules(organization_id), BOTH)


def may_view_problems(user):
    """Whether the user may open a problem's page: the rule the page itself applies
    (``cya.inspections.views._authorized`` with the Problems section), a built-in role in that
    section. Fails closed: an unknown role lookup gives no roles."""
    return bool(navigation.section_by_key("deficiencies").roles & navigation.roles_for(user))


def linkable_deficiency(organization_id, deficiency_id, user=None):
    """The agency's problem that a withdrawal may be linked to, or None (INT-2, INT-3).

    It must be a problem about an inspection item that has a current mapping to consumable
    stock (``item_catalog_map.restocking_mappings``), whatever its status, and, when ``user`` is given, one that user may view. None says nothing about why:
    another agency's problem, an unknown id, an unmapped item and a problem the user may not
    view look the same.
    """
    if user is not None and not may_view_problems(user):
        return None
    try:
        deficiency_id = canonical_id(deficiency_id)
    except (TypeError, ValueError):
        return None
    found = problem_contexts(organization_id, [deficiency_id]).get(str(deficiency_id))
    if found is None or found.item_id is None:
        return None
    if not item_catalog_map.restocking_mappings(organization_id, found.item_id):
        return None
    return found


# Values ---------------------------------------------------------------------------------------


def _optional_id(value, reason):
    if value is None or value == "":
        return None
    return ledger._id(value, reason)


def _header(values):
    """The header, checked for form (MOV-4); references are checked against the agency later."""
    if not isinstance(values, dict) or set(values) - HEADER_FIELDS:
        raise CommandRefused("INVALID_WITHDRAWAL")
    destination = values.get("destination")
    if destination not in LEDGER_DESTINATIONS:
        raise CommandRefused("INVALID_DESTINATION")
    custom = _optional_id(values.get("custom_destination_id"), "DESTINATION_NOT_FOUND")
    vehicle = _optional_id(values.get("vehicle_id"), "VEHICLE_NOT_FOUND")
    text = ledger._text(
        values.get("destination_text"),
        limit=MAX_WITHDRAWAL_DESTINATION_TEXT,
        reason="INVALID_DESTINATION_TEXT",
    )
    if (custom is not None) != (destination == "CUSTOM"):
        raise CommandRefused("DESTINATION_REQUIRED" if custom is None else "INVALID_DESTINATION")
    if vehicle is not None and destination != "AMBULANCE":
        raise CommandRefused("INVALID_DESTINATION")
    if destination == "OTHER" and not text:
        raise CommandRefused("DESTINATION_EXPLANATION_REQUIRED")
    if text and destination not in ("AMBULANCE", "OTHER"):
        raise CommandRefused("INVALID_DESTINATION_TEXT")
    return {
        "destination": destination,
        "custom_destination_id": custom,
        "vehicle_id": vehicle,
        "destination_text": text,
        "notes": ledger._text(
            values.get("notes"),
            limit=MAX_WITHDRAWAL_NOTES,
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
    """Withdraw and view stock at every location named before and after (MOV-5)."""
    locations = {line["location_id"] for line in lines} | {str(row.location_id) for row in existing}
    for location_id in sorted(locations):
        if not access.known(location_id):
            raise CommandRefused("LOCATION_NOT_FOUND")
    if not may_draft(access, locations):
        raise CommandDenied(actor)


def _check_link(user, org_id, values, deficiency_id):
    """A link named on create (INT-3): both modules, a linkable problem, and its vehicle as the
    ambulance. LINK_NOT_OFFERED with one module; DEFICIENCY_NOT_FOUND for anything else, without
    saying which."""
    if not links_offered(org_id):
        raise CommandRefused("LINK_NOT_OFFERED")
    found = linkable_deficiency(org_id, deficiency_id, user=user)
    if (
        found is None
        or values["destination"] != "AMBULANCE"
        or values["vehicle_id"] != str(found.vehicle_id)
    ):
        raise CommandRefused("DEFICIENCY_NOT_FOUND")
    return str(found.pk)


def _keep_link(row, values):
    """A linked draft keeps its problem's vehicle: its destination is not changed (INT-3)."""
    if row.deficiency_id is None:
        return
    if values["destination"] != "AMBULANCE" or values["vehicle_id"] != str(row.vehicle_id):
        raise CommandRefused("LINKED_DESTINATION_FIXED")


def _check_header(org_id, values, current=None):
    """The destination's references against the agency (MOV-4). A draft keeps the custom
    destination or vehicle it already names even when it has since been deactivated."""
    destination = values["destination"]
    if destination == "CUSTOM":
        row = InventoryDestination.objects.filter(
            organization_id=org_id, pk=values["custom_destination_id"]
        ).first()
        if row is None:
            raise CommandRefused("DESTINATION_NOT_FOUND")
        kept = current is not None and str(current.custom_destination_id) == str(row.pk)
        if not row.active and not kept:
            raise CommandRefused("DESTINATION_INACTIVE")
    if destination == "AMBULANCE":
        if (
            current is not None
            and current.deficiency_id is not None
            and values["vehicle_id"] == str(current.vehicle_id)
            and not values["destination_text"]
        ):
            # A linked draft keeps its problem's vehicle even when the agency has since lost
            # vehicle checks: its link and destination are fixed (INT-3), and its lines stay
            # editable in Inventory (issue #610 review).
            return
        if vehicles_offered(org_id):
            if values["vehicle_id"] is None or values["destination_text"]:
                raise CommandRefused("VEHICLE_REQUIRED")
            row = vehicle_contexts(org_id, [values["vehicle_id"]]).get(values["vehicle_id"])
            if row is None:
                raise CommandRefused("VEHICLE_NOT_FOUND")
            kept = current is not None and str(current.vehicle_id) == str(row.pk)
            if not row.active and not kept:
                raise CommandRefused("VEHICLE_INACTIVE")
        else:
            if values["vehicle_id"] is not None:
                raise CommandRefused("VEHICLE_NOT_OFFERED")
            if not values["destination_text"]:
                raise CommandRefused("AMBULANCE_NAME_REQUIRED")


def _base_quantity(org_id, line):
    """The line's quantity in base units, for its consumable target (CAT-2, LED-2)."""
    ((item, variant),) = ledger._targets(
        org_id,
        [
            {
                "item_id": line["item_id"],
                "variant_id": line["variant_id"],
                "location_id": line["location_id"],
            }
        ],
        "WITHDRAWAL",
    )
    entered = units.entered_quantity(
        item=item,
        variant=variant,
        quantity=line["quantity"],
        unit_conversion_id=line["unit_conversion_id"],
    )
    return entered["base_quantity"]


def _suggestion(user, line, quantity, as_of=None):
    return allocation.suggest(
        user,
        operation="WITHDRAWAL",
        item_id=line["item_id"],
        variant_id=line["variant_id"],
        location_id=line["location_id"],
        quantity=quantity,
        effective_at=as_of,
    )


def _select(user, org_id, lines, as_of=None):
    """Each line's base quantity and confirmed groups, checked against current stock (MOV-2).

    Expiry is judged at ``as_of`` when the draft is chosen for an earlier posting (LCR-3)."""
    groups = set()
    for line in lines:
        base = _base_quantity(org_id, line)
        line["base_quantity"] = base
        if not line["picks"]:
            if _suggestion(user, line, base, as_of).lines:
                raise CommandRefused("SELECTION_REQUIRED")
            line["physical_override"] = False
            continue
        selection = allocation.validate(
            user,
            operation="WITHDRAWAL",
            item_id=line["item_id"],
            variant_id=line["variant_id"],
            location_id=line["location_id"],
            quantity=base,
            picks=line["picks"],
            effective_at=as_of,
        )
        if (
            selection.shortfall
            and _suggestion(user, line, base, as_of).shortfall < selection.shortfall
        ):
            raise CommandRefused("SELECTION_SHORT")
        for pick in line["picks"]:
            if pick["balance_id"] in groups:
                raise CommandRefused("DUPLICATE_STOCK_GROUP")
            groups.add(pick["balance_id"])
        line["physical_override"] = selection.physical_override


def _write_lines(org_id, withdrawal_id, lines):
    for number, line in enumerate(lines, start=1):
        row = InventoryWithdrawalLine.objects.create(
            organization_id=org_id,
            withdrawal_id=withdrawal_id,
            line_number=number,
            item_id=line["item_id"],
            variant_id=line["variant_id"],
            unit_conversion_id=line["unit_conversion_id"],
            quantity=line["quantity"],
            base_quantity=line["base_quantity"],
            location_id=line["location_id"],
            physical_override=line["physical_override"],
        )
        InventoryWithdrawalPick.objects.bulk_create(
            InventoryWithdrawalPick(
                organization_id=org_id,
                line=row,
                pick_number=index,
                balance_id=pick["balance_id"],
                quantity=pick["quantity"],
            )
            for index, pick in enumerate(line["picks"], start=1)
        )


def _remove_lines(row):
    InventoryWithdrawalPick.objects.filter(line__withdrawal=row).delete()
    InventoryWithdrawalLine.objects.filter(withdrawal=row).delete()


def _locked(org_id, withdrawal_id, expected):
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        InventoryWithdrawal.objects.select_for_update()
        .filter(organization_id=org_id, pk=withdrawal_id)
        .first()
    )
    if row is None:
        raise CommandRefused("WITHDRAWAL_NOT_FOUND")
    if row.status != "DRAFT":
        raise CommandRefused("WITHDRAWAL_NOT_DRAFT")
    if row.revision != expected:
        raise CommandRefused("STALE_REVISION")
    return row, _lines_of(row)


def _lines_of(row):
    return list(
        InventoryWithdrawalLine.objects.filter(withdrawal=row)
        .select_related("item", "variant", "location")
        .prefetch_related("picks__balance__location")
        .order_by("line_number")
    )


def _ordered_picks(line):
    return sorted(line.picks.all(), key=lambda pick: pick.pick_number)


# History --------------------------------------------------------------------------------------


def snapshot(row, lines):
    """The header, lines and picks of a withdrawal.

    The shape is fixed, and the database binds an event's snapshot to the live rows
    (``cya_inv_withdrawal_evt_bi``): eleven header keys (``deficiency_id`` since issue #610),
    ``lines`` ordered by line number with thirteen keys each, and each line's ``picks`` ordered by pick number with four keys. Ids are
    strings, ``posted_at`` an UTC instant with microseconds; absent values are null.
    """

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
            "overdrawn": line.overdrawn,
            "overdraw_discrepancy_id": text(line.overdraw_discrepancy_id),
            "picks": [pick_values(pick) for pick in _ordered_picks(line)],
        }

    return {
        "status": row.status,
        "revision": row.revision,
        "destination": row.destination,
        "custom_destination_id": text(row.custom_destination_id),
        "vehicle_id": text(row.vehicle_id),
        "destination_text": row.destination_text,
        "notes": row.notes,
        "posted_transaction_id": text(row.posted_transaction_id),
        "posted_at": instant(row.posted_at),
        "deficiency_id": text(row.deficiency_id),
        "lines": [line_values(line) for line in lines],
    }


def _write_event(receipt, current, row, event_type, audit):
    """Append the withdrawal's event with its state after the change; fill the audit snapshot."""
    lines = _lines_of(row)
    previous = InventoryWithdrawalEvent.objects.filter(withdrawal=row).order_by("-sequence").first()
    values = snapshot(row, lines)
    InventoryWithdrawalEvent.objects.create(
        organization_id=row.organization_id,
        withdrawal=row,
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


def _plan(withdrawal_id, apply, audit, prior=None, body=None):
    return Plan(
        response_body={"withdrawal_id": withdrawal_id, **(body or {})},
        apply=apply,
        target_type="INVENTORY_WITHDRAWAL",
        target_id=withdrawal_id,
        prior_snapshot=(None if prior is None else {"schema_version": 1, "values": prior}),
        new_snapshot={"schema_version": 1, "values": audit},
    )


# Commands -------------------------------------------------------------------------------------


def create_withdrawal(*, header, lines=(), deficiency_id=None, as_of=None, **context):
    """Create a draft withdrawal with its destination and any lines (MOV-3, MOV-4).

    ``deficiency_id`` links it to a problem (INT-3): only on create, only while the agency has
    both modules (LINK_NOT_OFFERED otherwise), and only to a problem about a mapped inspection
    item whose vehicle is the ambulance named (DEFICIENCY_NOT_FOUND otherwise).

    ``as_of`` chooses and checks the groups as they were at an earlier instant, for a posting to
    be backdated there (LCR-3); the posting decides its own instant.
    """
    org_id = context["organization_id"]
    withdrawal_id = new_id()
    request = {"header": header, "lines": lines}
    if deficiency_id is not None:
        request["deficiency_id"] = deficiency_id
    request.update(backdating.as_of_field(as_of))

    def build(actor):
        values = _header(header)
        cleaned = _lines(lines)
        _require_drafting(actor, Access(actor.user), cleaned, [])
        # The link first: with one module it is refused as not offered, whatever the header.
        linked = (
            None
            if deficiency_id is None
            else _check_link(actor.user, org_id, values, deficiency_id)
        )
        _check_header(org_id, values)
        _select(actor.user, org_id, cleaned, backdating.as_of_instant(as_of))
        audit = {}

        def apply(receipt, current):
            row = InventoryWithdrawal.objects.create(
                id=withdrawal_id,
                organization_id=org_id,
                created_by=current.user,
                created_at=receipt.recorded_at,
                deficiency_id=linked,
                **values,
            )
            _write_lines(org_id, withdrawal_id, cleaned)
            _write_event(receipt, current, row, "CREATED", audit)

        return _plan(withdrawal_id, apply, audit)

    return _run(context, "INVENTORY_WITHDRAWAL_CREATE", request, build)


def update_withdrawal(*, withdrawal_id, revision, header, lines, as_of=None, **context):
    """Replace a draft's destination and all its lines; drafts only, at the current revision.

    A problem link is kept as it is: the header cannot name one (INVALID_WITHDRAWAL), and a
    linked draft keeps its problem's vehicle (LINKED_DESTINATION_FIXED)."""
    withdrawal_id = canonical_id(withdrawal_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        values = _header(header)
        cleaned = _lines(lines)
        row, existing = _locked(org_id, withdrawal_id, expected)
        _require_drafting(actor, Access(actor.user), cleaned, existing)
        # A linked draft's destination is fixed (INT-3); that is checked first, so a module
        # change cannot turn the answer into one about the destination's references.
        _keep_link(row, values)
        _check_header(org_id, values, row)
        _select(actor.user, org_id, cleaned, backdating.as_of_instant(as_of))
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            _remove_lines(row)
            _write_lines(org_id, withdrawal_id, cleaned)
            for field, value in values.items():
                setattr(row, field, value)
            row.revision += 1
            row.save(update_fields=[*values, "revision"])
            _write_event(receipt, current, row, "UPDATED", audit)

        return _plan(withdrawal_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_WITHDRAWAL_UPDATE",
        {
            "withdrawal_id": withdrawal_id,
            "revision": revision,
            "header": header,
            "lines": lines,
            **backdating.as_of_field(as_of),
        },
        build,
    )


def discard_withdrawal(*, withdrawal_id, revision, **context):
    """Discard a draft: it is kept, never posts and holds nothing (LED-5)."""
    withdrawal_id = canonical_id(withdrawal_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, withdrawal_id, expected)
        _require_drafting(actor, Access(actor.user), [], existing)
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            row.status = "DISCARDED"
            row.revision += 1
            row.save(update_fields=["status", "revision"])
            _write_event(receipt, current, row, "DISCARDED", audit)

        return _plan(withdrawal_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_WITHDRAWAL_DISCARD",
        {"withdrawal_id": withdrawal_id, "revision": revision},
        build,
    )


def _ledger_text(row):
    """What the ledger transaction records of the destination (MOV-4)."""
    if row.destination == "CUSTOM":
        return row.custom_destination.name
    if row.vehicle_id is not None:
        label = vehicle_labels(row.organization_id, [row.vehicle_id]).get(str(row.vehicle_id), "")
        return label[:MAX_WITHDRAWAL_DESTINATION_TEXT]
    return row.destination_text


def post_withdrawal(*, withdrawal_id, revision, effective_at=None, reason="", **context):
    """Post a draft, revalidated now, as one WITHDRAWAL transaction; open overdraws (MOV-6).

    A backdated withdrawal (``effective_at``, with ``reason`` beyond the agency's window, LCR-3)
    does not floor at zero: it is refused (``INSUFFICIENT_STOCK``) when any line would take more
    than its groups held at that instant or later, and so never opens an overdraw.
    """
    withdrawal_id = canonical_id(withdrawal_id)
    org_id = context["organization_id"]
    transaction_id = new_id()

    def build(actor):
        expected = _revision(revision)
        row, existing = _locked(org_id, withdrawal_id, expected)
        if not existing:
            raise CommandRefused("WITHDRAWAL_HAS_NO_LINES")
        _require_drafting(actor, Access(actor.user), [], existing)
        instant = backdating.ledger_effective_at(effective_at)
        for line in existing:
            # A line that confirmed no group is posted only while there is still none (MOV-2),
            # judged at the effective instant (LCR-3).
            values = {
                "item_id": str(line.item_id),
                "variant_id": str(line.variant_id) if line.variant_id else None,
                "location_id": str(line.location_id),
            }
            if (
                not _ordered_picks(line)
                and _suggestion(actor.user, values, line.base_quantity, instant).lines
            ):
                raise CommandRefused("SELECTION_REQUIRED")
        # LED-6, STO-3: every line's target and source location are checked as a withdrawal
        # posting checks them, also for a line that will remove nothing and so never reaches the
        # ledger: a retired, in-transit or quarantined source refuses the posting.
        checked = [
            {
                "item_id": str(line.item_id),
                "variant_id": str(line.variant_id) if line.variant_id else None,
                "location_id": str(line.location_id),
                "destination_location_id": None,
            }
            for line in existing
        ]
        ledger._targets(org_id, checked, "WITHDRAWAL")
        ledger._locations(org_id, checked, "WITHDRAWAL")
        picks = [(line, pick) for line in existing for pick in _ordered_picks(line)]
        # LOT-4, MOV-6: a group that is no longer usable is refused, not floored; there is no
        # override that issues expired stock. The ledger checks expiry and quarantine again.
        # Expiry is judged on the agency's date at the effective instant (LCR-3): a backdated
        # withdrawal may take a group expired now that was usable then. Holds and the location's
        # kind are as they are now.
        today = stock.agency_today(actor.user.organization, instant)
        held = holds.held_quantities([pick.balance for _line, pick in picks])
        for _line, pick in picks:
            held_quantity = held.get(str(pick.balance.pk), 0)
            reasons = stock.unusable_reasons(
                expiry=pick.balance.expiry,
                location_kind=pick.balance.location.kind,
                today=today,
                held=held_quantity > 0,
            )
            if stock.HELD in reasons and held_quantity <= 0:
                raise CommandRefused("STOCK_HELD")
            if any(reason != stock.HELD for reason in reasons):
                raise CommandRefused(allocation._reason_refusal(reasons))
            # Only a held group caps the pick at its unheld part; an unheld pick may still exceed
            # the group and floor at zero with an overdraw (AC-47(3)).
            if held_quantity > 0 and pick.quantity > max(0, pick.balance.quantity - held_quantity):
                raise CommandRefused("STOCK_HELD")
        # Under the agency lock no other posting moves these groups, so whether anything will be
        # removed is known now, and the command's response names a transaction only when one is
        # written (MOV-6).
        held = dict(
            StockBalance.objects.select_for_update()
            .filter(organization_id=org_id, pk__in=[pick.balance_id for _line, pick in picks])
            .values_list("pk", "quantity")
        )
        removes = any(min(pick.quantity, held.get(pick.balance_id, 0)) > 0 for _line, pick in picks)
        backdated = effective_at is not None
        if backdated:
            # LCR-2: nothing floors in the past; a line not fully picked would be an overdraw.
            if any(
                sum(pick.quantity for pick in _ordered_picks(line)) != line.base_quantity
                for line in existing
            ):
                raise CommandRefused("INSUFFICIENT_STOCK")
            removes = True
        post = None
        if removes:
            post = ledger.prepare_posting(
                actor,
                org_id,
                transaction_id,
                transaction_type="WITHDRAWAL",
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
                destination=row.destination,
                destination_text=_ledger_text(row),
                floor_at_zero=not backdated,
                effective_at=effective_at,
                reason=reason,
            )
        prior = snapshot(row, existing)
        audit = {}

        def apply(receipt, current):
            transaction = None
            removed = [0] * len(picks)
            if post is not None:
                if backdated:
                    # No floor in the past: every pick is removed in full or the post refuses.
                    created = post(receipt, current)
                    removed = [pick.quantity for _line, pick in picks]
                else:
                    created, removed = post(receipt, current)
                if not created:
                    raise RuntimeError("withdrawal stock moved under the agency lock")
                transaction = LedgerTransaction.objects.get(pk=transaction_id)
            for (_line, pick), quantity in zip(picks, removed, strict=True):
                pick.removed = quantity
                pick.save(update_fields=["removed"])
            for line in existing:
                line.removed = sum(pick.removed for pick in _ordered_picks(line))
                line.overdrawn = line.base_quantity - line.removed
                if line.overdrawn:
                    reference = (
                        f"withdrawal {row.pk} line {line.line_number}: {line.overdrawn} taken "
                        "beyond the recorded balance"
                    )
                    line.overdraw_discrepancy = discrepancies.open_discrepancy(
                        receipt,
                        current,
                        kind="OVERDRAW",
                        location=line.location,
                        summary=f"Overdraw on {reference}"[: discrepancies.MAX_SUMMARY],
                        item=line.item,
                        variant=line.variant,
                        quantity=line.overdrawn,
                        source_transaction=transaction,
                    )
                line.save(update_fields=["removed", "overdrawn", "overdraw_discrepancy"])
            row.status = "POSTED"
            row.posted_transaction = transaction
            row.posted_at = receipt.recorded_at
            row.revision += 1
            row.save(update_fields=["status", "posted_transaction", "posted_at", "revision"])
            _write_event(receipt, current, row, "POSTED", audit)

        return _plan(
            withdrawal_id,
            apply,
            audit,
            prior,
            {"transaction_id": transaction_id if removes else None},
        )

    return _run(
        context,
        "INVENTORY_WITHDRAWAL_POST",
        {
            "withdrawal_id": withdrawal_id,
            "revision": revision,
            **backdating.request_fields(effective_at, reason),
        },
        build,
    )


# Custom destinations --------------------------------------------------------------------------


def _name(value):
    name = ledger._text(value, limit=MAX_DESTINATION_NAME, reason="INVALID_DESTINATION_NAME")
    if not name:
        raise CommandRefused("INVALID_DESTINATION_NAME")
    return name, unicodedata.normalize("NFKC", name).casefold()[:MAX_DESTINATION_NAME]


def _sort_order(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_SORT_ORDER:
        raise CommandRefused("INVALID_SORT_ORDER")
    return value


def _require_settings(actor):
    if not discrepancies.allowed_at_root(actor.user, "inventory_settings"):
        raise CommandDenied(actor)


def _destination_values(row):
    return {
        "name": row.name,
        "active": row.active,
        "sort_order": row.sort_order,
        "revision": row.revision,
    }


def _write_destination_event(receipt, current, row, event_type, audit):
    previous = (
        InventoryDestinationEvent.objects.filter(destination=row).order_by("-sequence").first()
    )
    values = _destination_values(row)
    InventoryDestinationEvent.objects.create(
        organization_id=row.organization_id,
        destination=row,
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


def _destination_plan(destination_id, apply, audit, prior=None):
    return Plan(
        response_body={"destination_id": destination_id},
        apply=apply,
        target_type="INVENTORY_DESTINATION",
        target_id=destination_id,
        prior_snapshot=(None if prior is None else {"schema_version": 1, "values": prior}),
        new_snapshot={"schema_version": 1, "values": audit},
    )


def _name_taken(org_id, key, except_id=None):
    rows = InventoryDestination.objects.filter(organization_id=org_id, name_key=key)
    if except_id is not None:
        rows = rows.exclude(pk=except_id)
    return rows.exists()


def create_destination(*, name, sort_order=0, **context):
    """Add an active custom destination (MOV-4); inventory settings at the agency root."""
    org_id = context["organization_id"]
    destination_id = new_id()

    def build(actor):
        _require_settings(actor)
        value, key = _name(name)
        order = _sort_order(sort_order)
        if _name_taken(org_id, key):
            raise CommandRefused("DESTINATION_NAME_TAKEN")
        audit = {}

        def apply(receipt, current):
            row = InventoryDestination.objects.create(
                id=destination_id,
                organization_id=org_id,
                name=value,
                name_key=key,
                sort_order=order,
            )
            _write_destination_event(receipt, current, row, "CREATED", audit)

        return _destination_plan(destination_id, apply, audit)

    return _run(
        context,
        "INVENTORY_DESTINATION_CREATE",
        {"name": name, "sort_order": sort_order},
        build,
    )


def update_destination(*, destination_id, revision, name, active, sort_order, **context):
    """Rename, reorder, activate or deactivate a custom destination; never delete it."""
    destination_id = canonical_id(destination_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_settings(actor)
        expected = _revision(revision)
        value, key = _name(name)
        order = _sort_order(sort_order)
        if not isinstance(active, bool):
            raise CommandRefused("INVALID_ACTIVE")
        row = (
            InventoryDestination.objects.select_for_update()
            .filter(organization_id=org_id, pk=destination_id)
            .first()
        )
        if row is None:
            raise CommandRefused("DESTINATION_NOT_FOUND")
        if row.revision != expected:
            raise CommandRefused("STALE_REVISION")
        if _name_taken(org_id, key, except_id=row.pk):
            raise CommandRefused("DESTINATION_NAME_TAKEN")
        prior = _destination_values(row)
        audit = {}

        def apply(receipt, current):
            row.name, row.name_key = value, key
            row.active = active
            row.sort_order = order
            row.revision += 1
            row.save(update_fields=["name", "name_key", "active", "sort_order", "revision"])
            _write_destination_event(receipt, current, row, "UPDATED", audit)

        return _destination_plan(destination_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_DESTINATION_UPDATE",
        {
            "destination_id": destination_id,
            "revision": revision,
            "name": name,
            "active": active,
            "sort_order": sort_order,
        },
        build,
    )


# Reading --------------------------------------------------------------------------------------

LIST_SCAN = 2000


def destinations(organization_id, *, active_only=False):
    rows = InventoryDestination.objects.filter(organization_id=organization_id)
    if active_only:
        rows = rows.filter(active=True)
    return list(rows.order_by("sort_order", "name_key", "id"))


def visible_withdrawals(user, status, *, limit=200, show_archived=True):
    """Withdrawals of one status that ``user`` may see, newest first (IAZ-5).

    Returns (withdrawals, more). Only the newest LIST_SCAN withdrawals of the status are
    considered.
    """
    from cya.inventory import archive  # archive imports this module's neighbours

    access = Access(user)
    rows = InventoryWithdrawal.objects.filter(
        organization_id=user.organization_id, status=status
    ).select_related("custom_destination")
    rows = archive.hide(rows, user.organization_id, "WITHDRAWAL", show_archived=show_archived)
    rows = list(rows.order_by("-created_at", "-id")[:LIST_SCAN])
    locations = line_locations([row.pk for row in rows])
    shown = [row for row in rows if may_view(access, row.status, locations[str(row.pk)])]
    return shown[:limit], len(shown) > limit or len(rows) == LIST_SCAN


def zone(user):
    return ZoneInfo(user.organization.station_zone)


__all__ = [
    "Access",
    "create_destination",
    "create_withdrawal",
    "destinations",
    "discard_withdrawal",
    "linkable_deficiency",
    "may_view_problems",
    "links_offered",
    "may_draft",
    "may_view",
    "post_withdrawal",
    "snapshot",
    "update_destination",
    "update_withdrawal",
    "vehicles_offered",
    "visible_withdrawals",
    "_plain",
]
