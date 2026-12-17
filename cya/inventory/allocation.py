"""Stock selection and allocation (SPEC 10.8 MOV-2, issue #588).

Selection is a read-only suggestion, never a reservation (LED-5). Given an exact item or variant,
a location and a base-unit quantity, ``suggest`` returns the FEFO/FIFO split across stock groups.
The user confirms those groups or chooses others to match what was physically taken. ``validate``
checks that physical choice against current stock and returns the same ledger-line-shaped values.
``choices`` lists every group the operation may physically take, for a picker.
The calling command (#590 withdrawal, #591 transfer, #594 disposition) stores the choice on its own
draft/document and posts it through ``ledger.prepare_posting``; the posted ledger lines and that
command's audit snapshot are the durable record. This module writes nothing.

Ordering is first expiring first, then first received first (MOV-2). Dated stock comes before
stock with unknown expiry, which is never classified as expiring (AC-48); unknown-expiry groups
are ordered FIFO among themselves. Ties use ledger order and then the balance id, so the result
is deterministic. ``costs.held`` supplies the oldest remaining stock's receipt order and keeps
that order through transfers; unrecorded stock falls back to its first positive ledger line.

Routine suggestions contain usable stock only (LOT-4): expired, held, quarantined and in-transit
groups are omitted. Physical validation is stricter than a suggestion only where the operation
allows it. A withdrawal never accepts unusable stock. A transfer may take expired stock only into
quarantine, and may leave quarantine only with non-expired, non-held stock plus adjust there
(LOT-3). Disposition accepts usable and non-transit unusable stock with adjust (MOV-11). The
ledger rechecks all of this when the caller posts.

Permission is derived from the operation (``withdraw``, ``manage_stock`` or ``adjust``), never
taken from request input. Both reads also require ``view_stock`` at the source because they return
balance ids, quantities, lots and expiries (IAZ-1, IAZ-5). Every query is scoped to the user's
agency; an inaccessible location is not found, and a visible location without the operation
permission is denied. There is no table, migration, command, audit target or route here.
"""

import datetime
from dataclasses import dataclass

from cya.authorization.backend import canonical_id
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused
from cya.inventory import costs, ledger, stock
from cya.inventory.access import effective_access
from cya.inventory.models import (
    MAX_BASE_QUANTITY,
    CatalogItem,
    CatalogVariant,
    CostLayer,
    LedgerLine,
    StockBalance,
    StorageLocation,
)
from cya.inventory.units import MAX_ENTERED_QUANTITY

OPERATION_PERMISSIONS = {
    "WITHDRAWAL": "withdraw",
    "TRANSFER": "manage_stock",
    # MOV-8 (#592): a two-stage transfer's dispatch needs rights at the source only.
    "TRANSFER_DISPATCH": "manage_stock",
    "DISPOSITION": "adjust",
    # Assigning a returnable quantity (PROP-5, #613): property at the source location. The
    # assign command reads the suggestion itself, under its lock, and shows no stock group, so
    # it needs no view stock there.
    "PROPERTY_ASSIGN": "property",
}
TRANSFER_OPERATIONS = frozenset({"TRANSFER", "TRANSFER_DISPATCH"})
MAX_CANDIDATES = 2000
MAX_QUANTITY = MAX_ENTERED_QUANTITY * MAX_BASE_QUANTITY
_MIN_INSTANT = datetime.datetime.min.replace(tzinfo=datetime.UTC)
_MAX_DATE = datetime.date.max


@dataclass(frozen=True)
class Allocation:
    """One selected stock group's base-unit quantity (MOV-2, LED-2)."""

    balance_id: str
    item_id: str
    variant_id: str | None
    location_id: str
    lot: str
    expiry: datetime.date | None
    quantity: int
    unusable_reasons: tuple[str, ...]

    def __post_init__(self):
        object.__setattr__(self, "unusable_reasons", tuple(self.unusable_reasons))

    def as_ledger_line(self):
        """The common ``prepare_posting`` fields; callers add their own fields."""
        return {
            "item_id": self.item_id,
            "variant_id": self.variant_id,
            "location_id": self.location_id,
            "quantity": self.quantity,
            "lot": self.lot,
            "expiry": self.expiry.isoformat() if self.expiry else None,
        }


@dataclass(frozen=True)
class Selection:
    """The groups chosen for a requested quantity, and any unmet remainder."""

    requested: int
    lines: tuple[Allocation, ...]
    shortfall: int
    physical_override: bool

    def __post_init__(self):
        object.__setattr__(self, "lines", tuple(self.lines))

    @property
    def complete(self):
        return self.shortfall == 0

    def pairs(self):
        """The picked (balance id, quantity) pairs as an unordered set."""
        return frozenset((line.balance_id, line.quantity) for line in self.lines)


class _Context:
    __slots__ = (
        "user",
        "operation",
        "permission",
        "item",
        "variant",
        "source",
        "destination",
        "quantity",
        "today",
    )

    def __init__(self, **values):
        for name in self.__slots__:
            setattr(self, name, values[name])


# Values ---------------------------------------------------------------------------------------


def _identifier(value, reason):
    try:
        return canonical_id(value)
    except (TypeError, ValueError):
        raise CommandRefused(reason) from None


def _quantity(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_QUANTITY:
        raise CommandRefused("INVALID_QUANTITY")
    return value


def _allowed(user, permission, location_id):
    try:
        return effective_access(user=user, permission=permission, location_id=location_id).allowed
    except ValueError:
        return False


def _location(user, location_id, permission, *, require_view=False):
    """An active, postable location the user may operate at (IAZ-1, IAZ-5)."""
    location_id = _identifier(location_id, "LOCATION_NOT_FOUND")
    location = StorageLocation.objects.filter(
        organization_id=user.organization_id, pk=location_id
    ).first()
    if location is None:
        raise CommandRefused("LOCATION_NOT_FOUND")
    if not _allowed(user, permission, location.pk):
        if _allowed(user, "view_stock", location.pk):
            raise CommandDenied(Actor(user=user))
        raise CommandRefused("LOCATION_NOT_FOUND")
    if require_view and not _allowed(user, "view_stock", location.pk):
        raise CommandRefused("LOCATION_NOT_FOUND")
    if location.state != "ACTIVE":
        raise CommandRefused("LOCATION_RETIRED")
    if location.kind == "IN_TRANSIT":
        raise CommandRefused("LOCATION_NOT_POSTABLE")
    return location


def _bound_for(user, location_id):
    """A two-stage transfer's destination (MOV-8): an active, postable location of the agency.

    The dispatcher needs no permission there, so none is checked; receipt is checked there.
    """
    location_id = _identifier(location_id, "LOCATION_NOT_FOUND")
    location = StorageLocation.objects.filter(
        organization_id=user.organization_id, pk=location_id
    ).first()
    if location is None:
        raise CommandRefused("LOCATION_NOT_FOUND")
    if location.state != "ACTIVE":
        raise CommandRefused("LOCATION_RETIRED")
    if location.kind == "IN_TRANSIT":
        raise CommandRefused("LOCATION_NOT_POSTABLE")
    return location


def _target(user, item_id, variant_id, operation):
    item_id = _identifier(item_id, "CATALOG_ITEM_NOT_FOUND")
    item = CatalogItem.objects.filter(organization_id=user.organization_id, pk=item_id).first()
    if item is None:
        raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
    variant = None
    if variant_id is not None:
        variant_id = _identifier(variant_id, "CATALOG_VARIANT_NOT_FOUND")
        variant = CatalogVariant.objects.filter(
            organization_id=user.organization_id, pk=variant_id, item=item
        ).first()
        if variant is None:
            raise CommandRefused("CATALOG_VARIANT_NOT_FOUND")
    elif CatalogVariant.objects.filter(organization_id=user.organization_id, item=item).exists():
        raise CommandRefused("VARIANT_REQUIRED")
    if item.kind != "INVENTORY":
        raise CommandRefused("ITEM_NOT_STOCKED")
    if operation == "PROPERTY_ASSIGN" and item.tracking_mode != "RETURNABLE":
        raise CommandRefused("ITEM_NOT_RETURNABLE")
    if item.tracking_mode == "INDIVIDUAL":
        raise CommandRefused("ITEM_IS_ASSET")
    if operation == "WITHDRAWAL" and item.tracking_mode != "CONSUMABLE":
        raise CommandRefused("PROPERTY_ASSIGNMENT_REQUIRED")
    # CAT-1: an inactive item or variant is not issued, also as an assigned quantity.
    if operation in ("WITHDRAWAL", "PROPERTY_ASSIGN") and not (
        item.active and (variant is None or variant.active)
    ):
        raise CommandRefused("CATALOG_ITEM_INACTIVE")
    return item, variant


def _prepare(
    user,
    *,
    operation,
    item_id,
    location_id,
    quantity,
    variant_id,
    destination_location_id,
    effective_at,
):
    if operation not in OPERATION_PERMISSIONS:
        raise CommandRefused("INVALID_OPERATION")
    permission = OPERATION_PERMISSIONS[operation]
    # Access first: an inaccessible source must not become an item/variant existence oracle.
    source = _location(user, location_id, permission, require_view=operation != "PROPERTY_ASSIGN")
    destination = None
    if operation in TRANSFER_OPERATIONS:
        if destination_location_id is None:
            raise CommandRefused("DESTINATION_REQUIRED")
        if operation == "TRANSFER":
            destination = _location(user, destination_location_id, permission)
        else:
            destination = _bound_for(user, destination_location_id)
        if str(destination.pk) == str(source.pk):
            raise CommandRefused("TRANSFER_SAME_LOCATION")
        if source.kind == "QUARANTINE" and not _allowed(user, "adjust", source.pk):
            raise CommandDenied(Actor(user=user))
    elif destination_location_id is not None:
        raise CommandRefused("INVALID_DESTINATION")
    quantity = _quantity(quantity)
    item, variant = _target(user, item_id, variant_id, operation)
    instant = ledger._effective_at(effective_at)
    today = stock.agency_today(user.organization, instant)
    return _Context(
        user=user,
        operation=operation,
        permission=permission,
        item=item,
        variant=variant,
        source=source,
        destination=destination,
        quantity=quantity,
        today=today,
    )


def _candidates(context):
    rows = StockBalance.objects.filter(
        organization_id=context.user.organization_id,
        item=context.item,
        location=context.source,
        quantity__gt=0,
    )
    if context.variant is None:
        rows = rows.filter(variant__isnull=True)
    else:
        rows = rows.filter(variant=context.variant)
    rows = list(rows.select_related("location").order_by("pk")[: MAX_CANDIDATES + 1])
    if len(rows) > MAX_CANDIDATES:
        raise CommandRefused("TOO_MANY_STOCK_GROUPS")
    from cya.inventory import holds

    held = holds.held_quantities(rows)
    for row in rows:
        row.held_quantity = held.get(str(row.pk), 0)
        row.available_quantity = max(0, row.quantity - row.held_quantity)
    return rows


def _reasons(context, balance):
    return stock.unusable_reasons(
        expiry=balance.expiry,
        location_kind=balance.location.kind,
        today=context.today,
        held=getattr(balance, "held_quantity", 0) > 0,
    )


def _reason_refusal(reasons):
    if stock.EXPIRED in reasons:
        return "STOCK_EXPIRED"
    if "HELD" in reasons:
        return "STOCK_HELD"
    if stock.QUARANTINED in reasons:
        return "LOCATION_QUARANTINED"
    if stock.IN_TRANSIT in reasons:
        return "LOCATION_NOT_POSTABLE"
    return "STOCK_NOT_USABLE"


def _available(context, balance, reasons):
    """The unheld physical quantity, with a synthetic HELD reason still failing closed."""
    available = getattr(balance, "available_quantity", balance.quantity)
    if stock.HELD in reasons and getattr(balance, "held_quantity", 0) <= 0:
        return 0
    return max(0, min(balance.quantity, available))


def _permitted_reasons(context, reasons, available):
    """Whether a physical pick's usability reasons fit this operation and direction.

    HELD is a quantity restriction, not a reason to reject the unheld part of a partial quantity
    hold. Full item/lot holds have no available quantity and are rejected by the caller.
    """
    if context.operation == "DISPOSITION":
        return stock.IN_TRANSIT not in reasons
    if available <= 0:
        return False
    reasons = tuple(reason for reason in reasons if reason != stock.HELD)
    if context.operation in ("WITHDRAWAL", "PROPERTY_ASSIGN"):
        return not reasons
    if context.source.kind == "QUARANTINE":
        return tuple(reasons) == (stock.QUARANTINED,)
    if context.destination.kind == "QUARANTINE":
        return tuple(reasons) in {(), (stock.EXPIRED,)}
    return not reasons


# FIFO -----------------------------------------------------------------------------------------


def _line_order(line):
    return (
        line.effective_at,
        line.ledger_transaction.recorded_at,
        str(line.ledger_transaction_id),
        line.line_number,
    )


def _fifo_keys(balances):
    """The oldest remaining stock's order for each group, using cost replay (CST-2)."""
    cache = {}
    first = {}
    layer_ids = set()
    fallback_ids = []
    for balance in balances:
        entries = costs.held(balance, cache)
        entry = entries[0] if entries else None
        first[str(balance.pk)] = entry
        if entry is not None and entry.layer is not None:
            layer_ids.add(entry.layer.pk)
        else:
            fallback_ids.append(balance.pk)
    layers = {
        layer.pk: layer
        for layer in CostLayer.objects.filter(pk__in=layer_ids).select_related(
            "ledger_line__ledger_transaction"
        )
    }
    fallback = {}
    if fallback_ids:
        for line in (
            LedgerLine.objects.filter(
                balance_id__in=fallback_ids,
                base_quantity__gt=0,
                ledger_transaction__recorded_at__isnull=False,
            )
            .select_related("ledger_transaction")
            .order_by(
                "balance_id",
                "effective_at",
                "ledger_transaction__recorded_at",
                "ledger_transaction_id",
                "line_number",
            )
        ):
            fallback.setdefault(str(line.balance_id), line)
    keys = {}
    for balance in balances:
        balance_id = str(balance.pk)
        entry = first[balance_id]
        received = entry.received_at if entry is not None else None
        line = None
        if entry is not None and entry.layer is not None:
            layer = layers.get(entry.layer.pk)
            line = layer.ledger_line if layer is not None else None
        else:
            line = fallback.get(balance_id)
        if received is None and line is not None:
            received = line.effective_at
        order = _line_order(line) if line is not None else (_MIN_INSTANT, _MIN_INSTANT, "", 0)
        keys[balance_id] = (
            balance.expiry is None,
            balance.expiry or _MAX_DATE,
            received is None,
            received or _MIN_INSTANT,
            order,
            balance_id,
        )
    return keys


def _allocation(context, balance, quantity, reasons):
    return Allocation(
        balance_id=str(balance.pk),
        item_id=str(context.item.pk),
        variant_id=str(context.variant.pk) if context.variant else None,
        location_id=str(context.source.pk),
        lot=balance.lot,
        expiry=balance.expiry,
        quantity=quantity,
        unusable_reasons=reasons,
    )


def _suggested(context, rows):
    usable = []
    for balance in rows:
        reasons = _reasons(context, balance)
        available = _available(context, balance, reasons)
        if available and not tuple(reason for reason in reasons if reason != stock.HELD):
            usable.append((balance, reasons, available))
    keys = _fifo_keys([balance for balance, _reasons_of, _available_of in usable])
    ordered = sorted(usable, key=lambda found: keys[str(found[0].pk)])
    lines = []
    remaining = context.quantity
    for balance, reasons, available in ordered:
        if remaining <= 0:
            break
        if len(lines) == ledger.MAX_LINES:
            raise CommandRefused("TOO_MANY_STOCK_GROUPS")
        quantity = min(remaining, available)
        lines.append(_allocation(context, balance, quantity, reasons))
        remaining -= quantity
    return Selection(
        requested=context.quantity,
        lines=lines,
        shortfall=remaining,
        physical_override=False,
    )


# Public interface ----------------------------------------------------------------------------


def suggest(
    user,
    *,
    operation,
    item_id,
    location_id,
    quantity,
    variant_id=None,
    destination_location_id=None,
    effective_at=None,
):
    """Suggest a usable-stock split in FEFO/FIFO order (MOV-2, LOT-4).

    The result may be short; it never reserves stock. The caller decides whether its operation
    allows a shortfall (#590 overdraw) or must refuse it (#591/#594).
    """
    context = _prepare(
        user,
        operation=operation,
        item_id=item_id,
        location_id=location_id,
        quantity=quantity,
        variant_id=variant_id,
        destination_location_id=destination_location_id,
        effective_at=effective_at,
    )
    return _suggested(context, _candidates(context))


def choices(
    user,
    *,
    operation,
    item_id,
    location_id,
    variant_id=None,
    destination_location_id=None,
    effective_at=None,
):
    """Every stock group at the source that this operation may physically take, in FEFO/FIFO
    order, each with all it holds and its unusability reasons (MOV-2, LOT-3).

    Unlike ``suggest`` this includes the unusable groups the operation and direction allow: for a
    transfer, expired stock into quarantine, and quarantined stock out of it. It is what a user
    may choose instead of a suggestion; ``validate`` still decides. Nothing is locked or written.
    """
    context = _prepare(
        user,
        operation=operation,
        item_id=item_id,
        location_id=location_id,
        quantity=MAX_QUANTITY,
        variant_id=variant_id,
        destination_location_id=destination_location_id,
        effective_at=effective_at,
    )
    permitted = []
    for balance in _candidates(context):
        reasons = _reasons(context, balance)
        available = _available(context, balance, reasons)
        if _permitted_reasons(context, reasons, available):
            quantity = balance.quantity if context.operation == "DISPOSITION" else available
            permitted.append((balance, reasons, quantity))
    keys = _fifo_keys([balance for balance, _reasons_of, _quantity in permitted])
    permitted.sort(key=lambda found: keys[str(found[0].pk)])
    return [
        _allocation(context, balance, quantity, tuple(reasons))
        for balance, reasons, quantity in permitted
    ]


def validate(
    user,
    *,
    operation,
    item_id,
    location_id,
    quantity,
    picks,
    variant_id=None,
    destination_location_id=None,
    effective_at=None,
):
    """Validate the user's confirmed or physical group picks against current stock (MOV-2).

    ``picks`` is a list of ``{"balance_id": ..., "quantity": ...}`` mappings. The returned
    ``physical_override`` is derived from the unordered pick set versus a fresh suggestion; a
    caller cannot assert it. Nothing is locked or written.
    """
    context = _prepare(
        user,
        operation=operation,
        item_id=item_id,
        location_id=location_id,
        quantity=quantity,
        variant_id=variant_id,
        destination_location_id=destination_location_id,
        effective_at=effective_at,
    )
    if not isinstance(picks, list | tuple) or not 1 <= len(picks) <= ledger.MAX_LINES:
        raise CommandRefused("INVALID_PICKS")
    rows = _candidates(context)
    by_id = {str(row.pk): row for row in rows}
    lines = []
    seen = set()
    total = 0
    for pick in picks:
        if not isinstance(pick, dict) or set(pick) != {"balance_id", "quantity"}:
            raise CommandRefused("INVALID_PICKS")
        balance_id = _identifier(pick["balance_id"], "STOCK_GROUP_NOT_FOUND")
        if balance_id in seen:
            raise CommandRefused("DUPLICATE_STOCK_GROUP")
        seen.add(balance_id)
        quantity = _quantity(pick["quantity"])
        balance = by_id.get(balance_id)
        if balance is None:
            raise CommandRefused("STOCK_GROUP_NOT_FOUND")
        reasons = _reasons(context, balance)
        available = _available(context, balance, reasons)
        if not _permitted_reasons(context, reasons, available):
            raise CommandRefused(_reason_refusal(reasons))
        if quantity > (balance.quantity if context.operation == "DISPOSITION" else available):
            raise CommandRefused("INSUFFICIENT_STOCK")
        total += quantity
        if total > context.quantity:
            raise CommandRefused("SELECTION_EXCEEDS_REQUEST")
        lines.append(_allocation(context, balance, quantity, reasons))
    fresh = _suggested(context, rows)
    return Selection(
        requested=context.quantity,
        lines=lines,
        shortfall=context.quantity - total,
        physical_override=frozenset((line.balance_id, line.quantity) for line in lines)
        != fresh.pairs(),
    )
