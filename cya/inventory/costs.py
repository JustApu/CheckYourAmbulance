"""Acquisition cost layers, valuation and cost corrections (SPEC 10.7 CST-1 to CST-5; issue #586).

**Entering a cost (CST-1).** A receipt or opening-balance line may carry a cost per entered unit;
leaving it out records the cost as **unknown**, which is not zero. Entering one needs *financial
manage* at the line's location (CST-3). The cost is stored as entered and per base unit.

**Layers (CST-2).** Posting creates the layers of each incoming line (``record_layers``, called
by the ledger inside the posting):
- a receipt or opening balance: one layer, at the cost entered or unknown;
- a return: one layer of unknown cost, since a return is not linked to its issue yet [P] (#593);
- a transfer in: one layer for each source layer it takes, first in, first out, pointing at that
  layer so it keeps its cost (MOV-7).

Stock posted before costs were kept has no layer; it counts as *unrecorded* stock of unknown
cost, oldest in its group, and a transfer of it arrives as an unrecorded layer that a correction
may give a cost. Which layers a group still holds is derived from the ledger
(``remaining_layers``). A transfer's
picks are recorded by its layers; every other outgoing line takes from the oldest remaining
layers, in the order the ledger lines are effective. The layers of a group always add up to the
quantity that entered it, so what remains always equals its balance. Returnable assignments
(PROP-5) and linked returns arrive with property (#613); their layers follow the same rules.

**Corrections (CST-3, LCR-1).** ``correct_cost`` changes the cost of an origin layer (a receipt,
opening balance or return). It needs financial manage at that layer's location and a reason, and
is audited. The layer keeps the cost it was entered with; its current cost is the latest
correction, and the layers transferred from it follow.

**Valuation (CST-4).** A value states the quantity whose cost is unknown and is complete only when
there is none. ``valuation`` shows only groups at locations where the user has *financial view*;
others are absent (IAZ-5).
"""

import decimal
from dataclasses import dataclass, field
from decimal import Decimal

from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory.access import current_entries, current_role_ids, location_path, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    BASE_COST_PLACES,
    COST_PLACES,
    MAX_COST,
    CostCorrection,
    CostLayer,
    LedgerLine,
    StockBalance,
)

CENT = Decimal("0.01")
MAX_REASON = 2000


CORRECTABLE = frozenset({"RECEIPT", "OPENING_BALANCE", "RETURN", "UNRECORDED"})


# Values ---------------------------------------------------------------------------------------


def parse_cost(value):
    """A cost per entered unit: None (unknown), or a non-negative amount with up to 4 places."""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, str | int | Decimal):
        raise CommandRefused("INVALID_COST")
    try:
        amount = Decimal(str(value).strip())
    except decimal.InvalidOperation:
        raise CommandRefused("INVALID_COST") from None
    if (
        not amount.is_finite()
        or amount < 0
        or amount >= MAX_COST
        or amount.as_tuple().exponent < -COST_PLACES
    ):
        raise CommandRefused("INVALID_COST")
    return amount.quantize(Decimal(1).scaleb(-COST_PLACES))


def base_cost(entered, base_per_unit):
    """The cost of one base unit, from a cost per entered unit (CST-1)."""
    if entered is None:
        return None
    return (entered / base_per_unit).quantize(
        Decimal(1).scaleb(-BASE_COST_PLACES), rounding=decimal.ROUND_HALF_EVEN
    )


def _allowed(user, permission, location_id, cache=None):
    key = (permission, location_id)
    if cache is not None and key in cache:
        return cache[key]
    if not user.active or not user.organization.active:
        allowed = False
    else:
        roles = current_role_ids(user)
        entries = current_entries(organization_id=user.organization_id, role_ids=roles)
        allowed = resolve_access(
            role_ids=roles,
            permission=permission,
            location_path=location_path(location_id, organization_id=user.organization_id),
            entries=entries,
        ).allowed
    if cache is not None:
        cache[key] = allowed
    return allowed


def may_view_costs(user, location_id, cache=None):
    """CST-3: financial view at the location."""
    return _allowed(user, "financial_view", location_id, cache)


# Layers ---------------------------------------------------------------------------------------


def _unrecorded(line, quantity):
    """Stock of a line with no layer for it (posted before costs were kept): unknown cost."""
    return CostLayer(
        id=None,
        organization_id=line.organization_id,
        balance_id=line.balance_id,
        ledger_line=line,
        sequence=0,
        origin="UNRECORDED",
        quantity=quantity,
    )


def remaining_layers(balance, exclude_transaction_id=None):
    """The layers a stock group still holds, oldest first, as (layer, quantity) pairs (CST-2).

    Lines are taken in ledger order (effective instant, then recording). A transfer's picks are its
    layers; every other outgoing quantity leaves the oldest layers first. ``exclude_transaction_id``
    leaves out the posting being recorded.
    """
    lines = LedgerLine.objects.filter(
        balance_id=balance.pk, ledger_transaction__recorded_at__isnull=False
    )
    if exclude_transaction_id is not None:
        lines = lines.exclude(ledger_transaction_id=exclude_transaction_id)
    inbound = list(
        lines.filter(base_quantity__gt=0)
        .select_related("ledger_transaction")
        .order_by("effective_at", "ledger_transaction__recorded_at", "line_number")
    )
    by_line = {}
    for layer in CostLayer.objects.filter(ledger_line__in=[line.pk for line in inbound]).order_by(
        "sequence"
    ):
        by_line.setdefault(layer.ledger_line_id, []).append(layer)
    ordered = []
    for line in inbound:
        rows = by_line.get(line.pk, [])
        for row in rows:
            row.ledger_line = line
        missing = line.base_quantity - sum(row.quantity for row in rows)
        ordered.extend(rows)
        if missing > 0:
            ordered.append(_unrecorded(line, missing))
    available = [layer.quantity for layer in ordered]
    index = {layer.pk: number for number, layer in enumerate(ordered) if layer.pk is not None}
    picks = CostLayer.objects.filter(source_layer__balance_id=balance.pk)
    if exclude_transaction_id is not None:
        picks = picks.exclude(ledger_line__ledger_transaction_id=exclude_transaction_id)
    picked = 0
    for source_id, quantity in picks.values_list("source_layer_id", "quantity"):
        available[index[source_id]] -= quantity
        picked += quantity
    outgoing = -sum(lines.filter(base_quantity__lt=0).values_list("base_quantity", flat=True))
    taken = outgoing - picked
    remaining = []
    for layer, quantity in zip(ordered, available, strict=True):
        used = min(quantity, max(taken, 0))
        taken -= used
        if quantity - used > 0:
            remaining.append((layer, quantity - used))
    if taken > 0:
        raise CommandRefused("COST_LAYERS_INCONSISTENT")
    return remaining


def _pick(balance, quantity, transaction_id):
    """The source layers a transfer takes, first in, first out, as (layer, quantity) pairs."""
    picks = []
    for layer, held in remaining_layers(balance, exclude_transaction_id=transaction_id):
        if quantity == 0:
            break
        used = min(held, quantity)
        picks.append((layer, used))
        quantity -= used
    if quantity:
        raise CommandRefused("COST_LAYERS_INCONSISTENT")
    return picks


def record_layers(transaction_type, entries):
    """Create the cost layers of a posting's incoming lines (called inside the posting).

    ``entries`` are (line, source balance or None, entered cost) for each line of the posting, in
    line order; the source balance is the group the incoming end of a transfer comes from.
    """
    layers = []
    for line, source_balance, entered in entries:
        if line.base_quantity <= 0:
            continue
        if transaction_type == "TRANSFER":
            number = 0
            for source, used in _pick(
                source_balance, line.base_quantity, line.ledger_transaction_id
            ):
                number += 1
                # Stock with no layer moves as unrecorded stock: its cost stays unknown.
                layers.append(
                    CostLayer(
                        organization_id=line.organization_id,
                        balance_id=line.balance_id,
                        ledger_line=line,
                        sequence=number,
                        origin="TRANSFER" if source.pk is not None else "UNRECORDED",
                        quantity=used,
                        source_layer=source if source.pk is not None else None,
                    )
                )
            continue
        layers.append(
            CostLayer(
                organization_id=line.organization_id,
                balance_id=line.balance_id,
                ledger_line=line,
                sequence=1,
                origin=transaction_type,
                quantity=line.base_quantity,
                entered_unit_cost=entered,
                unit_cost=base_cost(entered, line.base_per_unit),
            )
        )
    # One at a time, so each layer's checks see the layers before it (migration 0016).
    for layer in layers:
        layer.save(force_insert=True)


def origin_of(layer):
    """The receipt, opening balance or return layer a layer's cost comes from."""
    seen = set()
    while layer.source_layer_id is not None:
        if layer.pk in seen:
            raise ValueError("cost layer cycle")
        seen.add(layer.pk)
        layer = layer.source_layer
    return layer


def unit_cost(layer):
    """A layer's current cost per base unit, or None when unknown (CST-1, CST-3)."""
    origin = origin_of(layer)
    if origin.pk is None:
        return None
    corrected = CostCorrection.objects.filter(layer=origin).order_by("-sequence").first()
    return corrected.unit_cost if corrected else origin.unit_cost


# Valuation ------------------------------------------------------------------------------------


@dataclass
class Value:
    """A stock value (CST-4): complete only when no quantity has an unknown cost."""

    known: Decimal = Decimal("0")
    known_quantity: int = 0
    unknown_quantity: int = 0
    groups: list = field(default_factory=list)

    @property
    def complete(self):
        return self.unknown_quantity == 0

    @property
    def rounded(self):
        return self.known.quantize(CENT, rounding=decimal.ROUND_HALF_EVEN)

    def add(self, other):
        self.known += other.known
        self.known_quantity += other.known_quantity
        self.unknown_quantity += other.unknown_quantity


def group_value(balance):
    """The value of one stock group from the layers it holds (CST-2, CST-4)."""
    value = Value()
    for layer, quantity in remaining_layers(balance):
        cost = unit_cost(layer)
        if cost is None:
            value.unknown_quantity += quantity
        else:
            value.known += cost * quantity
            value.known_quantity += quantity
    return value


def valuation(user, *, item_id=None, location_id=None):
    """Stock value at the locations where ``user`` has financial view (CST-3, CST-4, IAZ-5).

    Returns a Value whose ``groups`` lists (balance, Value) for each group with stock.
    """
    rows = StockBalance.objects.filter(organization_id=user.organization_id, quantity__gt=0)
    if item_id is not None:
        rows = rows.filter(item_id=item_id)
    if location_id is not None:
        rows = rows.filter(location_id=location_id)
    total = Value()
    cache = {}
    for balance in rows.select_related("item", "variant", "location").order_by(
        "item__name", "location__name", "expiry", "lot", "id"
    ):
        if not may_view_costs(user, balance.location_id, cache):
            continue
        value = group_value(balance)
        total.add(value)
        total.groups.append((balance, value))
    return total


# Corrections ----------------------------------------------------------------------------------


def correct_cost(*, layer_id, unit_cost, reason, **context):
    """Correct an origin layer's cost per entered unit; None records it as unknown (CST-3).

    Needs financial manage at the layer's location and a reason; audited against the posting.
    """
    layer_id = canonical_id(layer_id)
    org_id = context["organization_id"]
    request = {"layer_id": layer_id, "unit_cost": None if unit_cost is None else str(unit_cost)}
    request["reason"] = reason

    def build(actor):
        entered = parse_cost(unit_cost)
        if not isinstance(reason, str) or len(reason) > MAX_REASON or not reason.strip():
            raise CommandRefused("COST_REASON_REQUIRED")
        row = (
            CostLayer.objects.filter(organization_id=org_id, pk=layer_id)
            .select_related("ledger_line", "balance")
            .first()
        )
        if row is None:
            raise CommandRefused("COST_LAYER_NOT_FOUND")
        if row.origin not in CORRECTABLE:
            # The cost belongs to the layer it was transferred from; correct that one.
            raise CommandRefused("COST_LAYER_NOT_ORIGIN")
        if not _allowed(actor.user, "financial_manage", row.balance.location_id):
            raise CommandDenied(actor)

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            previous = CostCorrection.objects.filter(layer=row).order_by("-sequence").first()
            current_cost = previous.entered_unit_cost if previous else row.entered_unit_cost
            if current_cost == entered:
                raise CommandRefused("NO_CHANGE")
            CostCorrection.objects.create(
                organization_id=org_id,
                layer=row,
                sequence=(previous.sequence if previous else 0) + 1,
                entered_unit_cost=entered,
                unit_cost=base_cost(entered, row.ledger_line.base_per_unit),
                reason=reason.strip(),
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"layer_id": layer_id},
            apply=apply,
            target_type="LEDGER_TRANSACTION",
            target_id=str(row.ledger_line.ledger_transaction_id),
            new_snapshot={"schema_version": 1, "values": {"cost_corrected": True}},
        )

    canonical_id(context["actor_id"])
    return run_command(
        organization_id=org_id,
        operation_id=context["operation_id"],
        command_type="COST_CORRECT",
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(org_id, context["actor_id"]),
        prepare=build,
    )
