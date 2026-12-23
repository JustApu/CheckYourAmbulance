"""Guided ledger corrections (SPEC 10.9 LCR-1 to LCR-4, 10.8 MOV-12, 10.10 DSC-1; issue #596).

A posted transaction is never edited or deleted (LED-1). A user with *adjust* at every location it
touches corrects it with one ``INVENTORY_CORRECT`` command:

- a **reversal**, one CORRECTION transaction that names the corrected transaction (``corrects``)
  and takes back all or part of chosen lines, each CORRECTION line naming the line it takes back
  (``reverses_line``) in the same stock group with the opposite sign. A one-stage transfer's legs
  are taken back as a pair, at the same quantity. What a line's reversals take back never exceeds
  it, so an overlarge reversal is undone by correcting the CORRECTION, never by an unlinked
  movement;
- optionally a **replacement**, a transaction of the corrected one's type that names it too and is
  posted through the ledger with that type's own rules (a CORRECTION is not replaced).

Both are effective at the corrected transaction's effective instant (LCR-1), so a correction is a
backdated posting: when that instant is earlier than the agency's backdating window allows before
the correction's recorded instant, it needs *backdate beyond window* at every location it touches
too (LCR-3, #597; cya.inventory.backdating), judged once, against its recorded instant. It always needs a reason, which is the reason LCR-3 asks for. A correction that would take a stock group
below zero at that instant or any later one, or below what is held in it now, is refused
(``WOULD_GO_NEGATIVE``, ``STOCK_HELD``) and writes nothing (LCR-2); the page then offers to record
the reversal for reconciliation instead: ``record_reversal_impossible`` opens a
REVERSAL_IMPOSSIBLE discrepancy and changes no stock (DSC-1).

Two-stage transfer legs, transit shortfalls and property issues and returns are corrected by their
own workflows, never here (SPEC 18.6.0, OQ-111): ``workflow`` names which, and the command refuses
them (``NOT_CORRECTABLE``). A count adjustment (CNT-4, #599) is answered by a recount instead.

**Holds (MOV-12).** Taking a disposition back gives the held units it disposed back to their
quantity holds, held units first (cya.inventory.holds.plan_restorations), unless a hold has been
released since; its units then return unheld and the response lists the hold under
``not_restored``. Taking that correction back again removes those restored units from their holds
(``not_unrestored`` for a hold released in between). A further correction restores again against
the original disposal.

**Costs (CST-2).** A reversal stores no cost layer: taking back an incoming line takes that line's
own layer, and taking back an outgoing line brings back what it took (cya.inventory.costs). A
replacement's incoming lines get their own layers as any posting's do. Changing only a cost is a
cost correction (cya.inventory.costs.correct_cost), not this command.
"""

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import backdating, discrepancies, holds, ledger
from cya.inventory.commands import authorizer
from cya.inventory.models import LedgerLine, LedgerTransaction, StockBalance, StorageLocation

COMMAND = "INVENTORY_CORRECT"
RECONCILE = "INVENTORY_CORRECTION_RECONCILE"
CORRECTABLE_TYPES = frozenset(
    {"RECEIPT", "OPENING_BALANCE", "RETURN", "WITHDRAWAL", "TRANSFER", "DISPOSITION", "CORRECTION"}
)
# Stock coming in: a replacement of these posts first, so taking the original back never takes
# the group below zero on the way to the corrected result.
INCOMING_TYPES = frozenset({"RECEIPT", "OPENING_BALANCE", "RETURN"})
TWO_STAGE_COMMANDS = frozenset(
    {"INVENTORY_TRANSFER_DISPATCH", "INVENTORY_TRANSFER_RECEIVE", "INVENTORY_TRANSFER_CLOSE"}
)
MAX_REASON = ledger.MAX_REASON
MAX_SUMMARY = 200
REVERSAL_FIELDS = frozenset({"line_id", "quantity"})
REPLACEMENT_FIELDS = frozenset({"lines", "destination", "destination_text"})


# Reading --------------------------------------------------------------------------------------


def workflow(transaction):
    """Why a transaction is corrected elsewhere (SPEC 18.6.0), or None when this command may.

    ``TWO_STAGE_TRANSFER``: a dispatch, receipt or close-short of a two-stage transfer (its close
    or its return); ``PROPERTY``: a property issue or return (the assignment's return or
    incident).
    """
    kind = transaction.transaction_type
    if kind in ("PROPERTY_ASSIGN", "PROPERTY_RETURN"):
        return "PROPERTY"
    if kind == "COUNT_ADJUSTMENT":
        # CNT-4 (#599): a count adjustment is answered by a recount, never corrected here.
        return "COUNT"
    if kind == "TRANSIT_SHORTFALL" or transaction.command.command_type in TWO_STAGE_COMMANDS:
        return "TWO_STAGE_TRANSFER"
    if kind not in CORRECTABLE_TYPES:
        return "UNKNOWN"
    return None


def correction_count(transaction):
    """How many corrections the transaction has had: the revision a correction names."""
    return LedgerTransaction.objects.filter(
        corrects_id=transaction.pk, transaction_type="CORRECTION"
    ).count()


def reversed_quantities(lines):
    """{line id: base units its posted reversals have taken back}, always as a positive number."""
    found = {str(line.pk): 0 for line in lines}
    rows = ledger.posted_lines().filter(reverses_line_id__in=list(found))
    for line_id, quantity in rows.values_list("reverses_line_id", "base_quantity"):
        found[str(line_id)] += abs(quantity)
    return found


def _pair_of(line, lines):
    """A transfer leg's other leg in the same transaction, or None for a line with no other end."""
    if line.counterpart_location_id is None:
        return None
    for other in lines:
        if (
            other.pk != line.pk
            and other.location_id == line.counterpart_location_id
            and other.counterpart_location_id == line.location_id
            and other.base_quantity == -line.base_quantity
            and other.item_id == line.item_id
            and other.variant_id == line.variant_id
            and other.lot == line.lot
            and other.expiry == line.expiry
        ):
            return other
    return None


def _root(line):
    """The line a chain of reversals starts from: the first line that reverses nothing."""
    seen = set()
    while line.reverses_line_id is not None and line.pk not in seen:
        seen.add(line.pk)
        line = LedgerLine.objects.select_related("ledger_transaction").get(pk=line.reverses_line_id)
    return line


# Values ---------------------------------------------------------------------------------------


def _required_id(value, reason):
    try:
        return canonical_id(value)
    except (TypeError, ValueError):
        raise CommandRefused(reason) from None


def _reason(value):
    if not isinstance(value, str) or len(value) > MAX_REASON:
        raise CommandRefused("INVALID_REASON")
    value = value.strip()
    if not value:
        raise CommandRefused("CORRECTION_REASON_REQUIRED")
    return value


def _quantity(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CommandRefused("INVALID_QUANTITY")
    return value


def _reversals(values):
    if not isinstance(values, list | tuple) or not values:
        raise CommandRefused("REVERSAL_REQUIRED")
    if len(values) > ledger.MAX_LINES:
        raise CommandRefused("INVALID_REVERSALS")
    cleaned = {}
    for value in values:
        if not isinstance(value, dict) or set(value) != REVERSAL_FIELDS:
            raise CommandRefused("INVALID_REVERSALS")
        line_id = _required_id(value["line_id"], "LINE_NOT_FOUND")
        if line_id in cleaned:
            raise CommandRefused("DUPLICATE_LINE")
        cleaned[line_id] = _quantity(value["quantity"])
    return cleaned


def _replacement(value):
    if value is None:
        return None
    if not isinstance(value, dict) or not set(value) <= REPLACEMENT_FIELDS or "lines" not in value:
        raise CommandRefused("INVALID_REPLACEMENT")
    return {
        "lines": value["lines"],
        "destination": value.get("destination"),
        "destination_text": value.get("destination_text") or "",
    }


# Authorization --------------------------------------------------------------------------------


def _require(actor, org_id, location_ids):
    """LCR-1: adjust at every location; LCR-3's override is checked when the correction is applied."""
    for location_id in sorted(location_ids):
        if not ledger._decide(actor, org_id, "adjust", location_id):
            raise CommandDenied(actor)


def _replacement_locations(lines):
    found = set()
    for line in lines if isinstance(lines, list | tuple) else ():
        if not isinstance(line, dict):
            continue
        for field in ("location_id", "destination_location_id"):
            try:
                if line.get(field) is not None:
                    found.add(canonical_id(line[field]))
            except (TypeError, ValueError):
                raise CommandRefused("LOCATION_NOT_FOUND") from None
    return found


# The command ----------------------------------------------------------------------------------


def _chosen(original, requested):
    """The original's lines to take back, with quantities: [(line, quantity)] in line order."""
    lines = list(
        LedgerLine.objects.filter(ledger_transaction_id=original.pk)
        .select_related("item", "ledger_transaction", "ledger_transaction__command")
        .order_by("line_number")
    )
    by_id = {str(line.pk): line for line in lines}
    taken = reversed_quantities(lines)
    chosen = []
    for line_id, quantity in requested.items():
        line = by_id.get(line_id)
        if line is None:
            raise CommandRefused("LINE_NOT_FOUND")
        if quantity > abs(line.base_quantity) - taken[line_id]:
            raise CommandRefused("EXCEEDS_REMAINING")
        pair = _pair_of(line, lines)
        if line.counterpart_location_id is not None and (
            pair is None or requested.get(str(pair.pk)) != quantity
        ):
            # A transfer leg is taken back only with its pair, at the same quantity (MOV-7).
            raise CommandRefused("TRANSFER_LEGS_UNPAIRED")
        chosen.append((line, quantity))
    chosen.sort(key=lambda entry: entry[0].line_number)
    return chosen


def _hold_plans(chosen):
    """The hold restorations and unrestorations taking these lines back writes (MOV-12)."""
    restorations, unrestorations = [], []
    not_restored, not_unrestored = set(), set()
    for line, quantity in chosen:
        if line.base_quantity < 0:
            # Stock comes back: held units first, if the chain starts at a disposition.
            root = _root(line)
            if root.ledger_transaction.transaction_type == "DISPOSITION":
                plan, released = holds.plan_restorations(
                    line.balance_id, root.ledger_transaction.command_id, quantity
                )
                restorations.extend(plan)
                not_restored.update(released)
        elif line.ledger_transaction.transaction_type == "CORRECTION":
            # Stock a correction brought back goes again: its restored held units first.
            plan, released = holds.plan_unrestorations(
                line.balance_id, line.ledger_transaction.command_id, quantity
            )
            unrestorations.extend(plan)
            not_unrestored.update(released)
    return restorations, unrestorations, sorted(not_restored), sorted(not_unrestored)


def _post_reversal(receipt, current, org_id, correction_id, original, chosen, why, unrestorations):
    """Write the CORRECTION: lock its groups in key order, check them (LCR-2), then its lines and
    the transaction, which seals them and moves the balances (LED-1, LED-4)."""
    instant = original.effective_at
    recorded = receipt.recorded_at
    movements = []
    for line, quantity in chosen:
        movements.append({"line": line, "delta": quantity if line.base_quantity < 0 else -quantity})
    balances = {
        row.pk: row
        for row in StockBalance.objects.select_for_update()
        .filter(organization_id=org_id, pk__in={entry["line"].balance_id for entry in movements})
        .order_by("group_key")
    }
    states = {
        row.pk: row.state
        for row in StorageLocation.objects.filter(
            organization_id=org_id, pk__in={entry["line"].location_id for entry in movements}
        )
    }
    held = holds.held_quantities(balances.values())
    unheld_by_balance = {}
    for source, amount in unrestorations:
        key = str(source.hold.balance_id)
        unheld_by_balance[key] = unheld_by_balance.get(key, 0) + amount
    for movement in movements:
        balance = balances[movement["line"].balance_id]
        movement["balance"] = balance
        delta = movement["delta"]
        if delta > 0 and states.get(movement["line"].location_id) != "ACTIVE":
            raise CommandRefused("LOCATION_RETIRED")
        if balance.quantity + delta < 0:
            raise CommandRefused("WOULD_GO_NEGATIVE")
        if delta < 0:
            # MOV-12: a reversal takes only unheld stock, after the restored units it removes from
            # their holds.
            unheld = balance.quantity - held.get(str(balance.pk), 0)
            if -delta > unheld + unheld_by_balance.get(str(balance.pk), 0):
                raise CommandRefused("STOCK_HELD")
        if instant < recorded:
            try:
                ledger._never_negative(movement, instant, recorded, correction_id)
            except CommandRefused as error:
                if error.reason_code == "INSUFFICIENT_STOCK":
                    raise CommandRefused("WOULD_GO_NEGATIVE") from None
                raise
    LedgerLine.objects.bulk_create(
        LedgerLine(
            organization_id=org_id,
            ledger_transaction_id=correction_id,
            line_number=number,
            balance=movement["balance"],
            item_id=movement["line"].item_id,
            variant_id=movement["line"].variant_id,
            location_id=movement["line"].location_id,
            counterpart_location_id=movement["line"].counterpart_location_id,
            lot=movement["line"].lot,
            expiry=movement["line"].expiry,
            base_quantity=movement["delta"],
            quantity=abs(movement["delta"]),
            unit=movement["line"].item.base_unit,
            base_per_unit=1,
            effective_at=instant,
            reverses_line=movement["line"],
        )
        for number, movement in enumerate(movements, start=1)
    )
    LedgerTransaction.objects.create(
        id=correction_id,
        organization_id=org_id,
        transaction_type="CORRECTION",
        effective_at=instant,
        recorded_at=recorded,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        reason=why,
        line_count=len(movements),
        corrects=original,
    )


def correct_transaction(
    *, transaction_id, revision, reversals, reason, replacement=None, **context
):
    """Correct one posted transaction (LCR-1): take back ``reversals`` and optionally post a
    ``replacement``, at its effective instant, with a ``reason``; refused whole, or applied whole.

    ``reversals`` are ``{"line_id", "quantity"}`` in base units, at most what each line has left
    to take back; a transfer leg is listed with its pair. ``replacement`` is ``{"lines",
    "destination", "destination_text"}`` as ``cya.inventory.ledger.post_transaction`` takes them,
    for the corrected transaction's type. ``revision`` is the number of corrections the user saw
    (``correction_count(transaction)``).
    """
    org_id = context["organization_id"]
    original_id = _required_id(transaction_id, "TRANSACTION_NOT_FOUND")
    correction_id = new_id()
    replacement_id = new_id() if replacement is not None else None
    request = {
        "transaction_id": original_id,
        "revision": revision,
        "reversals": reversals,
        "replacement": replacement,
        "reason": reason,
    }

    def build(actor):
        why = _reason(reason)
        requested = _reversals(reversals)
        wanted = _replacement(replacement)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise CommandRefused("INVALID_REVISION")
        # Locking the corrected transaction serializes its corrections: the second sees the
        # first's CORRECTION and a stale revision.
        original = (
            LedgerTransaction.objects.select_for_update()
            .filter(organization_id=org_id, pk=original_id)
            .select_related("command")
            .first()
        )
        if original is None:
            raise CommandRefused("TRANSACTION_NOT_FOUND")
        if workflow(original) is not None:
            raise CommandRefused("NOT_CORRECTABLE")
        if original.transaction_type == "CORRECTION" and wanted is not None:
            raise CommandRefused("REPLACEMENT_NOT_ALLOWED")
        if correction_count(original) != revision:
            raise CommandRefused("STALE_REVISION")
        chosen = _chosen(original, requested)
        locations = set()
        for line, _quantity in chosen:
            locations.add(str(line.location_id))
            if line.counterpart_location_id is not None:
                locations.add(str(line.counterpart_location_id))
        if wanted is not None:
            locations |= _replacement_locations(wanted["lines"])
        _require(actor, org_id, locations)
        restorations, unrestorations, not_restored, not_unrestored = _hold_plans(chosen)
        disposed = []
        post_replacement = None
        if wanted is not None:
            post_replacement = ledger.prepare_posting(
                actor,
                org_id,
                replacement_id,
                transaction_type=original.transaction_type,
                lines=wanted["lines"],
                effective_at=original.effective_at,
                destination=wanted["destination"],
                destination_text=wanted["destination_text"],
                reason=why,
                hold_disposals=disposed,
                corrects_id=original.pk,
            )
        values = {
            "corrects": str(original.pk),
            "transaction_type": original.transaction_type,
            "effective_at": original.effective_at.isoformat(),
            "reversals": [
                {"line_id": str(line.pk), "quantity": quantity} for line, quantity in chosen
            ],
            "replacement_id": replacement_id,
            "not_restored": not_restored,
            "not_unrestored": not_unrestored,
            "reason": why,
            # LCR-3 (#597): set by apply, at the correction's recorded instant.
            "window_hours": 0,
            "beyond_window": False,
        }

        def apply(receipt, current):
            # LCR-1, LED-2: the correction is effective at the corrected instant, which must not
            # be after its own recorded instant. A clock that went back can record it earlier;
            # it is refused here, before any replacement, reversal or hold is written.
            if original.effective_at > receipt.recorded_at:
                raise CommandRefused("EFFECTIVE_AT_IN_FUTURE")
            # LCR-3 (#597): the revision in force at the recorded instant decides, judged only
            # then (see ledger.prepare_posting).
            window = backdating.window_hours(org_id, receipt.recorded_at)
            beyond_window = backdating.beyond(original.effective_at, receipt.recorded_at, window)
            values["window_hours"] = window
            values["beyond_window"] = beyond_window
            if beyond_window:
                ledger.require_beyond_window(current, org_id, locations)
            replace_first = (
                post_replacement is not None and original.transaction_type in INCOMING_TYPES
            )
            if replace_first:
                post_replacement(receipt, current)
            _post_reversal(
                receipt, current, org_id, correction_id, original, chosen, why, unrestorations
            )
            values["holds"] = holds.write_restorations(
                receipt, current, correction_id, restorations, unrestorations
            )
            if post_replacement is not None and not replace_first:
                post_replacement(receipt, current)
            values["consumed_holds"] = disposed

        return Plan(
            response_body={
                "transaction_id": str(original.pk),
                "correction_id": correction_id,
                "replacement_id": replacement_id,
                "not_restored": not_restored,
                "not_unrestored": not_unrestored,
            },
            apply=apply,
            target_type="LEDGER_CORRECTION",
            target_id=correction_id,
            new_snapshot={"schema_version": 1, "values": values},
        )

    canonical_id(context["actor_id"])
    return run_command(
        organization_id=org_id,
        operation_id=context["operation_id"],
        command_type=COMMAND,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(org_id, context["actor_id"]),
        prepare=build,
    )


def record_reversal_impossible(*, transaction_id, line_id, quantity, reason, **context):
    """Record a reversal that cannot be posted for reconciliation (LCR-2, DSC-1).

    It opens a REVERSAL_IMPOSSIBLE discrepancy at the line's location for ``quantity`` base units
    of its stock, naming the transaction and the reason, and changes no stock. It needs adjust at
    that location; the discrepancy is then worked like any other, and a later correction can be
    linked to it.
    """
    org_id = context["organization_id"]
    original_id = _required_id(transaction_id, "TRANSACTION_NOT_FOUND")
    line_id = _required_id(line_id, "LINE_NOT_FOUND")
    request = {
        "transaction_id": original_id,
        "line_id": line_id,
        "quantity": quantity,
        "reason": reason,
    }

    def build(actor):
        why = _reason(reason)
        amount = _quantity(quantity)
        line = (
            LedgerLine.objects.filter(
                organization_id=org_id,
                pk=line_id,
                ledger_transaction_id=original_id,
                ledger_transaction__recorded_at__isnull=False,
            )
            .select_related(
                "ledger_transaction", "ledger_transaction__command", "location", "item", "variant"
            )
            .first()
        )
        if line is None:
            raise CommandRefused("LINE_NOT_FOUND")
        original = line.ledger_transaction
        if workflow(original) is not None:
            raise CommandRefused("NOT_CORRECTABLE")
        if amount > abs(line.base_quantity) - reversed_quantities([line])[str(line.pk)]:
            raise CommandRefused("EXCEEDS_REMAINING")
        if not ledger._decide(actor, org_id, "adjust", str(line.location_id)):
            raise CommandDenied(actor)
        summary = f"Reversal of transaction {original.pk} not posted: {why}"
        summary = " ".join(summary.split())
        if len(summary) > MAX_SUMMARY:
            summary = summary[: MAX_SUMMARY - 1].rstrip() + "…"
        opened = {}

        def apply(receipt, current):
            row = discrepancies.open_discrepancy(
                receipt,
                current,
                kind="REVERSAL_IMPOSSIBLE",
                location=line.location,
                summary=summary,
                item=line.item,
                variant=line.variant,
                lot=line.lot,
                expiry=line.expiry,
                quantity=amount,
            )
            opened["discrepancy_id"] = str(row.pk)

        return Plan(
            response_body={"transaction_id": str(original.pk), "line_id": str(line.pk)},
            apply=apply,
            target_type="LEDGER_TRANSACTION",
            target_id=str(original.pk),
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "reversal_impossible": True,
                    "line_id": str(line.pk),
                    "quantity": amount,
                    "reason": why,
                    "discrepancy": opened,
                },
            },
        )

    canonical_id(context["actor_id"])
    return run_command(
        organization_id=org_id,
        operation_id=context["operation_id"],
        command_type=RECONCILE,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(org_id, context["actor_id"]),
        prepare=build,
    )
