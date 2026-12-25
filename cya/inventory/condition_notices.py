"""Alerts for inventory conditions that no command records (SPEC IRP-1, IAZ-5, INVM-5, LCR-4,
PROP-10; issue #602 part B).

Stock falling below a minimum, stock expiring, an audit coming due and a reconciled count whose
expected quantities changed have no event of their own, so an hourly job reads the current state
of each and sends one alert when a condition **begins**:

- ``STOCK_BELOW_MINIMUM``, ``STOCK_ABOVE_MAXIMUM``: per threshold (thresholds.Book);
- ``EXPIRY_WARNING``: per stock group and warning interval, so stock crossing into 30 days and
  later into 7 days gets one alert each; ``STOCK_EXPIRED``: per stock group. Stock in quarantine
  or in transit is left out;
- ``PROPERTY_AUDIT_DUE``, ``PROPERTY_AUDIT_OVERDUE``: per schedule and due date;
- ``COUNT_REVIEW``: per reconciled count, sent as ``inventory.count_awaiting_review``.

``inventory_alert_state`` remembers what is in force. A condition that lasts is not alerted again;
one that ends and begins again is. Each beginning is its own audited worker command, which writes
the state and the notices together, so a repeated or interrupted run neither repeats nor loses
one. An alert that nobody may see, or that everyone switched off, still counts as given, as for
every other inventory event.

After an agency subscribes to Inventory again, the first pass records what is already in force
without alerting (``_baseline``): nothing is sent for the time the module was off (INVM-5).

Each group of conditions is read and written on its own: one that cannot be read keeps its states
and is reported as an error, and the others still run. The job changes no stock, count or audit.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from django.db import DatabaseError
from django.db.models import Exists, F, Max, OuterRef
from django.utils import timezone

from cya.accounts.models import Organization
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.core.models import CommandReceipt
from cya.inventory import notices, property_audits, reconciliation, stock, thresholds
from cya.inventory.counts import current_lines
from cya.inventory.models import (
    InventoryAlertState,
    InventoryCount,
    InventoryCountLine,
    InventoryCountReconciliation,
    LedgerTransaction,
    PropertyAuditSchedule,
    StockBalance,
)
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
SERVICE = "worker.inventory_conditions"
COMMAND = "INVENTORY_CONDITION_ALERT"
MAX_LIMIT = 500

EVENTS = {
    "STOCK_BELOW_MINIMUM": "inventory.stock_below_minimum",
    "STOCK_ABOVE_MAXIMUM": "inventory.stock_above_maximum",
    "EXPIRY_WARNING": "inventory.expiry_warning",
    "STOCK_EXPIRED": "inventory.stock_expired",
    "PROPERTY_AUDIT_DUE": "inventory.property_audit_due",
    "PROPERTY_AUDIT_OVERDUE": "inventory.property_audit_overdue",
    "COUNT_REVIEW": "inventory.count_awaiting_review",
}


@dataclass(frozen=True)
class Condition:
    """One condition in force now."""

    kind: str
    subject_key: str
    location_id: str | None  # where LOCATION_PERMISSION is read; None is the agency root
    payload: dict
    fingerprint: str


@dataclass
class ConditionReport:
    notified: int = 0
    updated: int = 0
    cleared: int = 0
    baselined: int = 0
    waiting: int = 0
    errors: int = 0


def _condition(kind, subject_key, location_id, payload, covers=None):
    return Condition(
        kind,
        subject_key,
        None if location_id is None else str(location_id),
        payload,
        digest(payload if covers is None else covers),
    )


# Reading --------------------------------------------------------------------------------------


def _threshold_conditions(org, today):
    kinds = {
        thresholds.BELOW_MINIMUM: "STOCK_BELOW_MINIMUM",
        thresholds.ABOVE_MAXIMUM: "STOCK_ABOVE_MAXIMUM",
    }
    for state in thresholds.Book(org, today=today).states:
        if state.status in kinds:
            row = state.threshold
            payload = {"threshold_id": str(row.pk), "item_id": str(row.item_id)}
            if row.location_id is not None:
                payload["location_id"] = str(row.location_id)
            yield _condition(kinds[state.status], str(row.pk), row.location_id, payload)


def _expiry_conditions(org, today):
    days = stock.warning_intervals(org.pk)
    rows = StockBalance.objects.filter(
        organization_id=org.pk,
        quantity__gt=0,
        location__kind="ORDINARY",
        expiry__isnull=False,
    ).select_related("item")
    for row in rows.order_by("expiry", "id").iterator():
        payload = {
            "balance_id": str(row.pk),
            "item_id": str(row.item_id),
            "location_id": str(row.location_id),
            "expires_on": row.expiry.isoformat(),
        }
        if stock.is_expired(row.expiry, today):
            yield _condition("STOCK_EXPIRED", str(row.pk), row.location_id, payload)
            continue
        interval = stock.expiry_warning(row.expiry, today, item=row.item, inventory_days=days)
        if interval is not None:
            payload["interval_days"] = interval
            yield _condition("EXPIRY_WARNING", f"{row.pk}:{interval}", row.location_id, payload)


def _audit_conditions(org, today):
    kinds = {"due": "PROPERTY_AUDIT_DUE", "overdue": "PROPERTY_AUDIT_OVERDUE"}
    rows = PropertyAuditSchedule.objects.filter(organization_id=org.pk, active=True)
    for row in rows.order_by("id"):
        kind = kinds.get(property_audits.due_state(row, today))
        if kind is not None:
            due_on = property_audits.next_due(row).isoformat()
            payload = {"schedule_id": str(row.pk), "due_on": due_on}
            yield _condition(kind, f"{row.pk}:{due_on}", row.home_location_id, payload)


def _count_conditions(org, today):
    """Reconciled counts with a line whose expected quantity has changed since (CNT-4).

    Only a transaction recorded after the latest run and effective by the latest line can change
    one, so the other counts are left out in SQL.
    """
    runs = InventoryCountReconciliation.objects.filter(count=OuterRef("pk")).order_by()
    lines = InventoryCountLine.objects.filter(count=OuterRef("pk")).order_by()
    rows = InventoryCount.objects.filter(organization_id=org.pk, status="FINISHED").annotate(
        reconciled_at=runs.values("count").annotate(at=Max("recorded_at")).values("at"),
        last_counted_at=lines.values("count").annotate(at=Max("counted_at")).values("at"),
    )
    backdated = LedgerTransaction.objects.filter(
        organization_id=org.pk,
        recorded_at__gt=OuterRef("reconciled_at"),
        effective_at__lte=OuterRef("last_counted_at"),
    )
    for row in rows.filter(Exists(backdated)).order_by("id"):
        results = reconciliation.latest_results(row.pk)
        current = [
            line
            for line in current_lines(list(InventoryCountLine.objects.filter(count=row)))
            if str(line.pk) in results
        ]
        expected = reconciliation.expected_for(str(org.pk), current)
        changed = sorted(
            line_id
            for line_id, quantity in expected.items()
            if results[line_id].expected_quantity != quantity
        )
        if changed:
            payload = {
                "count_id": str(row.pk),
                "kind": row.kind,
                "location_id": str(row.location_id),
                "review_count": len(changed),
            }
            yield _condition("COUNT_REVIEW", str(row.pk), row.location_id, payload, changed)


@dataclass(frozen=True)
class Group:
    name: str
    kinds: tuple[str, ...]
    read: Callable


GROUPS = (
    Group("THRESHOLDS", ("STOCK_BELOW_MINIMUM", "STOCK_ABOVE_MAXIMUM"), _threshold_conditions),
    Group("AUDITS", ("PROPERTY_AUDIT_DUE", "PROPERTY_AUDIT_OVERDUE"), _audit_conditions),
    Group("COUNTS", ("COUNT_REVIEW",), _count_conditions),
    Group("EXPIRY", ("EXPIRY_WARNING", "STOCK_EXPIRED"), _expiry_conditions),
)


# Writing --------------------------------------------------------------------------------------


def _operation(organization_id, key):
    return str(worker_operation_id(organization_id, SERVICE, COMMAND, key))


def _key(*parts):
    return json.dumps([str(part) for part in parts], separators=(",", ":"))


def _run(organization_id, key, values, prepare):
    """One audited worker command; ``prepare`` returns its apply(receipt)."""
    correlation = str(uuid4())

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=SERVICE, job_key=key)

    def build(actor):
        write = prepare()
        return Plan(
            response_body=values,
            apply=lambda receipt, current: write(receipt),
            target_type="ORGANIZATION",
            target_id=organization_id,
            new_snapshot={"schema_version": 1, "values": values},
        )

    return run_command(
        organization_id=organization_id,
        operation_id=_operation(organization_id, key),
        command_type=COMMAND,
        request_digest=digest(values),
        correlation_id=correlation,
        request_attempt_id=correlation,
        authorize=authorize,
        prepare=build,
    )


def _states(organization_id, kinds):
    rows = InventoryAlertState.objects.filter(organization_id=organization_id, kind__in=kinds)
    return {(row.kind, row.subject_key): row for row in rows}


def _record(organization_id, condition, row, receipt):
    """Put ``condition`` in force in its state row (None: it has none yet)."""
    if row is None:
        row = InventoryAlertState(
            organization_id=organization_id,
            kind=condition.kind,
            subject_key=condition.subject_key,
            state="INACTIVE",
            revision=0,
        )
    if row.state != "ACTIVE":
        row.since = receipt.recorded_at
    row.state = "ACTIVE"
    row.fingerprint = condition.fingerprint
    row.revision += 1
    row.command = receipt
    row.save()


def _begin(organization_id, condition, seen):
    """Record a condition that began, with its notices; or, where it was already in force, only
    what it covers now. ``seen`` is its state row as the pass read it."""
    revision = 0 if seen is None else seen.revision
    begins = seen is None or seen.state != "ACTIVE"
    values = {
        "code": "INVENTORY_CONDITION_BEGAN" if begins else "INVENTORY_CONDITION_CHANGED",
        "condition": condition.kind,
        "subject_key": condition.subject_key,
        "revision": revision + 1,
        "fingerprint": condition.fingerprint,
    }

    def prepare():
        row = (
            InventoryAlertState.objects.select_for_update()
            .filter(
                organization_id=organization_id,
                kind=condition.kind,
                subject_key=condition.subject_key,
            )
            .first()
        )
        if (0 if row is None else row.revision) != revision:
            raise CommandRefused("STALE_REVISION")

        def write(receipt):
            _record(organization_id, condition, row, receipt)
            if begins:
                notices.condition(
                    receipt,
                    event=EVENTS[condition.kind],
                    location_id=condition.location_id,
                    payload=condition.payload,
                )

        return write

    key = _key(condition.kind, condition.subject_key, revision + 1)
    return _run(organization_id, key, values, prepare)


def _clear(organization_id, group, ended):
    """End the conditions no longer in force, in one silent command."""
    covers = sorted([row.kind, row.subject_key, row.revision] for row in ended)
    values = {
        "code": "INVENTORY_CONDITIONS_ENDED",
        "group": group.name,
        "ended": len(ended),
        "fingerprint": digest(covers),
    }

    def prepare():
        rows = InventoryAlertState.objects.filter(
            organization_id=organization_id, pk__in=[row.pk for row in ended]
        )
        held = rows.order_by("pk").select_for_update().values_list("pk", "revision")
        if dict(held) != {row.pk: row.revision for row in ended}:
            raise CommandRefused("STALE_REVISION")

        def write(receipt):
            rows.update(
                state="INACTIVE",
                fingerprint="",
                revision=F("revision") + 1,
                since=receipt.recorded_at,
                command=receipt,
            )

        return write

    return _run(organization_id, _key("ENDED", group.name, values["fingerprint"]), values, prepare)


def _baseline_key(group, resumed_at):
    return _key("RESUMED", group.name, resumed_at.isoformat())


def _baseline(organization_id, group, resumed_at, conditions):
    """Record, without alerting, what is in force when Inventory is subscribed again."""
    values = {
        "code": "INVENTORY_CONDITIONS_BASELINED",
        "group": group.name,
        "resumed_at": resumed_at.isoformat(),
        "recorded": len(conditions),
    }

    def prepare():
        states = _states(organization_id, group.kinds)

        def write(receipt):
            for condition in conditions:
                row = states.get((condition.kind, condition.subject_key))
                _record(organization_id, condition, row, receipt)

        return write

    return _run(organization_id, _baseline_key(group, resumed_at), values, prepare)


def _pass(org, group, today, limit, resumed_at, report):
    organization_id = str(org.pk)
    current = {(found.kind, found.subject_key): found for found in group.read(org, today)}
    states = _states(organization_id, group.kinds)
    ended = [row for key, row in states.items() if row.state == "ACTIVE" and key not in current]
    if ended:
        _clear(organization_id, group, ended)
        report.cleared += len(ended)
    pending = [
        (condition, states.get(key))
        for key, condition in current.items()
        if key not in states
        or states[key].state != "ACTIVE"
        or states[key].fingerprint != condition.fingerprint
    ]
    if (
        resumed_at is not None
        and not CommandReceipt.objects.filter(
            organization_id=organization_id,
            operation_id=_operation(organization_id, _baseline_key(group, resumed_at)),
        ).exists()
    ):
        _baseline(organization_id, group, resumed_at, [condition for condition, _row in pending])
        report.baselined += len(pending)
        return
    for condition, row in pending:
        begins = row is None or row.state != "ACTIVE"
        if begins and report.notified >= limit:
            report.waiting += 1
            continue
        try:
            _begin(organization_id, condition, row)
        except (CommandRefused, DatabaseError):
            # One condition's failure never blocks the others; it is still due next time.
            logger.error("inventory condition alert unavailable for one %s", condition.kind)
            report.errors += 1
            continue
        if begins:
            report.notified += 1
        else:
            report.updated += 1


def notify_conditions(organization_id, *, now=None, limit=50, resumed_at=None):
    """One pass: at most ``limit`` new alerts; the rest wait for the next pass."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be an integer from 1 to {MAX_LIMIT}")
    org = Organization.objects.get(pk=organization_id)
    today = stock.agency_today(org, now or timezone.now())
    report = ConditionReport()
    for group in GROUPS:
        try:
            _pass(org, group, today, limit, resumed_at, report)
        except (thresholds.ThresholdReadError, CommandRefused, DatabaseError) as error:
            logger.error(
                "inventory conditions unavailable for %s (%s)", group.name, type(error).__name__
            )
            report.errors += 1
    return report
