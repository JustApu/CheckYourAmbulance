"""Acquisition cost layers, valuation and cost corrections (SPEC 10.7 CST-1 to CST-4; issue #586).

**Entering a cost (CST-1).** A receipt or opening-balance line may carry a cost per entered unit;
leaving it out records the cost as **unknown**, which is not zero. Entering one needs *financial
manage* at the line's location (CST-3). The cost is stored as entered and per base unit.

**Layers (CST-2).** Posting stores one layer for each receipt, opening-balance or return line
(``record_layers``, inside the posting): at the cost entered or unknown, and for a return always
unknown, linked to its withdrawal or not (#593): the withdrawal's layers are not traced back,
and ``correct_cost`` may give the returned layer a cost later. Nothing else is stored.

Which layers each group holds is derived (``held``) by replaying the stock's ledger lines in
effective order (effective instant, then recording, then transaction and line): every outgoing
line takes its group's oldest layers first, and a transfer's incoming end receives exactly what
its outgoing end took, keeping each layer and its cost (MOV-7). A backdated posting therefore
changes which layers later withdrawals and transfers took, as it changes the balances (LCR-2).
Stock with no layer (posted before costs were kept) is *unrecorded*: unknown cost, in ledger
order.

**Returnable assignments (CST-2, CST-5, PROP-5; #613).** A PROPERTY_ASSIGN line takes its group's
oldest layers like a withdrawal, and the assignment keeps them, in one pool of *outstanding*
stock and one of *permanently issued* stock per stock identity. A PROPERTY_RETURN line brings
back exactly what its return takes from those pools, keeping each layer and its cost, as a
transfer's incoming end does: it stores no new layer (a RETURN layer can never carry a known
cost). Which pool and identity each step uses is read from the assignment's events and ledger
lines (``assignment_walk``): a return takes outstanding stock first, then permanently issued
stock (a voluntary return); a conversion to a permanent issue moves outstanding stock to the
issued pool, and a conversion back moves it back, each oldest first and in the order the
assignment took its identities. ``assignment_value`` is the outstanding value (the cost of the
outstanding pool) and the issued value, which stays readable but is not outstanding (CST-5).
Write-off (#617) will take from the same pools.

**Corrections (CST-3, LCR-1).** ``correct_cost`` changes a layer's cost. It needs financial manage
at the layer's location and a reason, and is audited against the posting. The layer keeps the cost
it was entered with; its current cost is the latest correction, wherever its stock went.

**Valuation (CST-4).** A value states the quantity whose cost is unknown and is complete only when
there is none. ``valuation`` shows only groups at locations where the user has *financial view*;
others are absent (IAZ-5). It reads the history of many stock identities at a time and replays each
with the same code as a single group, so its queries grow only with each part read, not with each
group (issue #897).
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
    PropertyAssignmentEvent,
    StockBalance,
)

ASSIGN_OUT = "PROPERTY_ASSIGN"
RETURN_IN = "PROPERTY_RETURN"
OUTSTANDING = "OUTSTANDING"
ISSUED = "ISSUED"

CENT = Decimal("0.01")
MAX_REASON = 2000


class ReplayLimit(ValueError):
    """A bounded cost-history replay would exceed its line budget."""


class ReplayBudget:
    """The total ledger history one report may replay, across stock identities."""

    def __init__(self, limit):
        self.remaining = max(0, int(limit))

    def window(self, limit=None):
        return self.remaining if limit is None else min(limit, self.remaining)

    def consume(self, count):
        if count > self.remaining:
            raise ReplayLimit("too many ledger lines to replay in one report")
        self.remaining -= count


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


def _take_back(queue, quantity, layers):
    """Take ``quantity`` from ``queue``, the entries of ``layers`` (newest first) before the rest
    (FIFO): a correction takes back the stock its reversed line brought in (#596)."""
    taken = []
    if layers:
        for entry in reversed(queue):
            if quantity <= 0:
                break
            if entry.layer is None or entry.layer.pk not in layers:
                continue
            used = min(entry.quantity, quantity)
            taken.append(Held(entry.layer, used, entry.received_at, entry.transferred))
            entry.quantity -= used
            quantity -= used
        kept = [entry for entry in queue if entry.quantity > 0]
        queue.clear()
        queue.extend(kept)
    return taken + _take(queue, quantity)


def identity(line):
    """A ledger line's stock identity, without its location: item, variant, lot and expiry."""
    return (
        str(line.item_id),
        str(line.variant_id) if line.variant_id else None,
        line.lot,
        line.expiry,
    )


@dataclass
class Walk:
    """A returnable quantity assignment's steps, per stock identity (CST-2, CST-5).

    ``identities`` are in the order its PROPERTY_ASSIGN lines took them; ``outstanding`` and
    ``issued`` are the quantities of each after its latest event; ``steps`` holds, per identity
    and in event order, ``("ASSIGN", line id, to issued)``, ``("ISSUE", quantity)``,
    ``("UNISSUE", quantity)`` and ``("RETURN", line id, from outstanding, from issued)``.
    """

    identities: list = field(default_factory=list)
    outstanding: dict = field(default_factory=dict)
    issued: dict = field(default_factory=dict)
    steps: dict = field(default_factory=dict)


def assignment_walk(assignment_id):
    """The steps of a returnable quantity assignment, from its events and ledger lines."""
    return _assignment_walks([assignment_id])[str(assignment_id)]


def _assignment_walks(assignment_ids):
    """``assignment_walk`` of several assignments, read together: {assignment id: Walk}."""
    lines = {str(assignment_id): [] for assignment_id in assignment_ids}
    events = {assignment_id: [] for assignment_id in lines}
    if not lines:
        return {}
    for line in (
        LedgerLine.objects.filter(
            property_assignment_id__in=list(lines), ledger_transaction__recorded_at__isnull=False
        )
        .select_related("ledger_transaction")
        .order_by("ledger_transaction__recorded_at", "ledger_transaction_id", "line_number")
    ):
        lines[str(line.property_assignment_id)].append(line)
    for event in PropertyAssignmentEvent.objects.filter(assignment_id__in=list(lines)).order_by(
        "sequence"
    ):
        events[str(event.assignment_id)].append(event)
    return {
        assignment_id: _walk_of(lines[assignment_id], events[assignment_id])
        for assignment_id in lines
    }


def _walk_of(lines, events):
    by_command = {}
    for line in lines:
        by_command.setdefault(line.ledger_transaction.command_id, []).append(line)
    walk = Walk()
    issued_before = 0
    for event in events:
        if event.outstanding_quantity is None:
            return walk  # an asset's assignment
        moved = by_command.get(event.command_id, [])
        if event.event_type == "ASSIGNED":
            to_issued = event.issued_quantity > 0
            for line in moved:
                key = identity(line)
                if key not in walk.outstanding:
                    walk.identities.append(key)
                    walk.outstanding[key] = walk.issued[key] = 0
                pool = walk.issued if to_issued else walk.outstanding
                pool[key] += -line.base_quantity
                walk.steps.setdefault(key, []).append(("ASSIGN", str(line.pk), to_issued))
        elif event.event_type == "RETURNED":
            for line in moved:
                key = identity(line)
                outstanding = min(walk.outstanding.get(key, 0), line.base_quantity)
                walk.outstanding[key] = walk.outstanding.get(key, 0) - outstanding
                walk.issued[key] = walk.issued.get(key, 0) - (line.base_quantity - outstanding)
                walk.steps.setdefault(key, []).append(
                    ("RETURN", str(line.pk), outstanding, line.base_quantity - outstanding)
                )
        elif event.event_type == "CONVERTED":
            change = event.issued_quantity - issued_before
            source, target, step = (
                (walk.outstanding, walk.issued, "ISSUE")
                if change > 0
                else (walk.issued, walk.outstanding, "UNISSUE")
            )
            remaining = abs(change)
            for key in walk.identities:
                moving = min(source[key], remaining)
                if moving > 0:
                    source[key] -= moving
                    target[key] += moving
                    walk.steps[key].append((step, moving))
                    remaining -= moving
        issued_before = event.issued_quantity
    return walk


def _replay(organization_id, item_id, variant_id, lot, expiry, *, limit=None, budget=None):
    """What each group of one stock identity holds, oldest first: {balance id: [Held]}."""
    return _replay_all(
        organization_id, item_id, variant_id, lot, expiry, limit=limit, budget=budget
    )[0]


# The order in which ledger lines are replayed: by effective instant, then by when they were
# recorded, then by transaction and line. ``ledger._never_negative`` walks a group's history in
# this same order, so the balances it checks are the ones this replay derives costs from.
REPLAY_ORDER = (
    "effective_at",
    "ledger_transaction__recorded_at",
    "ledger_transaction_id",
    "line_number",
)


@dataclass
class History:
    """What the replay of one stock identity reads: its ledger lines in ``REPLAY_ORDER``, the
    layer each incoming line brought by line id, and the walks of its returnable assignments."""

    lines: list
    layers: dict
    walks: dict = field(default_factory=dict)


# How many stock groups' histories are read in one query. An identity is never split.
GROUPS_PER_READ = 500


def _with_current_costs(layers, corrections):
    """Keep each layer's current cost (CST-3) on it, so ``unit_cost`` does not ask per layer."""
    latest = dict(corrections.order_by("sequence").values_list("layer_id", "unit_cost"))
    for layer in layers:
        layer.current_unit_cost = latest.get(layer.pk, layer.unit_cost)
    return {layer.ledger_line_id: layer for layer in layers}


def _histories(organization_id, identities):
    """Yield {identity: History} for ``identities`` (as ``identity`` gives them), part by part."""
    wanted = {key: [] for key in identities}
    for balance in StockBalance.objects.filter(
        organization_id=organization_id, item_id__in={key[0] for key in wanted}
    ).only("id", "item_id", "variant_id", "lot", "expiry"):
        # Also groups now empty: their lines are part of the identity's history.
        if identity(balance) in wanted:
            wanted[identity(balance)].append(balance.pk)
    part = {}
    for key, balance_ids in wanted.items():
        part[key] = balance_ids
        if sum(map(len, part.values())) >= GROUPS_PER_READ:
            yield _read_histories(organization_id, part)
            part = {}
    if part:
        yield _read_histories(organization_id, part)


def _read_histories(organization_id, part):
    balance_ids = [pk for group in part.values() for pk in group]
    lines = {key: [] for key in part}
    assignments = set()
    for line in (
        LedgerLine.objects.filter(
            organization_id=organization_id,
            balance_id__in=balance_ids,
            ledger_transaction__recorded_at__isnull=False,
        )
        .order_by(*REPLAY_ORDER)
        .select_related("ledger_transaction")
    ):
        lines[identity(line)].append(line)
        if line.property_assignment_id:
            assignments.add(str(line.property_assignment_id))
    layers = _with_current_costs(
        list(CostLayer.objects.filter(balance_id__in=balance_ids)),
        CostCorrection.objects.filter(layer__balance_id__in=balance_ids),
    )
    walks = _assignment_walks(assignments)
    return {key: History(lines[key], layers, walks) for key in part}


def _read_history(organization_id, item_id, variant_id, lot, expiry, *, limit=None, budget=None):
    """One identity's History, refused when it would exceed ``limit`` or ``budget``."""
    lines = LedgerLine.objects.filter(
        organization_id=organization_id,
        item_id=item_id,
        variant_id=variant_id,
        lot=lot,
        expiry=expiry,
        ledger_transaction__recorded_at__isnull=False,
    ).order_by(*REPLAY_ORDER)
    if variant_id is None:
        lines = lines.filter(variant_id__isnull=True)
    if expiry is None:
        lines = lines.filter(expiry__isnull=True)
    lines = lines.select_related("ledger_transaction")
    read_limit = budget.window(limit) if budget is not None else limit
    if read_limit is not None:
        lines = list(lines[: read_limit + 1])
        if len(lines) > read_limit:
            raise ReplayLimit("too many ledger lines to replay in one report")
    else:
        lines = list(lines)
    if budget is not None:
        budget.consume(len(lines))
    found = list(CostLayer.objects.filter(ledger_line__in=[line.pk for line in lines]))
    corrections = CostCorrection.objects.filter(layer__in=[layer.pk for layer in found])
    return History(lines, _with_current_costs(found, corrections))


def _replay_all(
    organization_id,
    item_id,
    variant_id,
    lot,
    expiry,
    *,
    include_taken=False,
    limit=None,
    budget=None,
    history=None,
):
    """``_replay``'s groups, and what each returnable quantity assignment holds of this identity:
    {assignment id: {OUTSTANDING: [Held], ISSUED: [Held]}} (CST-2).

    ``history`` is what ``_histories`` read for this identity; without it, it is read here."""
    if history is None:
        history = _read_history(
            organization_id, item_id, variant_id, lot, expiry, limit=limit, budget=budget
        )
    lines, layers = history.lines, history.layers
    queues = {}
    # Per line (#596): the layers each incoming line brought in, and what each outgoing line took
    # and has not been brought back by a correction yet.
    brought = {}
    took = {}
    took_values = {}
    # Returnable assignments of this identity (CST-2): their pools, and their steps not yet run.
    pools = {}
    pending = {}

    def steps_of(assignment_id, key):
        if assignment_id not in pending:
            walk = history.walks.get(assignment_id) or assignment_walk(assignment_id)
            pending[assignment_id] = deque(walk.steps.get(key, ()))
            pools[assignment_id] = {OUTSTANDING: deque(), ISSUED: deque()}
        return pending[assignment_id], pools[assignment_id]

    def run(assignment_id, key, line_id, taken=()):
        """Run the assignment's steps up to the one of ``line_id`` (all when None): an ASSIGN
        step keeps ``taken``; a RETURN step's stock is returned."""
        steps, pool = steps_of(assignment_id, key)
        while steps:
            step = steps[0]
            if step[0] in ("ISSUE", "UNISSUE"):
                steps.popleft()
                source, target = (
                    (OUTSTANDING, ISSUED) if step[0] == "ISSUE" else (ISSUED, OUTSTANDING)
                )
                pool[target].extend(_take(pool[source], step[1], pad=False))
                continue
            if step[1] != line_id:
                return []  # this step belongs to a later line
            steps.popleft()
            if step[0] == "ASSIGN":
                pool[ISSUED if step[2] else OUTSTANDING].extend(taken)
                return []
            return _take(pool[OUTSTANDING], step[2], pad=False) + _take(
                pool[ISSUED], step[3], pad=False
            )
        return []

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
                queue = queues.setdefault(line.balance_id, deque())
                kind = line.ledger_transaction.transaction_type
                if kind == "CORRECTION":
                    # A reversal of an incoming line takes back that line's own stock first.
                    taken = _take_back(
                        queue, -line.base_quantity, brought.get(str(line.reverses_line_id))
                    )
                else:
                    taken = _take(queue, -line.base_quantity)
                took[str(line.pk)] = deque(
                    Held(held.layer, held.quantity, held.received_at, held.transferred)
                    for held in taken
                )
                took_values[str(line.pk)] = _value_of(taken)
                if kind == "TRANSFER" or (
                    kind == "CORRECTION" and line.counterpart_location_id is not None
                ):
                    # A queue per pair of locations, so nothing taken is ever overwritten (the
                    # ledger also refuses two lines of one stock group in a posting).
                    moving.setdefault(
                        (line.location_id, line.counterpart_location_id), deque()
                    ).extend(taken)
                elif kind == ASSIGN_OUT and line.property_assignment_id:
                    run(str(line.property_assignment_id), identity(line), str(line.pk), taken)
        for line in batch:
            if line.base_quantity <= 0:
                continue
            queue = queues.setdefault(line.balance_id, deque())
            kind = line.ledger_transaction.transaction_type
            paired = kind == "TRANSFER" or (
                kind == "CORRECTION" and line.counterpart_location_id is not None
            )
            if kind == "CORRECTION" and not paired:
                # A reversal of an outgoing line brings back what that line took, newest first.
                source = took.get(str(line.reverses_line_id), deque())
                taken = []
                remaining = line.base_quantity
                while remaining > 0 and source:
                    last = source[-1]
                    used = min(last.quantity, remaining)
                    taken.append(Held(last.layer, used, last.received_at, True))
                    last.quantity -= used
                    remaining -= used
                    if last.quantity == 0:
                        source.pop()
                for held in reversed(taken):
                    queue.append(held)
                if remaining > 0:
                    queue.append(Held(None, remaining, line.effective_at, True))
                brought[str(line.pk)] = {held.layer.pk for held in taken if held.layer}
                took_values[str(line.pk)] = _value_of(
                    list(taken)
                    + ([Held(None, remaining, line.effective_at, True)] if remaining > 0 else [])
                )
            elif paired or (kind == RETURN_IN and line.property_assignment_id):
                if paired:
                    source = moving.get((line.counterpart_location_id, line.location_id), deque())
                    taken = _take(source, line.base_quantity, pad=False)
                else:
                    # CST-2: a linked return brings back the assignment's own layers.
                    taken = run(str(line.property_assignment_id), identity(line), str(line.pk))
                for held in taken:
                    queue.append(Held(held.layer, held.quantity, held.received_at, True))
                missing = line.base_quantity - sum(held.quantity for held in taken)
                if missing > 0:
                    queue.append(Held(None, missing, line.effective_at, True))
                brought[str(line.pk)] = {held.layer.pk for held in taken if held.layer}
                took_values[str(line.pk)] = _value_of(
                    list(taken)
                    + ([Held(None, missing, line.effective_at, True)] if missing > 0 else [])
                )
            else:
                layer = layers.get(line.pk)
                queue.append(Held(layer, line.base_quantity, line.effective_at))
                brought[str(line.pk)] = {layer.pk} if layer else set()
    # The conversions after an assignment's last line of this identity.
    for assignment_id in list(pending):
        run(assignment_id, identity(lines[0]), None)
    groups = {balance_id: list(queue) for balance_id, queue in queues.items()}
    held_by = {
        assignment_id: {
            name: [entry for entry in pool[name] if entry.quantity > 0] for name in pool
        }
        for assignment_id, pool in pools.items()
    }
    if include_taken:
        return groups, held_by, took_values
    return groups, held_by


def assignment_layers(assignment, cache=None, *, limit=None, budget=None):
    """What a returnable quantity assignment holds (CST-2): ``(outstanding, issued)``, each a
    list of Held, oldest first within each identity, identities in the order it took them."""
    if assignment.quantity is None:
        return [], []
    walk = assignment_walk(assignment.pk)
    outstanding, issued = [], []
    for item_id, variant_id, lot, expiry in walk.identities:
        key = (assignment.organization_id, item_id, variant_id, lot, expiry)
        if cache is not None and key in cache:
            result = cache[key]
        else:
            result = _replay_all(*key, limit=limit, budget=budget)
            if cache is not None:
                cache[key] = result
        pool = result[1].get(str(assignment.pk), {})
        outstanding.extend(pool.get(OUTSTANDING, ()))
        issued.extend(pool.get(ISSUED, ()))
    return outstanding, issued


def held(balance, cache=None, *, limit=None, budget=None):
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
        groups = _replay(*key, limit=limit, budget=budget)
        if cache is not None:
            cache[key] = groups
    return [entry for entry in groups.get(balance.pk, []) if entry.quantity > 0]


def unit_cost(layer):
    """A layer's current cost per base unit, or None when unknown (CST-1, CST-3)."""
    if layer is None:
        return None
    if hasattr(layer, "current_unit_cost"):  # read with the layer, in a replay
        return layer.current_unit_cost
    corrected = CostCorrection.objects.filter(layer=layer).order_by("-sequence").first()
    return corrected.unit_cost if corrected else layer.unit_cost


def line_values(organization_id, lines, *, limit=None, budget=None):
    """The known cost of each line's stock movement, by ledger line id (CST-2/CST-3).

    Incoming layers use their own cost. An outgoing line uses what the FIFO replay took at that
    point, including later cost corrections. A transfer's incoming end carries what its outgoing
    end took, and a linked return carries the assignment's own layers. Unknown cost, and a positive
    transfer end whose paired outgoing end is not in the replay, returns no entry.
    """
    replay = {}
    found = {}
    for line in lines:
        key = (organization_id, line.item_id, line.variant_id, line.lot, line.expiry)
        if key not in replay:
            replay[key] = _replay_all(*key, include_taken=True, limit=limit, budget=budget)[2]
        taken = replay[key].get(str(line.pk))
        if taken is not None:
            found[str(line.pk)] = taken.known if taken.complete else None
            continue
        try:
            layer = line.layer
        except CostLayer.DoesNotExist:
            continue
        cost = unit_cost(layer)
        if cost is not None:
            found[str(line.pk)] = cost * abs(line.base_quantity)
    return found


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


def _value_of(entries):
    value = Value()
    for entry in entries:
        cost = unit_cost(entry.layer)
        if cost is None:
            value.unknown_quantity += entry.quantity
        else:
            value.known += cost * entry.quantity
            value.known_quantity += entry.quantity
    return value


def group_value(balance, cache=None, *, limit=None, budget=None):
    """The value of one stock group from the layers it holds (CST-2, CST-4)."""
    return _value_of(held(balance, cache, limit=limit, budget=budget))


def assignment_value(assignment, cache=None, *, limit=None, budget=None):
    """A returnable quantity assignment's ``(outstanding, issued)`` values (CST-2, CST-4, CST-5).

    The outstanding value is the cost of the layers it still holds accountable: what it took less
    what came back or was issued permanently. The issued value is excluded from outstanding value
    but stays readable in its history. Shown only with financial view at the assignment's source
    location (CST-3, ``may_view_costs``). ``cache`` is this function's own (not ``held``'s).
    """
    outstanding, issued = assignment_layers(assignment, cache, limit=limit, budget=budget)
    return _value_of(outstanding), _value_of(issued)


def valuation(user, *, item_id=None, location_id=None):
    """Stock value at the locations where ``user`` has financial view (CST-3, CST-4, IAZ-5).

    Returns a Value whose ``groups`` lists (balance, Value) for each group with stock.
    """
    from cya.inventory.receiving import Access

    rows = StockBalance.objects.filter(organization_id=user.organization_id, quantity__gt=0)
    if item_id is not None:
        rows = rows.filter(item_id=item_id)
    if location_id is not None:
        rows = rows.filter(location_id=location_id)
    # One read of the user's grants and the locations decides every group.
    access = Access(user)
    rows = rows.filter(
        location_id__in=[pk for pk in access.parents if access.may("financial_view", pk)]
    )
    balances = list(
        rows.select_related("item", "variant", "location").order_by(
            "item__name", "location__name", "expiry", "lot", "id"
        )
    )
    by_identity = {}
    for balance in balances:
        by_identity.setdefault(identity(balance), []).append(balance)
    values = {}
    for part in _histories(user.organization_id, by_identity):
        for key, history in part.items():
            groups = _replay_all(user.organization_id, *key, history=history)[0]
            for balance in by_identity[key]:
                entries = [entry for entry in groups.get(balance.pk, []) if entry.quantity > 0]
                values[balance.pk] = _value_of(entries)
    total = Value()
    for balance in balances:
        total.add(values[balance.pk])
        total.groups.append((balance, values[balance.pk]))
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
    """Whether ``user`` holds ``permission`` at the agency root; the stock page's own check."""
    from cya.inventory.stock import allowed_at_root as at_root

    return at_root(user, permission)
