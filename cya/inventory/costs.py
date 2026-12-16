"""Acquisition cost layers, valuation and cost corrections (SPEC 10.7 CST-1 to CST-4; issue #586).

**Entering a cost (CST-1).** A receipt or opening-balance line may carry a cost per entered unit;
leaving it out records the cost as **unknown**, which is not zero. Entering one needs *financial
manage* at the line's location (CST-3). The cost is stored as entered and per base unit.

**Layers (CST-2).** Posting stores one layer for each receipt, opening-balance or return line
(``record_layers``, inside the posting): at the cost entered or unknown, and for a return always
unknown, since a return is not linked to its issue yet [P] (#593). Nothing else is stored.

Which layers each group holds is derived (``held``) by replaying the stock's ledger lines in
effective order (effective instant, then recording, then transaction and line): every outgoing
line takes its group's oldest layers first, and a transfer's incoming end receives exactly what
its outgoing end took, keeping each layer and its cost (MOV-7). A backdated posting therefore
changes which layers later withdrawals and transfers took, as it changes the balances (LCR-2).
Stock with no layer (posted before costs were kept) is *unrecorded*: unknown cost, in ledger
order. Returnable assignments (PROP-5) and linked returns arrive with property (#613) and follow
the same replay.

**Corrections (CST-3, LCR-1).** ``correct_cost`` changes a layer's cost. It needs financial manage
at the layer's location and a reason, and is audited against the posting. The layer keeps the cost
it was entered with; its current cost is the latest correction, wherever its stock went.

**Valuation (CST-4).** A value states the quantity whose cost is unknown and is complete only when
there is none. ``valuation`` shows only groups at locations where the user has *financial view*;
others are absent (IAZ-5).
"""

import decimal
from collections import deque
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


def record_layers(transaction_type, entries):
    """Store the layers of a posting's receipt, opening-balance or return lines (CST-1, CST-2).

    ``entries`` are (line, entered cost or None) for each line of the posting.
    """
    if transaction_type not in ("RECEIPT", "OPENING_BALANCE", "RETURN"):
        return
    for line, entered in entries:
        if transaction_type == "RETURN":
            entered = None
        CostLayer.objects.create(
            organization_id=line.organization_id,
            balance_id=line.balance_id,
            ledger_line=line,
            origin=transaction_type,
            quantity=line.base_quantity,
            entered_unit_cost=entered,
            unit_cost=base_cost(entered, line.base_per_unit),
        )


@dataclass
class Held:
    """Stock a group holds from one layer, or unrecorded stock (``layer`` None): unknown cost."""

    layer: object
    quantity: int
    received_at: object
    transferred: bool = False


def _take(queue, quantity, pad=True):
    taken = []
    while quantity > 0 and queue:
        first = queue[0]
        used = min(first.quantity, quantity)
        taken.append(Held(first.layer, used, first.received_at, first.transferred))
        first.quantity -= used
        quantity -= used
        if first.quantity == 0:
            queue.popleft()
    if quantity > 0 and pad:
        # More left than the replay shows it held: the rest is of unknown cost.
        taken.append(Held(None, quantity, None, False))
    return taken


def _replay(organization_id, item_id, variant_id, lot, expiry):
    """What each group of one stock identity holds, oldest first: {balance id: [Held]}."""
    lines = LedgerLine.objects.filter(
        organization_id=organization_id,
        item_id=item_id,
        variant_id=variant_id,
        lot=lot,
        expiry=expiry,
        ledger_transaction__recorded_at__isnull=False,
    ).order_by(
        "effective_at", "ledger_transaction__recorded_at", "ledger_transaction_id", "line_number"
    )
    if variant_id is None:
        lines = lines.filter(variant_id__isnull=True)
    if expiry is None:
        lines = lines.filter(expiry__isnull=True)
    lines = list(lines.select_related("ledger_transaction"))
    layers = {
        layer.ledger_line_id: layer
        for layer in CostLayer.objects.filter(ledger_line__in=[line.pk for line in lines])
    }
    queues = {}
    index = 0
    while index < len(lines):
        # One transaction at a time: its outgoing ends first, so a transfer's incoming end
        # receives what its outgoing end took.
        end = index
        while (
            end < len(lines)
            and lines[end].ledger_transaction_id == lines[index].ledger_transaction_id
        ):
            end += 1
        batch = lines[index:end]
        index = end
        moving = {}
        for line in batch:
            if line.base_quantity < 0:
                taken = _take(queues.setdefault(line.balance_id, deque()), -line.base_quantity)
                if line.ledger_transaction.transaction_type == "TRANSFER":
                    # A queue per pair of locations, so nothing taken is ever overwritten (the
                    # ledger also refuses two lines of one stock group in a posting).
                    moving.setdefault(
                        (line.location_id, line.counterpart_location_id), deque()
                    ).extend(taken)
        for line in batch:
            if line.base_quantity <= 0:
                continue
            queue = queues.setdefault(line.balance_id, deque())
            if line.ledger_transaction.transaction_type == "TRANSFER":
                source = moving.get((line.counterpart_location_id, line.location_id), deque())
                taken = _take(source, line.base_quantity, pad=False)
                for held in taken:
                    queue.append(Held(held.layer, held.quantity, held.received_at, True))
                missing = line.base_quantity - sum(held.quantity for held in taken)
                if missing > 0:
                    queue.append(Held(None, missing, line.effective_at, True))
            else:
                queue.append(Held(layers.get(line.pk), line.base_quantity, line.effective_at))
    return {balance_id: list(queue) for balance_id, queue in queues.items()}


def held(balance, cache=None):
    """The layers a stock group holds, oldest first, as Held entries (CST-2)."""
    key = (
        balance.organization_id,
        balance.item_id,
        balance.variant_id,
        balance.lot,
        balance.expiry,
    )
    if cache is not None and key in cache:
        groups = cache[key]
    else:
        groups = _replay(*key)
        if cache is not None:
            cache[key] = groups
    return [entry for entry in groups.get(balance.pk, []) if entry.quantity > 0]


def unit_cost(layer):
    """A layer's current cost per base unit, or None when unknown (CST-1, CST-3)."""
    if layer is None:
        return None
    corrected = CostCorrection.objects.filter(layer=layer).order_by("-sequence").first()
    return corrected.unit_cost if corrected else layer.unit_cost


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


def group_value(balance, cache=None):
    """The value of one stock group from the layers it holds (CST-2, CST-4)."""
    value = Value()
    for entry in held(balance, cache):
        cost = unit_cost(entry.layer)
        if cost is None:
            value.unknown_quantity += entry.quantity
        else:
            value.known += cost * entry.quantity
            value.known_quantity += entry.quantity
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
    replays = {}
    for balance in rows.select_related("item", "variant", "location").order_by(
        "item__name", "location__name", "expiry", "lot", "id"
    ):
        if not may_view_costs(user, balance.location_id, cache):
            continue
        value = group_value(balance, replays)
        total.add(value)
        total.groups.append((balance, value))
    return total


# Corrections ----------------------------------------------------------------------------------


def correct_cost(*, layer_id, unit_cost, reason, **context):
    """Correct a layer's cost per entered unit; None records it as unknown (CST-3).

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


def allowed_at_root(user, permission):
    """Whether ``user`` holds ``permission`` at the agency root, which covers every location."""
    from cya.inventory.access import current_entries, current_role_ids, resolve_access

    if not user.active or not user.organization.active:
        return False
    roles = current_role_ids(user)
    entries = current_entries(organization_id=user.organization_id, role_ids=roles)
    return resolve_access(
        role_ids=roles, permission=permission, location_path=(None,), entries=entries
    ).allowed
