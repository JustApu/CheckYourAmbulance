"""The inventory ledger's posting engine (SPEC 10.7 LED-1 to LED-7, issue #584).

Every stock change is one posted transaction of one or more lines, written once and never edited
or deleted (LED-1). A line keeps the quantity, unit and conversion as entered and the quantity in
base units, its location and the other end of a transfer, lot and expiry, the transaction's type,
effective and recorded instants, actor and operation id (LED-2). Balances are derived from the
ledger for each stock group: item or variant, location, lot and expiry (LED-3, LOT-2).
``stock_balance`` holds the current balance of each group; the database moves it only when a line
is inserted and refuses any other change, or a negative result.

``post_transaction`` is the audited command later stock operations post through: receiving
(#587), withdrawals (#590), transfers (#591, #592), returns (#593), disposition (#594), counts
and corrections. It enforces what every posting shares:

- IAZ-1 permission at every affected location: manage stock to receive, enter opening balances
  or take a return and at both ends of a transfer (MOV-1, MOV-7, MOV-9, MOV-10), withdraw at the
  source (MOV-5), adjust and a reason to dispose of stock (MOV-11);
- the stock target (CAT-2): a variant when the item has variants, else the item; never a
  non-inventory item or an individually tracked asset, which is not a stock group (PROP-5); a
  withdrawal issues consumables only, because issuing returnable property is an assignment
  (PROP-5) and a consumable issued leaves the ledger's balances (LED-6, INVM-3); an assignment
  posts a returnable quantity out (PROPERTY_ASSIGN) and back (PROPERTY_RETURN) through
  ``prepare_posting`` with its ``property_assignment_id``, never through ``post_transaction``
  (#613);
- lot and expiry policies when stock enters (LOT-1): stock already held keeps its lot and expiry,
  so a policy changed later never strands it (issue #585);
- the usable-through date (LOT-3): expired stock is never withdrawn, and enters a location, by
  receipt, return, opening balance or transfer, only when that location is a quarantine
  location;
- balances never negative at any effective instant (LED-3, LCR-2): a posting larger than a
  group's balance is refused here, except a withdrawal effective now posted with
  ``floor_at_zero``, which removes only what each group holds (MOV-6: the withdrawal records the
  overdraw and opens its discrepancy, #590);
- the effective instant (LCR-3, #597): now, or earlier within the agency's backdating window with
  the posting's own permissions, or earlier still with *backdate beyond window* at every affected
  location and a reason (cya.inventory.backdating). The window, the reason and the override are
  judged once, against the posting's recorded instant, when it is applied;
- serialized postings (LED-4): every Inventory command holds the agency lock, and each posting
  revalidates permissions, catalog state and balances inside it; a replayed operation id returns
  the original result (REC-4).

``prepare_posting`` is the same validation and apply, for a command that posts a transaction as
part of its own work: receiving (#587) posts a receipt's RECEIPT transaction and marks the receipt
posted in one command. Only there may a known cost be posted without the poster's financial
manage: when finance entered it on the draft and no cost-affecting field changed since (MOV-1,
CST-3, issue #667, ``authored_costs``).

Locations: a posting names active locations; an in-transit location is managed by two-stage
transfers (#592) and is named only by their dispatch, receive and close commands, through
``transit``, never directly. Stock in a quarantine location (STO-3) is never
withdrawn. It leaves by disposition, or, when it is not expired, by a transfer made by a user
who also has adjust at the quarantine location (LOT-3, issue #585). Holds, which also keep stock
in quarantine, and recall arrive with #595.

Which stock is usable (LOT-4), and the stock view, are in cya.inventory.stock.
"""

import datetime
import hashlib
import unicodedata
from zoneinfo import ZoneInfo

from django.db.models import BooleanField, Case, Q, Value, When

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import backdating, catalog, costs, holds, units
from cya.inventory.access import current_entries, current_role_ids, location_path, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    LEDGER_DESTINATIONS,
    LEDGER_TRANSACTION_TYPES,
    MAX_LOT,
    PROPERTY_LEDGER_TYPES,
    CatalogItem,
    CatalogVariant,
    LedgerLine,
    LedgerTransaction,
    StockBalance,
    StorageLocation,
)

# PROP-5, CST-2 (#613): a returnable quantity posted out to its assignment, and back from it.
PROPERTY_TYPES = frozenset(PROPERTY_LEDGER_TYPES)
INTO = frozenset({"RECEIPT", "OPENING_BALANCE", "RETURN", "PROPERTY_RETURN"})
OUT_OF = frozenset({"WITHDRAWAL", "DISPOSITION", "PROPERTY_ASSIGN"})
# LOT-1: stock entering Inventory as new stock. A property return brings back stock the
# assignment took, with the lot and expiry it left with, as a transfer's incoming end does.
ENTERING = frozenset({"RECEIPT", "OPENING_BALANCE", "RETURN"})
PERMISSIONS = {
    "RECEIPT": "manage_stock",
    "OPENING_BALANCE": "manage_stock",
    "RETURN": "manage_stock",
    "WITHDRAWAL": "withdraw",
    "DISPOSITION": "adjust",
    "TRANSFER": "manage_stock",
    "TRANSIT_SHORTFALL": "manage_stock",
    # IAZ-2, PROP-5: property at the source location to assign, at the return location to return.
    "PROPERTY_ASSIGN": "property",
    "PROPERTY_RETURN": "property",
}
# MOV-8 (#592): the transaction types that may name a two-stage transfer's in-transit location.
TRANSIT_TYPES = frozenset({"TRANSFER", "TRANSIT_SHORTFALL"})
LINE_FIELDS = frozenset(
    {
        "item_id",
        "variant_id",
        "location_id",
        "destination_location_id",
        "quantity",
        "unit_conversion_id",
        "lot",
        "expiry",
        "unit_cost",
    }
)
# CST-1: a cost is entered on the lines of a receipt or opening balance.
COSTED = frozenset({"RECEIPT", "OPENING_BALANCE"})
MAX_LINES = 200
MAX_DESTINATION_TEXT = 200
MAX_REASON = 2000
CONTROL = "".join(chr(code) for code in (*range(0, 9), *range(11, 32), 127))


class PostingOverlay:
    """Read-only records that an outer command plans to write (issue #728).

    The ledger's ordinary readers fall back to the database for anything absent here, so an
    overlay can describe just the new or changed rows of one import while mixed existing
    references keep using their stored values.
    """

    def __init__(self):
        self.items = {}
        self.variants = {}
        self.variants_by_item = {}
        self.locations = {}
        self.units = {}

    def add_item(self, row):
        self.items[str(row.pk)] = row

    def add_variant(self, row):
        self.variants[str(row.pk)] = row
        self.variants_by_item.setdefault(str(row.item_id), set()).add(str(row.pk))

    def add_location(self, row):
        self.locations[str(row.pk)] = row

    def add_unit(self, row):
        self.units[str(row.pk)] = row

    def units_for(self, item_id, variant_id):
        return [
            row
            for row in self.units.values()
            if str(row.item_id) == item_id
            and (row.variant_id is None or str(row.variant_id) == variant_id)
        ]


# Values ---------------------------------------------------------------------------------------


def group_key(*, item_id, variant_id, location_id, lot, expiry):
    """The stock group's identity digest; the database computes the same value (migration 0014).

    The lot comes last, so no lot text can imitate another group's expiry.
    """
    parts = (
        str(item_id),
        str(variant_id) if variant_id else "",
        str(location_id),
        expiry.isoformat() if expiry else "",
        lot,
    )
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _id(value, reason):
    if value is None:
        return None
    try:
        return canonical_id(value)
    except (TypeError, ValueError):
        raise CommandRefused(reason) from None


def _text(value, *, limit, reason, multiline=False):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise CommandRefused(reason)
    value = unicodedata.normalize("NFC", value.replace("\r\n", "\n").strip())
    if any(char in CONTROL for char in value) or (not multiline and "\n" in value):
        raise CommandRefused(reason)
    return value


def _expiry(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            pass
    raise CommandRefused("INVALID_EXPIRY")


def _effective_at(value):
    if value is None:
        return None
    if not isinstance(value, datetime.datetime) or value.utcoffset() is None:
        raise CommandRefused("INVALID_EFFECTIVE_AT")
    return value


def _line(value, transaction_type):
    if not isinstance(value, dict) or set(value) - LINE_FIELDS:
        raise CommandRefused("INVALID_LINE")
    transfer = transaction_type == "TRANSFER"
    if transfer != (value.get("destination_location_id") is not None):
        raise CommandRefused("INVALID_LINE")
    item_id = _id(value.get("item_id"), "CATALOG_ITEM_NOT_FOUND")
    location_id = _id(value.get("location_id"), "LOCATION_NOT_FOUND")
    if item_id is None or location_id is None:
        raise CommandRefused("INVALID_LINE")
    destination_id = _id(value.get("destination_location_id"), "LOCATION_NOT_FOUND")
    cost = costs.parse_cost(value.get("unit_cost"))
    if cost is not None and transaction_type not in COSTED:
        raise CommandRefused("COST_NOT_ALLOWED")
    if transfer and destination_id == location_id:
        raise CommandRefused("TRANSFER_SAME_LOCATION")
    return {
        "item_id": item_id,
        "variant_id": _id(value.get("variant_id"), "CATALOG_VARIANT_NOT_FOUND"),
        "location_id": location_id,
        "destination_location_id": destination_id,
        "quantity": value.get("quantity"),
        "unit_conversion_id": _id(value.get("unit_conversion_id"), "UNIT_NOT_AVAILABLE"),
        "lot": _text(value.get("lot"), limit=MAX_LOT, reason="INVALID_LOT"),
        "expiry": _expiry(value.get("expiry")),
        "unit_cost": cost,
    }


def _request(transaction_type, lines, effective_at, destination, destination_text, reason):
    # A CORRECTION takes back named lines; only cya.inventory.corrections writes one (#596). A
    # COUNT_ADJUSTMENT names its count line; only cya.inventory.reconciliation writes one (#599).
    if transaction_type not in LEDGER_TRANSACTION_TYPES or transaction_type in (
        "CORRECTION",
        "COUNT_ADJUSTMENT",
    ):
        raise CommandRefused("INVALID_TRANSACTION_TYPE")
    if not isinstance(lines, list | tuple) or not 1 <= len(lines) <= MAX_LINES:
        raise CommandRefused("INVALID_LINES")
    cleaned = [_line(value, transaction_type) for value in lines]
    text = _text(destination_text, limit=MAX_DESTINATION_TEXT, reason="INVALID_DESTINATION_TEXT")
    if transaction_type == "WITHDRAWAL":
        if destination not in LEDGER_DESTINATIONS:
            raise CommandRefused("INVALID_DESTINATION")
        if destination == "OTHER" and not text:
            raise CommandRefused("DESTINATION_EXPLANATION_REQUIRED")
    elif destination is not None or text:
        raise CommandRefused("INVALID_DESTINATION")
    reason = _text(reason, limit=MAX_REASON, reason="INVALID_REASON", multiline=True)
    effective_at = _effective_at(effective_at)
    if transaction_type == "DISPOSITION" and not reason:
        # MOV-11: a disposal needs a reason; #594 adds its categories and supplier attribution.
        raise CommandRefused("DISPOSITION_REASON_REQUIRED")
    return cleaned, effective_at, text, reason


# Authorization --------------------------------------------------------------------------------


def _decide(actor, organization_id, permission, location_id):
    try:
        path = location_path(location_id, organization_id=organization_id)
    except ValueError:
        raise CommandRefused("LOCATION_NOT_FOUND") from None
    roles = current_role_ids(actor.user)
    entries = current_entries(organization_id=organization_id, role_ids=roles)
    return resolve_access(
        role_ids=roles, permission=permission, location_path=path, entries=entries
    ).allowed


def _quarantine_sources(organization_id, lines, transaction_type):
    """The quarantine locations a transfer takes stock out of (LOT-3).

    A location's kind is fixed when it is created, so this is read before the lock; the posting
    checks the kinds again under it.
    """
    if transaction_type != "TRANSFER":
        return frozenset()
    sources = {line["location_id"] for line in lines}
    return frozenset(
        str(pk)
        for pk in StorageLocation.objects.filter(
            organization_id=organization_id, pk__in=sources, kind="QUARANTINE"
        ).values_list("pk", flat=True)
    )


def _affected(lines, transit=None):
    """The user-authorized locations a posting affects (IAZ-1, IAZ-2).

    With ``transit`` (a two-stage transfer, MOV-8, #592), nobody holds permissions at the
    in-transit location, so it is left out. A dispatch is checked at the source only
    (``authority_id`` is None); a receipt or close is checked at the destination,
    ``transit["authority_id"]``.
    """
    locations = set()
    for line in lines:
        locations.add(line["location_id"])
        if line["destination_location_id"] is not None:
            locations.add(line["destination_location_id"])
    if transit is not None:
        locations.discard(transit["location_id"])
        if transit["authority_id"] is not None:
            locations.add(transit["authority_id"])
    return locations


def require_beyond_window(actor, organization_id, location_ids):
    """LCR-3, IAZ-2: *backdate beyond window* at every affected location."""
    for location_id in sorted(location_ids):
        if not _decide(actor, organization_id, "backdate_beyond_window", location_id):
            raise CommandDenied(actor)


def _require(
    actor,
    organization_id,
    transaction_type,
    lines,
    quarantined=(),
    authored=(),
    transit=None,
):
    """IAZ-1 and CST-3 permissions for a posting, at the locations ``_affected`` names.

    *Backdate beyond window* (LCR-3) is checked when the posting is applied, against its
    recorded instant (``require_beyond_window``).

    ``authored`` holds the indexes of a receipt's lines whose known cost a user with financial
    manage at the line's location entered or last changed, with no cost-affecting change since
    (MOV-1, issue #667); posting those costs is not changing them, so they need no financial
    manage from the poster. Every other known cost does.
    """
    locations = _affected(lines, transit)
    permission = PERMISSIONS[transaction_type]
    for location_id in sorted(locations):
        if not _decide(actor, organization_id, permission, location_id):
            raise CommandDenied(actor)
    # CST-3: entering a cost needs financial manage at the line's location; posting a receipt
    # cost finance authored does not (MOV-1, option B).
    for location_id in sorted(
        {
            line["location_id"]
            for index, line in enumerate(lines)
            if line["unit_cost"] is not None and index not in authored
        }
    ):
        if not _decide(actor, organization_id, "financial_manage", location_id):
            raise CommandDenied(actor)
    # LOT-3: stock leaves a quarantine location by transfer only for a user with adjust there.
    for location_id in sorted(quarantined):
        if not _decide(actor, organization_id, "adjust", location_id):
            raise CommandDenied(actor)


# Posting --------------------------------------------------------------------------------------


def _targets(org_id, lines, transaction_type, *, overlay=None):
    """Lock and check each line's item and variant (CAT-2, PROP-5, LED-6)."""
    item_ids = {str(line["item_id"]) for line in lines}
    items = {}
    if overlay is not None:
        items.update({pk: overlay.items[pk] for pk in item_ids if pk in overlay.items})
    missing = item_ids - set(items)
    if missing:
        items.update(
            {
                str(row.pk): row
                for row in CatalogItem.objects.select_for_update()
                .filter(organization_id=org_id, pk__in=missing)
                .order_by("pk")
            }
        )
    variant_ids = {str(line["variant_id"]) for line in lines if line["variant_id"]}
    variants = {}
    if overlay is not None:
        variants.update({pk: overlay.variants[pk] for pk in variant_ids if pk in overlay.variants})
    missing = variant_ids - set(variants)
    if missing:
        variants.update(
            {
                str(row.pk): row
                for row in CatalogVariant.objects.filter(organization_id=org_id, pk__in=missing)
            }
        )
    with_variants = {
        str(pk)
        for pk in CatalogVariant.objects.filter(
            organization_id=org_id, item_id__in=items
        ).values_list("item_id", flat=True)
    }
    if overlay is not None:
        with_variants.update(
            item_id for item_id, variant_ids in overlay.variants_by_item.items() if variant_ids
        )
    targets = []
    for line in lines:
        item = items.get(str(line["item_id"]))
        if item is None:
            raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
        variant = None
        if line["variant_id"] is not None:
            variant = variants.get(str(line["variant_id"]))
            if variant is None or str(variant.item_id) != str(item.pk):
                raise CommandRefused("CATALOG_VARIANT_NOT_FOUND")
        elif item.pk in with_variants:
            raise CommandRefused("VARIANT_REQUIRED")
        if item.kind != "INVENTORY":
            raise CommandRefused("ITEM_NOT_STOCKED")
        # PROP-5: only a returnable quantity is assigned through the ledger.
        if transaction_type in PROPERTY_TYPES and item.tracking_mode != "RETURNABLE":
            raise CommandRefused("ITEM_NOT_RETURNABLE")
        if item.tracking_mode == "INDIVIDUAL":
            raise CommandRefused("ITEM_IS_ASSET")
        if transaction_type == "WITHDRAWAL" and item.tracking_mode != "CONSUMABLE":
            raise CommandRefused("PROPERTY_ASSIGNMENT_REQUIRED")
        # CAT-1: an inactive item or variant is neither received nor issued, so no quantity of it
        # is assigned either; its stock can still be moved, counted or disposed of, and property
        # assigned before it was deactivated still comes back (PROP-4, PROP-6).
        if (
            transaction_type in ENTERING or transaction_type in ("WITHDRAWAL", "PROPERTY_ASSIGN")
        ) and not (item.active and (variant is None or variant.active)):
            raise CommandRefused("CATALOG_ITEM_INACTIVE")
        targets.append((item, variant))
    return targets


def _locations(
    org_id, lines, transaction_type, quarantined=frozenset(), transit=None, *, overlay=None
):
    ids = set()
    for line in lines:
        ids.add(str(line["location_id"]))
        if line["destination_location_id"] is not None:
            ids.add(str(line["destination_location_id"]))
    if transit is not None:
        # The transfer's destination is checked too: stock dispatched to it must be able to
        # arrive there (LOT-3), and it must still be active.
        ids.add(str(transit["destination_id"]))
    rows = {}
    if overlay is not None:
        rows.update({pk: overlay.locations[pk] for pk in ids if pk in overlay.locations})
    missing = ids - set(rows)
    if missing:
        rows.update(
            {
                str(row.pk): row
                for row in StorageLocation.objects.filter(organization_id=org_id, pk__in=missing)
            }
        )
    for location_id in ids:
        row = rows.get(location_id)
        if row is None:
            raise CommandRefused("LOCATION_NOT_FOUND")
        if row.state != "ACTIVE":
            raise CommandRefused("LOCATION_RETIRED")
        if row.kind == "IN_TRANSIT":
            # Only the named two-stage transfer's own in-transit location (MOV-8, LOT-4).
            if transit is None or location_id != transit["location_id"]:
                raise CommandRefused("LOCATION_NOT_POSTABLE")
        elif transit is not None and location_id == transit["location_id"]:
            raise ValueError("a transit location is an in-transit location")
    # STO-3, LOT-3: stock in quarantine is not usable, so it is never withdrawn. Receipts,
    # returns, opening balances, transfers in and disposals are allowed there, and a transfer out
    # of stock that is not expired (checked per line) by a user with adjust there.
    for line in lines:
        source = rows[line["location_id"]]
        if source.kind != "QUARANTINE":
            continue
        if transaction_type in ("WITHDRAWAL", "PROPERTY_ASSIGN"):
            raise CommandRefused("LOCATION_QUARANTINED")
        if transaction_type == "TRANSFER" and str(source.pk) not in quarantined:
            # The kind is fixed at creation; this only guards the permission check above.
            raise CommandRefused("LOCATION_QUARANTINED")
    return rows


def _check_policies(settings, line, transaction_type):
    """LOT-1: when stock enters, a value only where tracked, and a required value given.

    Only stock entering Inventory is checked. A line that withdraws, transfers or disposes of
    stock names a group already held, with the lot and expiry it was received with; a policy
    changed since never strands that stock (issue #585). A property return brings back stock an
    assignment took, with its lot and expiry (#613).
    """
    if transaction_type not in ENTERING:
        return
    for field, value in (("lot", line["lot"]), ("expiry", line["expiry"])):
        policy = settings[f"{field}_policy"]
        name = field.upper()
        if policy == "NOT_TRACKED" and value:
            raise CommandRefused(f"{name}_NOT_TRACKED")
        if policy == "REQUIRED" and not value:
            raise CommandRefused(f"{name}_REQUIRED")


def _expired(expiry, effective_at, zone):
    """LOT-3: usable through the expiration date, expired from the next day, agency time."""
    return expiry is not None and effective_at.astimezone(zone).date() > expiry


def _movements(
    lines, targets, rows, transaction_type, effective_at, zone, transit=None, *, overlay=None
):
    movements = []
    for line, (item, variant) in zip(lines, targets, strict=True):
        _check_policies(catalog.effective_settings(item, variant), line, transaction_type)
        entered = units.entered_quantity(
            item=item,
            variant=variant,
            quantity=line["quantity"],
            unit_conversion_id=line["unit_conversion_id"],
            overlay=overlay,
        )
        expired = _expired(line["expiry"], effective_at, zone)
        destination = line["destination_location_id"]
        # LOT-3: expired stock is never issued, and stock enters a location already expired only
        # when that location is a quarantine location.
        arrives = destination if transaction_type == "TRANSFER" else line["location_id"]
        if transit is not None and arrives == transit["location_id"]:
            # MOV-8: stock dispatched into transit is bound for the transfer's destination.
            arrives = transit["destination_id"]
        if expired and transaction_type in ("WITHDRAWAL", "PROPERTY_ASSIGN"):
            raise CommandRefused("STOCK_EXPIRED")
        # LOT-3: expired stock leaves a quarantine location only by disposition.
        if (
            expired
            and transaction_type == "TRANSFER"
            and rows[line["location_id"]].kind == "QUARANTINE"
        ):
            raise CommandRefused("STOCK_EXPIRED")
        if (
            expired
            and transaction_type in INTO | {"TRANSFER"}
            and rows[arrives].kind != "QUARANTINE"
        ):
            raise CommandRefused("STOCK_EXPIRED")
        base = entered["base_quantity"]
        ends = [(line["location_id"], base if transaction_type in INTO else -base, destination)]
        if transaction_type == "TRANSFER":
            ends.append((destination, base, line["location_id"]))
        for location_id, delta, counterpart in ends:
            movements.append(
                {
                    "item": item,
                    "variant": variant,
                    "location_id": location_id,
                    "counterpart_id": counterpart,
                    "lot": line["lot"],
                    "expiry": line["expiry"],
                    "delta": delta,
                    "entered": entered,
                    "unit_cost": line["unit_cost"],
                }
            )
    return movements


def _validate_posting(
    org_id,
    transaction_type,
    lines,
    effective_at,
    zone,
    *,
    quarantined=frozenset(),
    transit=None,
    overlay=None,
):
    """The shared read-only target, location, policy and quantity checks for a posting."""
    targets = _targets(org_id, lines, transaction_type, overlay=overlay)
    rows = _locations(org_id, lines, transaction_type, quarantined, transit, overlay=overlay)
    movements = _movements(
        lines, targets, rows, transaction_type, effective_at, zone, transit, overlay=overlay
    )
    keys = set()
    for movement in movements:
        key = group_key(
            item_id=movement["item"].pk,
            variant_id=movement["variant"].pk if movement["variant"] else None,
            location_id=movement["location_id"],
            lot=movement["lot"],
            expiry=movement["expiry"],
        )
        if key in keys:
            raise CommandRefused("DUPLICATE_STOCK_GROUP")
        keys.add(key)
    return targets, rows, movements


def validate_for_preview(org_id, transaction_type, lines, *, effective_at, zone, overlay):
    """Run the ordinary posting rules against planned records, without locks or writes.

    Import preview uses this for rows whose catalog, location or packaging-unit references may
    themselves be created by the same file. It deliberately stops before balances are created;
    the caller is responsible for the opening/receiving permission checks it already performs.
    """
    cleaned, _effective, _text, _why = _request(
        transaction_type,
        [{key: value for key, value in line.items() if key in LINE_FIELDS} for line in lines],
        None,
        None,
        "",
        "",
    )
    _validate_posting(
        org_id,
        transaction_type,
        cleaned,
        effective_at,
        zone,
        overlay=overlay,
    )


def _held_available(org_id, movements):
    """MOV-12, LED-4: a routine outgoing movement may take only unheld stock.

    ``_balances`` has already locked the groups, so this check sees the same hold state as the
    posting that would move them. Disposition is deliberately excluded: it needs adjust and may
    take held stock, and its command records the resulting hold events.
    """
    balances = [movement["balance"] for movement in movements if movement["delta"] < 0]
    if not balances:
        return
    held = holds.held_quantities(balances)
    for movement in movements:
        if movement["delta"] >= 0:
            continue
        balance = movement["balance"]
        available = max(0, balance.quantity - held.get(str(balance.pk), 0))
        if -movement["delta"] > available:
            raise CommandRefused("STOCK_HELD")


def _balances(org_id, movements, floor_at_zero=False):
    """Lock each named stock group in key order, creating a group that stock enters (LED-4).

    With ``floor_at_zero`` (a withdrawal effective now, MOV-6) a movement out of a group removes
    at most what the group holds: its delta is reduced and the reduction kept as its shortfall.
    """
    keys = {}
    for movement in movements:
        key = group_key(
            item_id=movement["item"].pk,
            variant_id=movement["variant"].pk if movement["variant"] else None,
            location_id=movement["location_id"],
            lot=movement["lot"],
            expiry=movement["expiry"],
        )
        if key in keys:
            raise CommandRefused("DUPLICATE_STOCK_GROUP")
        keys[key] = movement
        movement["key"] = key
    balances = {
        row.group_key: row
        for row in StockBalance.objects.select_for_update()
        .filter(organization_id=org_id, group_key__in=keys)
        .order_by("group_key")
    }
    for key in sorted(keys):
        movement = keys[key]
        if key not in balances:
            if movement["delta"] < 0:
                raise CommandRefused("INSUFFICIENT_STOCK")
            balances[key] = StockBalance.objects.create(
                organization_id=org_id,
                item=movement["item"],
                variant=movement["variant"],
                location_id=movement["location_id"],
                lot=movement["lot"],
                expiry=movement["expiry"],
                group_key=key,
            )
        movement["balance"] = balances[key]
        movement["shortfall"] = 0
        if floor_at_zero and balances[key].quantity + movement["delta"] < 0:
            movement["shortfall"] = -movement["delta"] - balances[key].quantity
            movement["delta"] = -balances[key].quantity
        if balances[key].quantity + movement["delta"] < 0:
            raise CommandRefused("INSUFFICIENT_STOCK")


def _never_negative(movement, effective_at, recorded_at, transaction_id):
    """LED-3, LCR-2: with a backdated line, no later instant of the group may go negative.

    The group's lines are walked in cost replay's order (``costs.REPLAY_ORDER``: effective
    instant, recorded instant, transaction, line), and the new line takes its place in that order
    by its own effective instant, recorded instant (its receipt's) and transaction id, compared by
    the database as it sorts. So the instants checked are the ones costs are replayed through,
    even when two transactions share a recorded instant or the clock has moved back.
    """
    earlier = (
        Q(effective_at__lt=effective_at)
        | Q(effective_at=effective_at, ledger_transaction__recorded_at__lt=recorded_at)
        | Q(
            effective_at=effective_at,
            ledger_transaction__recorded_at=recorded_at,
            ledger_transaction_id__lt=transaction_id,
        )
    )
    history = list(
        posted_lines()
        .filter(balance=movement["balance"])
        .annotate(
            earlier=Case(
                When(earlier, then=Value(True)), default=Value(False), output_field=BooleanField()
            )
        )
        .order_by(*costs.REPLAY_ORDER)
        .values_list("earlier", "base_quantity")
    )
    if not history or history[-1][0]:
        return
    running = 0
    added = False
    for before, quantity in history:
        if not added and not before:
            running += movement["delta"]
            added = True
            if running < 0:
                raise CommandRefused("INSUFFICIENT_STOCK")
        running += quantity
        if added and running < 0:
            raise CommandRefused("INSUFFICIENT_STOCK")


def prepare_posting(
    actor,
    org_id,
    transaction_id,
    *,
    transaction_type,
    lines,
    effective_at=None,
    destination=None,
    destination_text="",
    reason="",
    floor_at_zero=False,
    authored_costs=frozenset(),
    hold_disposals=None,
    transit=None,
    property_assignment_id=None,
    corrects_id=None,
):
    """Validate one posting and check its permissions for ``actor``; return its apply.

    The shared core of ``post_transaction``, for a command that posts a ledger transaction as
    part of its own work (receiving, #587): call this from the command's ``build`` and call the
    returned ``apply(receipt, current)`` from the command's own ``apply``, so the transaction is
    written in the same database transaction and attributed to that command's receipt (the
    command type must be one migration 0014's attribution rule, as extended, accepts). Raises
    CommandRefused or CommandDenied exactly as ``post_transaction`` does. ``apply`` revalidates
    the catalog, locations and balances under the locks (LED-4) and returns the ledger lines.

    ``floor_at_zero`` is for a withdrawal effective now (MOV-6, #590): each line is one confirmed
    stock group in base units, and a line larger than its group's balance by then removes only what
    the group holds instead of being refused. ``apply`` then returns ``(lines, removed)``:
    the ledger lines written, which leave out lines that removed nothing, and the quantity each
    requested line removed, in request order. When no line removes anything, no transaction is
    written and ``lines`` is empty.

    ``corrects_id`` is for a guided correction's replacement only (LCR-1, #596): the transaction
    it replaces, of the same type, posted by ``INVENTORY_CORRECT`` (cya.inventory.corrections).

    ``hold_disposals`` is an optional list; for a DISPOSITION the hold quantities consumed are
    appended to it for the caller's audit snapshot (MOV-12).

    ``authored_costs`` is for receiving only (MOV-1, CST-3, issue #667): the indexes of the
    receipt lines whose known cost was entered or last changed by a user with financial manage
    at the line's location and has not gone stale since, read by the posting command from the
    locked draft's lines. Those costs need no financial manage from the poster; every other
    known cost still does. ``post_transaction`` never passes it, and any other transaction type
    is refused.

    ``transit`` is for two-stage transfers only (MOV-8, #592): ``{"location_id": ...,
    "destination_id": ..., "authority_id": ...}``, the transfer's in-transit location, its
    destination, and where the permission is checked besides the lines' other locations (None
    for a dispatch, which is checked at the source only; the destination for a receipt or a
    close). Every line
    then moves stock into or out of that in-transit location: a TRANSFER from the source into it
    (the dispatch) or from it to the destination (a receipt), or a TRANSIT_SHORTFALL out of it
    (the close). An expired group may
    be dispatched only when the destination is a quarantine location (LOT-3). The caller locks
    the transfer and creates the location before ``apply`` runs. A leg may be backdated (LCR-3,
    #597): the window's override is checked where the leg is (``_affected``), and a receipt or
    close is never effective before the dispatch, because the in-transit group would be negative
    then (LCR-2); ``transfers`` refuses it first with its own reason.

    ``property_assignment_id`` is for the assignment commands only (PROP-5, CST-2, issue #613):
    a PROPERTY_ASSIGN or PROPERTY_RETURN posting names the assignment on every line, is
    effective now, and needs property at every line's location. The command writes the
    assignment row before the posting, and its response names the assignment and the
    transaction (the transaction's trigger checks both).
    """
    if (transaction_type == "TRANSIT_SHORTFALL") and transit is None:
        raise CommandRefused("INVALID_TRANSACTION_TYPE")
    if transit is not None:
        if transaction_type not in TRANSIT_TYPES or floor_at_zero or authored_costs:
            raise ValueError("only a two-stage transfer names an in-transit location")
        if set(transit) != {"location_id", "destination_id", "authority_id"}:
            raise ValueError("a transit names its location, destination and authority")
        authority = transit["authority_id"]
        transit = {
            "location_id": canonical_id(transit["location_id"]),
            "destination_id": canonical_id(transit["destination_id"]),
            "authority_id": None if authority is None else canonical_id(authority),
        }
    if floor_at_zero and (transaction_type != "WITHDRAWAL" or effective_at is not None):
        raise ValueError("only a withdrawal effective now floors at zero")
    if (transaction_type in PROPERTY_TYPES) != (property_assignment_id is not None):
        raise ValueError("a property posting names its assignment, and only it does")
    if property_assignment_id is not None and effective_at is not None:
        raise ValueError("a property posting is effective now")
    authored_costs = frozenset(authored_costs)
    if authored_costs and (
        transaction_type != "RECEIPT"
        or not all(type(index) is int and 0 <= index < len(lines) for index in authored_costs)
    ):
        raise ValueError("authored costs are a receipt's line indexes")
    cleaned, effective, text, why = _request(
        transaction_type, lines, effective_at, destination, destination_text, reason
    )
    if floor_at_zero and any(line["unit_conversion_id"] for line in cleaned):
        raise ValueError("a floored withdrawal posts base units")
    if transit is not None and any(
        transit["location_id"] not in (line["location_id"], line["destination_location_id"])
        for line in cleaned
    ):
        raise ValueError("every line of a two-stage transfer posting moves stock in transit")
    quarantined = _quarantine_sources(org_id, cleaned, transaction_type)
    # LCR-3 (#597): the window is judged once, at the posting's recorded instant, when it is
    # applied; a build-time clock reading can differ from it either way.
    decided = {"window_hours": 0, "beyond_window": False}
    _require(
        actor,
        org_id,
        transaction_type,
        cleaned,
        quarantined,
        authored_costs,
        transit,
    )

    def apply(receipt, current):
        recorded = receipt.recorded_at
        instant = effective or recorded
        if instant > recorded:
            raise CommandRefused("EFFECTIVE_AT_IN_FUTURE")
        # The revision in force at the recorded instant decides, not the newest one or the one in
        # force when the posting was built: a clock that went back can record this posting
        # before a revision that was already set, or under one that the build did not see.
        window = backdating.window_hours(org_id, recorded) if effective is not None else 0
        beyond_window = backdating.beyond(effective, recorded, window)
        decided["window_hours"] = window
        decided["beyond_window"] = beyond_window
        if beyond_window:
            if not why:
                raise CommandRefused("BACKDATING_REASON_REQUIRED")
            require_beyond_window(current, org_id, _affected(cleaned, transit))
        zone = ZoneInfo(current.user.organization.station_zone)
        requested = _validate_posting(
            org_id,
            transaction_type,
            cleaned,
            instant,
            zone,
            quarantined=quarantined,
            transit=transit,
        )[2]
        _balances(org_id, requested, floor_at_zero)
        if transaction_type in {"WITHDRAWAL", "TRANSFER"}:
            _held_available(org_id, requested)
        if instant < recorded:
            for movement in requested:
                _never_negative(movement, instant, recorded, transaction_id)
        # MOV-6: a floored movement that removes nothing writes no ledger line.
        movements = [movement for movement in requested if movement["delta"]]
        if floor_at_zero:
            removed = [-movement["delta"] for movement in requested]
            if not movements:
                return [], removed
        # LED-1: the lines first, then the transaction, which seals them and moves the
        # balances (migration 0014).
        created = LedgerLine.objects.bulk_create(
            LedgerLine(
                organization_id=org_id,
                ledger_transaction_id=transaction_id,
                line_number=number,
                balance=movement["balance"],
                item=movement["item"],
                variant=movement["variant"],
                location_id=movement["location_id"],
                counterpart_location_id=movement["counterpart_id"],
                lot=movement["lot"],
                expiry=movement["expiry"],
                base_quantity=movement["delta"],
                # A floored line (base units, MOV-6) records what it removed.
                quantity=-movement["delta"]
                if movement["shortfall"]
                else movement["entered"]["quantity"],
                unit=movement["entered"]["unit"],
                unit_conversion_id=movement["entered"]["unit_conversion_id"],
                base_per_unit=movement["entered"]["base_per_unit"],
                effective_at=instant,
                property_assignment_id=property_assignment_id,
            )
            for number, movement in enumerate(movements, start=1)
        )
        LedgerTransaction.objects.create(
            id=transaction_id,
            organization_id=org_id,
            transaction_type=transaction_type,
            effective_at=instant,
            recorded_at=recorded,
            command=receipt,
            actor_user=current.user,
            actor_roles_at_time=list(current.roles),
            actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
            destination=destination if transaction_type == "WITHDRAWAL" else None,
            destination_text=text,
            reason=why,
            line_count=len(movements),
            corrects_id=corrects_id,
        )
        # CST-2: the incoming lines' cost layers, once the transaction has sealed them.
        costs.record_layers(
            transaction_type,
            [
                (line, movement["unit_cost"])
                for line, movement in zip(created, movements, strict=True)
            ],
        )
        if transaction_type == "DISPOSITION":
            disposed = holds.consume_disposed(
                receipt,
                current,
                created,
                receipt.response_body.get("disposition_id") or transaction_id,
            )
            if hold_disposals is not None:
                hold_disposals.extend(disposed)
        if floor_at_zero:
            return created, removed
        return created

    # The window decision, for the caller's audit snapshot; apply sets it at the recorded instant.
    apply.backdating = decided
    return apply


def post_transaction(
    *,
    transaction_type,
    lines,
    effective_at=None,
    destination=None,
    destination_text="",
    reason="",
    **context,
):
    """Post one transaction of one or more lines; refused whole, with a reason, or applied whole.

    Each line names ``item_id``, an optional ``variant_id``, ``location_id``, a whole
    ``quantity`` in the base unit or an active packaging unit (``unit_conversion_id``), and
    ``lot`` and ``expiry`` as the item's policies allow, and on a receipt or opening balance an
    optional ``unit_cost`` per entered unit (CST-1; it needs financial manage, CST-3). A transfer line also names
    ``destination_location_id``. A withdrawal names a MOV-4 ``destination``; *OTHER* needs
    ``destination_text``. ``effective_at`` (aware) backdates the posting; beyond the agency's
    backdating window it needs *backdate beyond window* at every affected location and ``reason``
    (LCR-3, cya.inventory.backdating).
    """
    org_id = context["organization_id"]
    transaction_id = new_id()
    request = {
        "transaction_type": transaction_type,
        "lines": lines,
        "effective_at": effective_at.isoformat()
        if isinstance(effective_at, datetime.datetime)
        else effective_at,
        "destination": destination,
        "destination_text": destination_text,
        "reason": reason,
    }

    def build(actor):
        if transaction_type in PROPERTY_TYPES:
            # PROP-5: a returnable quantity moves only through its assignment's commands.
            raise CommandRefused("PROPERTY_ASSIGNMENT_REQUIRED")
        apply = prepare_posting(
            actor,
            org_id,
            transaction_id,
            transaction_type=transaction_type,
            lines=lines,
            effective_at=effective_at,
            destination=destination,
            destination_text=destination_text,
            reason=reason,
        )

        return Plan(
            response_body={"transaction_id": transaction_id},
            apply=apply,
            target_type="LEDGER_TRANSACTION",
            target_id=transaction_id,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "transaction_type": transaction_type,
                    "backdated": effective_at is not None,
                    "backdating": apply.backdating,
                },
            },
        )

    canonical_id(context["actor_id"])
    return run_command(
        organization_id=org_id,
        operation_id=context["operation_id"],
        command_type="LEDGER_POST",
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(org_id, context["actor_id"]),
        prepare=build,
    )


# Reading --------------------------------------------------------------------------------------


def posted_lines():
    """Ledger lines their transaction has sealed; a line without one was never posted."""
    return LedgerLine.objects.filter(ledger_transaction__recorded_at__isnull=False)


def has_posted_lines(*, item_id=None, variant_id=None):
    """Whether any posted ledger line names this item or variant (CAT-7, PROP-1)."""
    lines = posted_lines()
    if item_id is not None:
        lines = lines.filter(item_id=item_id)
    if variant_id is not None:
        lines = lines.filter(variant_id=variant_id)
    return lines.exists()


def balance_at(balance, instant):
    """A stock group's balance at an effective instant, from its ledger lines (LED-3)."""
    rows = posted_lines().filter(balance=balance, effective_at__lte=instant)
    return sum(rows.values_list("base_quantity", flat=True))
