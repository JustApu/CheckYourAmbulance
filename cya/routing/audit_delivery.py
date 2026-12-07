"""Copying routing audit events into each agency's own audit log (SPEC 9.0.0 TEN-9; issue #368).

record_change queues an outbox row for every routing audit event that affects an agency. Here
those rows are delivered: each is written into the agency's audit_event table as the row
cya.routing.audit.agency_audit_row builds, whose id is the routing event's id, so a retry finds the
row it wrote and writes nothing twice (§17.7 item 2). The routing_audit_delivery row is added only
after the agency transaction has committed. An existing agency row is compared with the expected
one, never trusted: a difference is a mismatch, which is reported and not recorded as delivered.

deliver() is the recurring job. One run at a time (a MariaDB named lock); another run exits at
once. It treats each agency the way for_agencies treats a wrapped job: it takes the agency's lock
without waiting, reads the fence under it, and skips an agency that is busy, fenced or behind on
its migrations, or whose database cannot be reached. Its rows stay pending for the next run. The
routing change itself has already taken effect, because it is read from the routing database.
A row recorded undeliverable (its agency's database was dropped first; TEN-14, issue #335) is
neither pending nor overdue.

reconcile() rewrites an agency's log after a restore. Every outbox row of the agency, delivered or
not, is written or compared, oldest first. It runs only while an operator holds the agency's fence
(MANUAL, which agency_maintenance --restore-done hands over), never under a restore's fence.
"""

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import DEFAULT_DB_ALIAS, connections, transaction
from django.db.models import Max, Min
from django.utils import timezone

from cya.core.models import AuditEvent
from cya.routing.audit import agency_audit_row
from cya.routing.context import ROUTING_ALIAS, use_agency
from cya.routing.models import Agency, RoutingAuditDelivery, RoutingAuditOutbox
from cya.routing.schema import (
    FENCE_MANUAL,
    AgencyBusy,
    SchemaBehind,
    agency_lock,
    drop_begun,
    fence_holder,
    fence_of,
    lock_name,
    recorded_migrations,
    require_current_schema,
    schema_behind,
)

# How long reconcile waits for the agency's lock (a wrapped job or migration may hold it).
RECONCILE_LOCK_TIMEOUT = 900


class DeliveryBusy(RuntimeError):
    """Another delivery run holds the job's lock."""


class NotReconcilable(RuntimeError):
    """Reconciliation needs an operator's fence on the agency and a current schema record."""


class Mismatch(RuntimeError):
    """The agency already holds a row with the event's id, but not the row the event builds."""


@dataclass
class Delivery:
    """What one run did: counts of rows, and agencies by what kept their rows pending."""

    delivered: int = 0  # written into the agency now, and recorded as delivered
    present: int = 0  # already in the agency and matching; recorded as delivered now
    mismatched: list = field(default_factory=list)  # (agency id, event id)
    skipped: dict = field(default_factory=dict)  # agency id -> busy | fenced | behind | <error>
    overdue: dict = field(default_factory=dict)  # agency id -> oldest pending row's age (minutes)


@dataclass
class Reconciliation:
    present: int = 0  # delivered before, and the agency still holds the matching row
    rewritten: int = 0  # delivered before, but missing from the restored agency: written again
    delivered: int = 0  # pending until now: written or found, and recorded as delivered
    mismatched: list = field(default_factory=list)  # event ids


def _write_agency_row(event):
    """In the selected agency, insert the event's row, or compare the row already there.

    Returns True if it was written now, False if a matching row was there. Raises Mismatch, having
    written nothing, if a row with the event's id differs from the one the event builds. The agency
    transaction has committed when this returns.
    """
    expected = agency_audit_row(event)
    with transaction.atomic(using=DEFAULT_DB_ALIAS):
        existing = AuditEvent.objects.filter(pk=expected["id"]).values(*expected).first()
        if existing is None:
            AuditEvent(**expected).save(force_insert=True)
            return True
    if existing != expected:
        raise Mismatch("the agency's audit row differs from the routing event")
    return False


def _record_delivery(outbox, now):
    """Record the outbox row as delivered (after the agency commit); once only."""
    with transaction.atomic(using=ROUTING_ALIAS):
        if not RoutingAuditDelivery.objects.using(ROUTING_ALIAS).filter(outbox=outbox).exists():
            RoutingAuditDelivery(outbox=outbox, delivered_at=now).save(using=ROUTING_ALIAS)


@contextmanager
def _job_lock():
    name = lock_name("routing-audit")
    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, 0)", [name])
        (got,) = cursor.fetchone()
    if got != 1:
        raise DeliveryBusy("another delivery run is in progress")
    try:
        yield
    finally:
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [name])


def pending(agency_id, limit):
    """The agency's undelivered outbox rows with their events, oldest first, at most limit."""
    rows = (
        RoutingAuditOutbox.objects.using(ROUTING_ALIAS)
        .filter(agency_id=agency_id, delivery__isnull=True, undeliverable__isnull=True)
        .select_related("event")
        .order_by("created_at", "id")
    )
    return list(rows[:limit])


def agencies_with_pending():
    """[(agency id, database name)] of agencies with undelivered rows, least recently served first.

    "Served" is the agency's latest delivery record; an agency never delivered to comes first, and
    ties go to the oldest pending row. So agencies take turns: one served in a run moves behind
    those that were not, however old its remaining backlog (Codex, PR #407).
    """
    pending_agencies = list(
        RoutingAuditOutbox.objects.using(ROUTING_ALIAS)
        .filter(delivery__isnull=True, undeliverable__isnull=True)
        .values("agency_id", "agency__database_name")
        .annotate(oldest=Min("created_at"), tie_id=Min("id"))
    )
    served = dict(
        RoutingAuditDelivery.objects.using(ROUTING_ALIAS)
        .filter(outbox__agency_id__in=[row["agency_id"] for row in pending_agencies])
        .values("outbox__agency_id")
        .annotate(last=Max("delivered_at"))
        .values_list("outbox__agency_id", "last")
    )

    def turn(row):
        last = served.get(row["agency_id"])
        # Min(id) breaks ties between agencies; it need not belong to the oldest pending row.
        return (last is not None, last or 0, row["oldest"], row["tie_id"])

    return [
        (row["agency_id"], row["agency__database_name"])
        for row in sorted(pending_agencies, key=turn)
    ]


def overdue(minutes, now=None):
    """{agency id: age in whole minutes of its oldest pending row} for rows older than minutes."""
    now = now or timezone.now()
    oldest = (
        RoutingAuditOutbox.objects.using(ROUTING_ALIAS)
        .filter(
            delivery__isnull=True,
            undeliverable__isnull=True,
            created_at__lt=now - timedelta(minutes=minutes),
        )
        .values("agency_id")
        .annotate(oldest=Min("created_at"))
        .order_by("agency_id")
    )
    return {row["agency_id"]: int((now - row["oldest"]).total_seconds() // 60) for row in oldest}


def deliver(*, limit, alert_minutes, now=None):
    """Attempt up to limit pending rows; returns a Delivery. Raises DeliveryBusy.

    Agency by agency, least recently served first (agencies_with_pending), and each agency's rows
    oldest first. Only the rows of an agency that is available count against limit, so an agency
    that is busy, fenced, behind or unreachable never keeps the others waiting. No agency takes
    more than an equal share of limit (at least one row), so one with a steady backlog cannot
    either; when there are more agencies than the limit allows, those left out come first in the
    next run (Codex, PR #407).
    """
    result = Delivery()
    with _job_lock():
        agencies = agencies_with_pending()
        share = max(1, limit // max(1, len(agencies)))
        remaining = limit
        for agency_id, database_name in agencies:
            if remaining <= 0:
                break
            try:
                with agency_lock(agency_id, 0):
                    # Selected before its drop began, the agency is skipped (TEN-14).
                    if drop_begun(agency_id):
                        result.skipped[agency_id] = "dropping"
                        continue
                    # Read under the lock, as a wrapped job does: a migration may have raised it.
                    maintenance, generation = fence_of(agency_id)
                    if maintenance:
                        result.skipped[agency_id] = "fenced"
                        continue
                    with use_agency(agency_id, database_name):
                        require_current_schema(agency_id, maintenance, generation)
                        for outbox in pending(agency_id, min(share, remaining)):
                            # Counted once its agency write was attempted: an agency that turns
                            # out to be unreachable at its first write uses none of the limit.
                            try:
                                written = _write_agency_row(outbox.event)
                            except Mismatch:
                                remaining -= 1
                                result.mismatched.append((agency_id, outbox.event_id))
                                continue
                            remaining -= 1
                            _record_delivery(outbox, timezone.now())
                            if written:
                                result.delivered += 1
                            else:
                                result.present += 1
            except AgencyBusy:
                result.skipped[agency_id] = "busy"
            except SchemaBehind:
                result.skipped[agency_id] = "behind"
            except Exception as error:  # the agency is unavailable; the others still deliver
                result.skipped[agency_id] = type(error).__name__
    result.overdue = overdue(alert_minutes, now)
    return result


def pending_summary(alert_minutes, now=None):
    """For a dry run: {agency id: pending rows}, and the overdue agencies; nothing is written."""
    counts = Counter(
        RoutingAuditOutbox.objects.using(ROUTING_ALIAS)
        .filter(delivery__isnull=True, undeliverable__isnull=True)
        .values_list("agency_id", flat=True)
    )
    return dict(sorted(counts.items())), overdue(alert_minutes, now)


def reconcile(agency_id):
    """Write or compare every outbox row of the agency, oldest first; returns a Reconciliation.

    Raises NotReconcilable unless an operator holds the agency's fence (MANUAL) and its recorded
    migrations are current, LookupError for an unknown agency, and AgencyBusy if its lock stays
    taken.
    """
    agency_id = str(agency_id)
    database_name = (
        Agency.objects.using(ROUTING_ALIAS)
        .filter(pk=agency_id)
        .values_list("database_name", flat=True)
        .first()
    )
    if database_name is None:
        raise LookupError("no such agency")
    result = Reconciliation()
    with agency_lock(agency_id, RECONCILE_LOCK_TIMEOUT):
        if drop_begun(agency_id):
            raise NotReconcilable("the agency's drop has begun")
        if fence_holder(agency_id) != (True, FENCE_MANUAL):
            raise NotReconcilable("the agency's fence must be held by an operator (MANUAL)")
        _, generation = fence_of(agency_id)
        if schema_behind(recorded_migrations(agency_id, generation)):
            raise NotReconcilable("the agency's schema is behind; migrate it first")
        rows = (
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS)
            .filter(agency_id=agency_id)
            .select_related("event", "delivery")
            .order_by("created_at", "id")
        )
        with use_agency(agency_id, database_name):
            for outbox in rows:
                try:
                    written = _write_agency_row(outbox.event)
                except Mismatch:
                    result.mismatched.append(outbox.event_id)
                    continue
                if not hasattr(outbox, "delivery"):
                    _record_delivery(outbox, timezone.now())
                    result.delivered += 1
                elif written:
                    result.rewritten += 1
                else:
                    result.present += 1
    return result
