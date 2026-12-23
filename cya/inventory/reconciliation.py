"""Count reconciliation, adjustments and recounts (SPEC 10.10 CNT-4, DSC-1, 10.7 LED-1; issue
#599).

**Expected quantity.** A current (unreplaced) line of a finished count is expected to have found
the ledger's balance of its stock group (location, item or variant, lot and expiry) at the line's
``counted_at``: the posted ledger lines of that group effective at or before that instant, as the
ledger records them when read (``expected_for``). A movement after the line was counted is not in
it; a backdated posting effective at or before it changes it the next time it is read. A line of a
group that has never existed expects 0; a NOT_FOUND line counted 0. The difference is the counted
quantity less the expected one, in base units.

**Reconciling (``INVENTORY_COUNT_RECONCILE``).** Needs *adjust* and *view stock* at the count's
scope location (IAZ-1, IAZ-2), and *view stock* wherever a current line is: lines are never
reconciled blind (``LINES_NOT_VISIBLE``). Each run is kept (``inventory_count_reconciliation``),
with one result per current line (``inventory_count_line_result``). A non-zero difference opens a
COUNT_DIFFERENCE discrepancy about the line's stock group (DSC-1), unless the line's previous
result had the same difference and its discrepancy is still open (it is kept), or the line has
been adjusted. A changed difference opens a new one and leaves the earlier one open for people to
close: discrepancies are changed only by their own commands.

**Adjusting (``INVENTORY_COUNT_LINE_ADJUST``).** Needs *adjust* and *view stock* at the line's
location and a reason. Posts one COUNT_ADJUSTMENT transaction, effective now, of the line's latest
difference, naming the line (LED-1: a new transaction, never an edit). It is refused when the
ledger at ``counted_at`` has changed since the latest run (``RECONCILIATION_STALE``: reconcile
again), when the line is already adjusted, when a later finished count has counted the same group
(``SUPERSEDED_BY_LATER_COUNT``), when that group was adjusted after the line was counted
(``ADJUSTED_SINCE_COUNTED``: recount instead), when it would take the group below zero
(``WOULD_GO_NEGATIVE``) or take held units (``STOCK_HELD``, MOV-12). A positive adjustment brings
in stock of unknown cost (CST-1); a negative one takes the oldest cost layers first (CST-2), as the
cost replay reads them. It links the line's open COUNT_DIFFERENCE discrepancies and leaves their
status to people (DSC-1).

**Recounting (``INVENTORY_COUNT_LINE_RECOUNT``).** Needs *adjust* and *view stock* at the line's
location and a reason; marks a current line for recount once. Any later line of a finished count
with the same stock group satisfies it, as read (``review``).

Every command holds the agency lock, checks the count's revision (``STALE_REVISION``), moves it by
one and appends its history event (RECONCILED, ADJUSTED, RECOUNT_REQUESTED), with the audit target
INVENTORY_COUNT. Counting itself still never touches the ledger (CNT-2, CNT-3).

**Read-side badges.** ``review`` derives, per current line the viewer may see: the latest result;
*needs review* when the expected quantity read now differs from that result (a backdated posting at
or before ``counted_at``, CNT-4); *conflict* when this line and the nearest other finished count's
line of the same group disagree by more than the ledger moved between them; and the recount
request, pending or done.
"""

import dataclasses

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import discrepancies, holds, ledger
from cya.inventory.counts import current_lines, header_values, may_view, visible_counts
from cya.inventory.models import (
    MAX_RECOUNT_REASON,
    InventoryCount,
    InventoryCountEvent,
    InventoryCountLine,
    InventoryCountLineResult,
    InventoryCountReconciliation,
    InventoryCountRecountRequest,
    InventoryDiscrepancy,
    LedgerLine,
    LedgerTransaction,
    StockBalance,
    StorageLocation,
)
from cya.inventory.receiving import Access, _revision, _run

RECONCILE = "INVENTORY_COUNT_RECONCILE"
ADJUST = "INVENTORY_COUNT_LINE_ADJUST"
RECOUNT = "INVENTORY_COUNT_LINE_RECOUNT"
COMMAND_TYPES = (RECONCILE, ADJUST, RECOUNT)
CLOSED = discrepancies.CLOSED
MAX_SUMMARY = 200


# Access ---------------------------------------------------------------------------------------


def may_review_at(access, location_id):
    """Reconcile, adjust or mark for recount at a location: adjust and view stock there (IAZ-1,
    IAZ-2: reconciling counts is an adjust action; the lines list the location's stock)."""
    return access.may("adjust", location_id) and access.may("view_stock", location_id)


def may_reconcile(access, row):
    """Reconcile a finished count: adjust and view stock at its scope location."""
    return row.status == "FINISHED" and may_review_at(access, row.location_id)


# Reading the ledger ---------------------------------------------------------------------------


def _key(line):
    return ledger.group_key(
        item_id=line.item_id,
        variant_id=line.variant_id,
        location_id=line.location_id,
        lot=line.lot,
        expiry=line.expiry,
    )


def _histories(org_id, lines):
    """{line id: [(effective_at, base quantity)]} of the posted ledger lines of each line's stock
    group, read in one query."""
    keys = {str(line.pk): _key(line) for line in lines}
    balances = dict(
        StockBalance.objects.filter(
            organization_id=org_id, group_key__in=set(keys.values())
        ).values_list("group_key", "pk")
    )
    by_balance = {}
    rows = ledger.posted_lines().filter(
        organization_id=org_id, balance_id__in=list(balances.values())
    )
    for balance_id, effective_at, quantity in rows.values_list(
        "balance_id", "effective_at", "base_quantity"
    ):
        by_balance.setdefault(str(balance_id), []).append((effective_at, quantity))
    return {
        line_id: by_balance.get(str(balances.get(key, "")), []) for line_id, key in keys.items()
    }


def expected_for(org_id, lines, histories=None):
    """{line id: expected base quantity}: each line's stock group's balance at its counted_at, as
    the ledger records it now (CNT-4)."""
    if histories is None:
        histories = _histories(org_id, lines)
    return {
        str(line.pk): sum(
            quantity for at, quantity in histories[str(line.pk)] if at <= line.counted_at
        )
        for line in lines
    }


def latest_results(count_id):
    """{line id: its result in the count's latest run that reconciled it}."""
    found = {}
    for result in (
        InventoryCountLineResult.objects.filter(count_id=count_id)
        .select_related("reconciliation", "discrepancy")
        .order_by("reconciliation__run_number")
    ):
        found[str(result.line_id)] = result
    return found


def _same_group(org_id, line):
    """Current lines of finished counts with the line's stock group, other than the line."""
    return (
        InventoryCountLine.objects.filter(
            organization_id=org_id,
            location_id=line.location_id,
            item_id=line.item_id,
            variant_id=line.variant_id,
            lot=line.lot,
            expiry=line.expiry,
            count__status="FINISHED",
            replaced_by__isnull=True,
        )
        .exclude(pk=line.pk)
        .exclude(count_id=line.count_id)
    )


def _adjusted_since(org_id, line):
    """Whether the line's stock group was adjusted by a count after the line was counted."""
    return LedgerTransaction.objects.filter(
        organization_id=org_id,
        transaction_type="COUNT_ADJUSTMENT",
        recorded_at__gt=line.counted_at,
        count_line__location_id=line.location_id,
        count_line__item_id=line.item_id,
        count_line__variant_id=line.variant_id,
        count_line__lot=line.lot,
        count_line__expiry=line.expiry,
    ).exists()


# Commands -------------------------------------------------------------------------------------


def _locked(org_id, count_id, expected):
    """The finished count under the agency lock, at ``expected``."""
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        InventoryCount.objects.select_for_update()
        .filter(organization_id=org_id, pk=count_id)
        .first()
    )
    if row is None:
        raise CommandRefused("COUNT_NOT_FOUND")
    if row.status != "FINISHED":
        raise CommandRefused("COUNT_NOT_FINISHED")
    if row.revision != expected:
        raise CommandRefused("STALE_REVISION")
    return row


def _current_line(row, line_id):
    line = (
        InventoryCountLine.objects.filter(count=row, pk=line_id)
        .select_related("item", "variant", "location")
        .first()
    )
    if line is None:
        raise CommandRefused("LINE_NOT_FOUND")
    if InventoryCountLine.objects.filter(replaces=line).exists():
        raise CommandRefused("LINE_NOT_CURRENT")
    return line


def _reason(value, missing):
    text = ledger._text(value, limit=MAX_RECOUNT_REASON, reason="INVALID_REASON", multiline=True)
    if not text:
        raise CommandRefused(missing)
    return text


def result_values(result):
    """One result as the history records it (six keys)."""
    return {
        "line_id": str(result.line_id),
        "line_number": result.line.line_number,
        "location_id": str(result.line.location_id),
        "expected_quantity": result.expected_quantity,
        "difference": result.difference,
        "discrepancy_id": str(result.discrepancy_id) if result.discrepancy_id else None,
    }


def _record(receipt, current, row, event_type, audit, *, results=(), line=None):
    """Move the count's revision, then append its event for this command, written last."""
    row.revision += 1
    row.save(update_fields=["revision"])
    values = [result_values(result) for result in sorted(results, key=lambda r: r.line.line_number)]
    previous = InventoryCountEvent.objects.filter(count=row).order_by("-sequence").first()
    InventoryCountEvent.objects.create(
        organization_id=row.organization_id,
        count=row,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot={
            **header_values(row),
            "groups": [],
            "lines": [],
            "results": values,
            "line_id": str(line.pk) if line is not None else None,
        },
        recorded_at=receipt.recorded_at,
    )
    audit.update(header_values(row))
    audit["results"] = values
    audit["line_id"] = str(line.pk) if line is not None else None


def _plan(count_id, apply, audit, prior, body):
    return Plan(
        response_body={"count_id": count_id, **body},
        apply=apply,
        target_type="INVENTORY_COUNT",
        target_id=count_id,
        prior_snapshot={"schema_version": 1, "values": prior},
        new_snapshot={"schema_version": 1, "values": audit},
    )


def _summary(line, difference):
    found = "more" if difference > 0 else "fewer"
    name = (
        line.item.name if line.variant is None else f"{line.item.name} {line.variant.internal_id}"
    )
    text = f"Count found {abs(difference)} {line.item.base_unit} {found} of {name} than expected"
    return text[:MAX_SUMMARY]


def reconcile_count(*, count_id, revision, **context):
    """Reconcile a finished count against the ledger (CNT-4) and open a COUNT_DIFFERENCE
    discrepancy for each new difference (DSC-1)."""
    count_id = canonical_id(count_id)
    org_id = context["organization_id"]
    reconciliation_id = new_id()

    def build(actor):
        expected_revision = _revision(revision)
        row = _locked(org_id, count_id, expected_revision)
        access = Access(actor.user)
        if not may_reconcile(access, row):
            raise CommandDenied(actor)
        lines = current_lines(
            list(
                InventoryCountLine.objects.filter(count=row)
                .select_related("item", "variant", "location")
                .order_by("line_number")
            )
        )
        if any(not access.may("view_stock", line.location_id) for line in lines):
            raise CommandRefused("LINES_NOT_VISIBLE")
        expected = expected_for(org_id, lines)
        previous = latest_results(row.pk)
        adjusted = {
            str(pk)
            for pk in LedgerTransaction.objects.filter(count_line__in=lines).values_list(
                "count_line_id", flat=True
            )
        }
        run = InventoryCountReconciliation.objects.filter(count=row).count() + 1
        planned = []
        for line in lines:
            key = str(line.pk)
            difference = line.counted_quantity - expected[key]
            prior = previous.get(key)
            kept = None
            if (
                difference
                and prior is not None
                and prior.difference == difference
                and prior.discrepancy is not None
                and prior.discrepancy.status not in CLOSED
            ):
                kept = prior.discrepancy
            opens = bool(difference) and kept is None and key not in adjusted
            planned.append((line, expected[key], difference, kept, opens))
        prior_values = header_values(row)
        audit = {}

        def apply(receipt, current):
            reconciliation = InventoryCountReconciliation.objects.create(
                id=reconciliation_id,
                organization_id=org_id,
                count=row,
                run_number=run,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )
            results = []
            for line, expected_quantity, difference, kept, opens in planned:
                discrepancy = kept
                if opens:
                    discrepancy = discrepancies.open_discrepancy(
                        receipt,
                        current,
                        kind="COUNT_DIFFERENCE",
                        location=line.location,
                        summary=_summary(line, difference),
                        item=line.item,
                        variant=line.variant,
                        lot=line.lot,
                        expiry=line.expiry,
                        quantity=abs(difference),
                        source_count_line=line,
                    )
                results.append(
                    InventoryCountLineResult.objects.create(
                        organization_id=org_id,
                        reconciliation=reconciliation,
                        count=row,
                        line=line,
                        expected_quantity=expected_quantity,
                        difference=difference,
                        discrepancy=discrepancy,
                    )
                )
            _record(receipt, current, row, "RECONCILED", audit, results=results)
            audit["run_number"] = run

        return _plan(
            count_id,
            apply,
            audit,
            prior_values,
            {"reconciliation_id": reconciliation_id, "run_number": run},
        )

    return _run(context, RECONCILE, {"count_id": count_id, "revision": revision}, build)


def adjust_line(*, count_id, line_id, revision, reason, **context):
    """Post a COUNT_ADJUSTMENT, effective now, bringing a reconciled line's stock group to what
    it found (CNT-4, LED-1), and link the line's open discrepancies (DSC-1)."""
    count_id = canonical_id(count_id)
    line_id = canonical_id(line_id)
    org_id = context["organization_id"]
    transaction_id = new_id()

    def build(actor):
        expected_revision = _revision(revision)
        why = ledger._text(reason, limit=ledger.MAX_REASON, reason="INVALID_REASON", multiline=True)
        if not why:
            raise CommandRefused("ADJUSTMENT_REASON_REQUIRED")
        row = _locked(org_id, count_id, expected_revision)
        line = _current_line(row, line_id)
        if not may_review_at(Access(actor.user), line.location_id):
            raise CommandDenied(actor)
        if LedgerTransaction.objects.filter(count_line=line).exists():
            raise CommandRefused("LINE_ALREADY_ADJUSTED")
        latest = latest_results(row.pk).get(str(line.pk))
        if latest is None:
            raise CommandRefused("NOT_RECONCILED")
        if expected_for(org_id, [line])[str(line.pk)] != latest.expected_quantity:
            raise CommandRefused("RECONCILIATION_STALE")
        difference = latest.difference
        if difference == 0:
            raise CommandRefused("NO_DIFFERENCE")
        if _same_group(org_id, line).filter(counted_at__gt=line.counted_at).exists():
            raise CommandRefused("SUPERSEDED_BY_LATER_COUNT")
        if _adjusted_since(org_id, line):
            raise CommandRefused("ADJUSTED_SINCE_COUNTED")
        location = StorageLocation.objects.filter(
            organization_id=org_id, pk=line.location_id
        ).first()
        if location is None or location.state != "ACTIVE":
            raise CommandRefused("LOCATION_RETIRED")
        prior_values = header_values(row)
        audit = {}

        def apply(receipt, current):
            recorded = receipt.recorded_at
            key = _key(line)
            balance = (
                StockBalance.objects.select_for_update()
                .filter(organization_id=org_id, group_key=key)
                .first()
            )
            if balance is None:
                if difference < 0:
                    raise CommandRefused("WOULD_GO_NEGATIVE")
                balance = StockBalance.objects.create(
                    organization_id=org_id,
                    item=line.item,
                    variant=line.variant,
                    location_id=line.location_id,
                    lot=line.lot,
                    expiry=line.expiry,
                    group_key=key,
                )
            if balance.quantity + difference < 0:
                raise CommandRefused("WOULD_GO_NEGATIVE")
            if difference < 0:
                held = holds.held_quantities([balance]).get(str(balance.pk), 0)
                if -difference > balance.quantity - held:
                    raise CommandRefused("STOCK_HELD")
            # LED-1: the line first, then the transaction, which seals it and moves the balance.
            LedgerLine.objects.bulk_create(
                [
                    LedgerLine(
                        organization_id=org_id,
                        ledger_transaction_id=transaction_id,
                        line_number=1,
                        balance=balance,
                        item=line.item,
                        variant=line.variant,
                        location_id=line.location_id,
                        lot=line.lot,
                        expiry=line.expiry,
                        base_quantity=difference,
                        quantity=abs(difference),
                        unit=line.item.base_unit,
                        base_per_unit=1,
                        effective_at=recorded,
                    )
                ]
            )
            adjustment = LedgerTransaction.objects.create(
                id=transaction_id,
                organization_id=org_id,
                transaction_type="COUNT_ADJUSTMENT",
                effective_at=recorded,
                recorded_at=recorded,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                reason=why,
                line_count=1,
                count_line=line,
            )
            linked = []
            for discrepancy in (
                InventoryDiscrepancy.objects.select_for_update()
                .filter(organization_id=org_id, source_count_line=line)
                .exclude(status__in=CLOSED)
                .order_by("opened_at", "id")
            ):
                discrepancies.link_adjustment(receipt, current, discrepancy, adjustment)
                linked.append(str(discrepancy.pk))
            _record(receipt, current, row, "ADJUSTED", audit, line=line)
            audit.update(
                {
                    "transaction_id": transaction_id,
                    "difference": difference,
                    "reason": why,
                    "linked_discrepancies": linked,
                }
            )

        return _plan(
            count_id,
            apply,
            audit,
            prior_values,
            {"line_id": line_id, "transaction_id": transaction_id},
        )

    return _run(
        context,
        ADJUST,
        {"count_id": count_id, "line_id": line_id, "revision": revision, "reason": reason},
        build,
    )


def request_recount(*, count_id, line_id, revision, reason, **context):
    """Mark a current line of a finished count for recount, with a reason (CNT-4)."""
    count_id = canonical_id(count_id)
    line_id = canonical_id(line_id)
    org_id = context["organization_id"]
    request_id = new_id()

    def build(actor):
        expected_revision = _revision(revision)
        why = _reason(reason, "RECOUNT_REASON_REQUIRED")
        row = _locked(org_id, count_id, expected_revision)
        line = _current_line(row, line_id)
        if not may_review_at(Access(actor.user), line.location_id):
            raise CommandDenied(actor)
        if InventoryCountRecountRequest.objects.filter(line=line).exists():
            raise CommandRefused("RECOUNT_ALREADY_REQUESTED")
        prior_values = header_values(row)
        audit = {}

        def apply(receipt, current):
            InventoryCountRecountRequest.objects.create(
                id=request_id,
                organization_id=org_id,
                count=row,
                line=line,
                reason=why,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )
            _record(receipt, current, row, "RECOUNT_REQUESTED", audit, line=line)
            audit["reason"] = why

        return _plan(
            count_id, apply, audit, prior_values, {"line_id": line_id, "request_id": request_id}
        )

    return _run(
        context,
        RECOUNT,
        {"count_id": count_id, "line_id": line_id, "revision": revision, "reason": reason},
        build,
    )


# Reading --------------------------------------------------------------------------------------


@dataclasses.dataclass
class Review:
    """What the count page shows about one current line of a finished count."""

    line: object
    result: object = None
    expected_now: int = 0
    needs_review: bool = False
    conflict: bool = False
    adjustment: object = None
    recount: object = None
    recount_done: bool = False
    discrepancies: list = dataclasses.field(default_factory=list)
    adjustable: bool = False
    recountable: bool = False


def _moved(history, start, end):
    """What the ledger moved in a group after ``start``, up to and including ``end``."""
    return sum(quantity for at, quantity in history if start < at <= end)


def review(access, row, lines):
    """{line id: Review} for the current lines of a finished count that the viewer may see
    (IAZ-5); ``lines`` are the count's lines."""
    if row.status != "FINISHED":
        return {}
    shown = [line for line in current_lines(lines) if access.may("view_stock", line.location_id)]
    if not shown:
        return {}
    org_id = row.organization_id
    histories = _histories(org_id, shown)
    expected = expected_for(org_id, shown, histories)
    results = latest_results(row.pk)
    adjustments = {
        str(found.count_line_id): found
        for found in LedgerTransaction.objects.filter(count_line__in=shown)
    }
    requests = {
        str(found.line_id): found
        for found in InventoryCountRecountRequest.objects.filter(line__in=shown).select_related(
            "actor_user"
        )
    }
    found_discrepancies = {}
    for discrepancy in InventoryDiscrepancy.objects.filter(source_count_line__in=shown).order_by(
        "opened_at", "id"
    ):
        found_discrepancies.setdefault(str(discrepancy.source_count_line_id), []).append(
            discrepancy
        )
    reviews = {}
    for line in shown:
        key = str(line.pk)
        item = Review(line=line, expected_now=expected[key])
        item.result = results.get(key)
        item.needs_review = (
            item.result is not None and item.result.expected_quantity != expected[key]
        )
        item.adjustment = adjustments.get(key)
        item.recount = requests.get(key)
        item.discrepancies = found_discrepancies.get(key, [])
        others = list(_same_group(org_id, line).only("counted_quantity", "counted_at"))
        if item.recount is not None:
            item.recount_done = any(other.counted_at > line.counted_at for other in others)
        earlier = max(
            (other for other in others if other.counted_at < line.counted_at),
            key=lambda other: other.counted_at,
            default=None,
        )
        later = min(
            (other for other in others if other.counted_at > line.counted_at),
            key=lambda other: other.counted_at,
            default=None,
        )
        history = histories[key]
        item.conflict = (
            earlier is not None
            and line.counted_quantity - earlier.counted_quantity
            != _moved(history, earlier.counted_at, line.counted_at)
        ) or (
            later is not None
            and later.counted_quantity - line.counted_quantity
            != _moved(history, line.counted_at, later.counted_at)
        )
        may = may_review_at(access, line.location_id)
        item.adjustable = (
            may
            and item.result is not None
            and item.result.difference != 0
            and item.adjustment is None
            and not item.needs_review
            and later is None
            # The same refusal as adjust_line: a later count adjustment of this group wins.
            and not _adjusted_since(org_id, line)
        )
        item.recountable = may and item.recount is None
        reviews[key] = item
    return reviews


def needs_review(row, access):
    """Whether a reconciled count has a visible line whose expected quantity has changed."""
    lines = list(InventoryCountLine.objects.filter(count=row))
    return any(item.needs_review for item in review(access, row, lines).values())


def pending_recount(row, access):
    """Whether a count has a visible recount request that no later count has satisfied."""
    lines = list(InventoryCountLine.objects.filter(count=row))
    return any(
        item.recount is not None and not item.recount_done
        for item in review(access, row, lines).values()
    )


REVIEW_FILTERS = ("unreconciled", "review", "recount")


def filtered_counts(user, shown, *, limit=200):
    """Finished counts ``user`` may see that await reconciliation (``unreconciled``), need review
    after a backdated change (``review``) or have a recount pending (``recount``), newest first.

    Returns (counts, more), like ``counts.visible_counts``.
    """
    rows, more = visible_counts(user, ("FINISHED",), limit=2000)
    access = Access(user)
    reconciled = set(
        InventoryCountReconciliation.objects.filter(count__in=rows).values_list(
            "count_id", flat=True
        )
    )
    if shown == "unreconciled":
        found = [row for row in rows if row.pk not in reconciled]
    elif shown == "review":
        found = [row for row in rows if row.pk in reconciled and needs_review(row, access)]
    else:
        requested = set(
            InventoryCountRecountRequest.objects.filter(count__in=rows).values_list(
                "count_id", flat=True
            )
        )
        found = [row for row in rows if row.pk in requested and pending_recount(row, access)]
    return found[:limit], more or len(found) > limit


__all__ = [
    "COMMAND_TYPES",
    "Review",
    "adjust_line",
    "expected_for",
    "filtered_counts",
    "latest_results",
    "may_reconcile",
    "may_review_at",
    "may_view",
    "reconcile_count",
    "request_recount",
    "review",
]
