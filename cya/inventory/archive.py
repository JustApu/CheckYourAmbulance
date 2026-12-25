"""Logical archive and legal holds for Inventory records (SPEC 10.12 IRP-5, IRP-6; issue #606).

Records are kept indefinitely unless the agency sets a rule for their type. Archiving moves and
deletes nothing: it appends an ``archive_event``, and the day-to-day lists of finished records
leave out the records whose latest event is ARCHIVED (``hide``). Reports and exports read every
record, archived or not.

Only finished records are archived. A record with open work (an open or investigated discrepancy
that came from it; for a count also an unreconciled line, a changed expected quantity or an
unsatisfied recount) or under a legal hold is refused. The archive job (``run_job``) archives a
record once, ``after_months`` after it finished; a restored record stays in the lists until
someone archives it again.

Changing rules, placing and releasing holds, archiving and restoring need *inventory settings* at
the agency root and are audited commands, run under the agency lock.
"""

import calendar
import json
from dataclasses import dataclass

from django.db.models import Exists, Max, OuterRef
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import assignment, reconciliation, stock
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    ARCHIVE_RECORD_TYPES,
    MAX_ARCHIVE_MONTHS,
    MAX_ARCHIVE_REASON,
    ArchiveEvent,
    InventoryArchiveRule,
    InventoryCount,
    InventoryCountLine,
    InventoryCountLineResult,
    InventoryCountRecountRequest,
    InventoryDiscrepancy,
    InventoryDisposition,
    InventoryReceipt,
    InventoryReturn,
    InventoryTransfer,
    InventoryWithdrawal,
    LegalHold,
    PropertyAssignment,
    PropertyAudit,
    PropertyIncident,
)
from tools.command_identity import worker_operation_id

SERVICE = "inventory.archive"
JOB_COMMAND = "INVENTORY_ARCHIVE_JOB"
OPEN_DISCREPANCY = ("OPEN", "INVESTIGATING")
MAX_PER_TYPE = 200
# The job reads at most this many candidates of a type for each one it may archive.
CANDIDATES_PER_ARCHIVE = 5


@dataclass(frozen=True)
class RecordType:
    label: str
    model: type
    url_name: str
    statuses: tuple[str, ...] = ()


TYPES = {
    "WITHDRAWAL": RecordType(
        "Withdrawals", InventoryWithdrawal, "inventory-withdrawal", ("POSTED", "DISCARDED")
    ),
    "RECEIPT": RecordType(
        "Receipts", InventoryReceipt, "inventory-receipt", ("POSTED", "DISCARDED")
    ),
    "TRANSFER": RecordType(
        "Transfers",
        InventoryTransfer,
        "inventory-transfer",
        ("POSTED", "DISCARDED", "RECEIVED", "CLOSED"),
    ),
    "RETURN": RecordType("Returns", InventoryReturn, "inventory-return"),
    "COUNT": RecordType("Counts", InventoryCount, "inventory-count", ("FINISHED", "CANCELLED")),
    "DISPOSITION": RecordType(
        "Dispositions", InventoryDisposition, "inventory-disposition", ("POSTED", "DISCARDED")
    ),
    "DISCREPANCY": RecordType(
        "Discrepancies",
        InventoryDiscrepancy,
        "inventory-discrepancy",
        ("RESOLVED", "DISMISSED"),
    ),
    "ASSIGNMENT": RecordType("Property assignments", PropertyAssignment, "inventory-assignment"),
    "INCIDENT": RecordType(
        "Property incidents", PropertyIncident, "inventory-incident", ("RESOLVED",)
    ),
    "AUDIT": RecordType(
        "Property audits", PropertyAudit, "inventory-property-audit", ("CANCELLED", "RECONCILED")
    ),
}
assert tuple(TYPES) == ARCHIVE_RECORD_TYPES


# What is finished, open or held ------------------------------------------------------------------


def finished(organization_id, record_type):
    """The type's records that have left their workflow."""
    spec = TYPES[record_type]
    rows = spec.model.objects.filter(organization_id=organization_id)
    if record_type == "ASSIGNMENT":
        return rows.exclude(pk__in=assignment.still_open(rows).values("pk"))
    if spec.statuses:
        return rows.filter(status__in=spec.statuses)
    return rows  # a return is posted once and never changes


def _count_is_open(count):
    """Whether a finished count still has CNT-4 work."""
    if count.status != "FINISHED":
        return False
    lines = list(
        InventoryCountLine.objects.filter(count=count, replaced_by__isnull=True).order_by("id")
    )
    results = reconciliation.latest_results(count.pk)
    if any(str(line.pk) not in results for line in lines):
        return True
    expected = reconciliation.expected_for(count.organization_id, lines)
    if any(results[str(line.pk)].expected_quantity != expected[str(line.pk)] for line in lines):
        return True
    for request in InventoryCountRecountRequest.objects.filter(count=count).select_related("line"):
        line = request.line
        satisfied = InventoryCountLine.objects.filter(
            organization_id=count.organization_id,
            location_id=line.location_id,
            item_id=line.item_id,
            variant_id=line.variant_id,
            lot=line.lot,
            expiry=line.expiry,
            count__status="FINISHED",
            replaced_by__isnull=True,
            counted_at__gt=line.counted_at,
        ).exists()
        if not satisfied:
            return True
    return False


def has_open_work(record_type, record):
    """Whether something still to be done came from this record (IRP-5)."""
    discrepancies = InventoryDiscrepancy.objects.filter(
        organization_id=record.organization_id, status__in=OPEN_DISCREPANCY
    )
    if record_type == "DISCREPANCY":
        return False  # its own status says
    if record_type == "COUNT":
        if discrepancies.filter(source_count_line__count_id=record.pk).exists():
            return True
        return _count_is_open(record)
    if record_type == "AUDIT":
        return discrepancies.filter(source_audit_finding__audit_id=record.pk).exists()
    # A discrepancy belongs to the record whose command opened it. An overdraw that removed
    # nothing has no ledger transaction to go by.
    commands = record.events.values("command_id")
    return discrepancies.filter(events__command_id__in=commands).exists()


def _without_known_open_work(rows, organization_id, record_type):
    """``rows`` without those the database can tell have open work, so they are never candidates.

    A count's moved expected quantity and unsatisfied recount are left to ``has_open_work``.
    """
    discrepancies = InventoryDiscrepancy.objects.filter(
        organization_id=organization_id, status__in=OPEN_DISCREPANCY
    )
    if record_type == "DISCREPANCY":
        return rows
    if record_type == "COUNT":
        unreconciled = InventoryCountLine.objects.filter(
            organization_id=organization_id, count__status="FINISHED", replaced_by__isnull=True
        ).exclude(Exists(InventoryCountLineResult.objects.filter(line=OuterRef("pk"))))
        return rows.exclude(pk__in=unreconciled.values("count_id")).exclude(
            pk__in=discrepancies.filter(source_count_line__isnull=False).values(
                "source_count_line__count_id"
            )
        )
    if record_type == "AUDIT":
        return rows.exclude(
            pk__in=discrepancies.filter(source_audit_finding__isnull=False).values(
                "source_audit_finding__audit_id"
            )
        )
    return rows.exclude(events__command_id__in=discrepancies.values("events__command_id"))


def _holds(organization_id, record_type):
    released = LegalHold.objects.filter(
        organization_id=organization_id, hold_id=OuterRef("hold_id"), event_type="RELEASED"
    )
    return LegalHold.objects.filter(
        organization_id=organization_id, record_type=record_type, event_type="PLACED"
    ).exclude(Exists(released))


def is_held(organization_id, record_type, record_id):
    return _holds(organization_id, record_type).filter(record_id__in=("", record_id)).exists()


def active_holds(organization_id):
    rows = []
    for record_type in ARCHIVE_RECORD_TYPES:
        rows.extend(_holds(organization_id, record_type).order_by("recorded_at", "id"))
    return rows


def _latest_event(organization_id, record_type, record_id):
    return (
        ArchiveEvent.objects.filter(
            organization_id=organization_id, record_type=record_type, record_id=record_id
        )
        .order_by("-sequence")
        .first()
    )


def archived_ids(organization_id, record_type):
    """Ids of the records whose latest archive event is ARCHIVED, as a subquery."""
    later = ArchiveEvent.objects.filter(
        organization_id=organization_id,
        record_type=record_type,
        record_id=OuterRef("record_id"),
        sequence__gt=OuterRef("sequence"),
    )
    return (
        ArchiveEvent.objects.filter(
            organization_id=organization_id, record_type=record_type, event_type="ARCHIVED"
        )
        .exclude(Exists(later))
        .values("record_id")
    )


def hide(rows, organization_id, record_type, *, show_archived=False):
    """``rows`` for a day-to-day list: without the archived ones unless asked for (IRP-5).

    Only finished records are left out, so a record that is open again always shows.
    """
    if show_archived:
        return rows
    gone = finished(organization_id, record_type).filter(
        pk__in=archived_ids(organization_id, record_type)
    )
    return rows.exclude(pk__in=gone.values("pk"))


# Rules -------------------------------------------------------------------------------------------


def may_manage(user):
    return stock.allowed_at_root(user, "inventory_settings")


def current_rules(organization_id):
    """{record type: its latest rule revision}."""
    found = {}
    for rule in InventoryArchiveRule.objects.filter(organization_id=organization_id).order_by(
        "revision"
    ):
        found[rule.record_type] = rule
    return found


# Commands ----------------------------------------------------------------------------------------


def _record_type(value):
    if value not in TYPES:
        raise CommandRefused("INVALID_RECORD_TYPE")
    return value


def _record_id(value):
    try:
        return canonical_id(value)
    except (TypeError, ValueError) as error:
        raise CommandRefused("RECORD_NOT_FOUND") from error


def _reason(value):
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_ARCHIVE_REASON:
        raise CommandRefused("INVALID_REASON")
    return value.strip()


def _stamp(receipt, actor):
    user = actor.user
    return {
        "command": receipt,
        "actor_user": user,
        "actor_roles_at_time": list(actor.roles),
        "actor_custom_roles_at_time": sorted(current_custom_role_ids(user)) if user else [],
        "recorded_at": receipt.recorded_at,
    }


def _run(context, command_type, request, build):
    canonical_id(context["actor_id"])
    organization_id = context["organization_id"]

    def prepare(actor):
        if not may_manage(actor.user):
            raise CommandDenied(actor)
        return build()

    return run_command(
        organization_id=organization_id,
        operation_id=context["operation_id"],
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(organization_id, context["actor_id"]),
        prepare=prepare,
    )


def _plan(target_type, target_id, values, apply, prior=None):
    return Plan(
        response_body={"id": target_id},
        apply=apply,
        target_type=target_type,
        target_id=target_id,
        prior_snapshot=None if prior is None else {"schema_version": 1, "values": prior},
        new_snapshot={"schema_version": 1, "values": values},
    )


def set_rule(*, record_type, after_months, revision, **context):
    """Archive the type's records ``after_months`` after they finish; None keeps them."""
    organization_id = context["organization_id"]
    row_id = new_id()

    def build():
        kind = _record_type(record_type)
        if after_months is not None and not (
            type(after_months) is int and 1 <= after_months <= MAX_ARCHIVE_MONTHS
        ):
            raise CommandRefused("INVALID_MONTHS")
        latest = current_rules(organization_id).get(kind)
        seen = 0 if latest is None else latest.revision
        if revision != seen:
            raise CommandRefused("STALE_REVISION")
        before = None if latest is None else latest.after_months
        if after_months == before:
            raise CommandRefused("NO_CHANGE")

        def apply(receipt, actor):
            InventoryArchiveRule.objects.create(
                id=row_id,
                organization_id=organization_id,
                record_type=kind,
                revision=seen + 1,
                after_months=after_months,
                **_stamp(receipt, actor),
            )

        values = {"record_type": kind, "after_months": after_months, "revision": seen + 1}
        return _plan(
            "INVENTORY_ARCHIVE_RULE",
            str(row_id),
            values,
            apply,
            prior={"record_type": kind, "after_months": before, "revision": seen},
        )

    request = {"record_type": record_type, "after_months": after_months, "revision": revision}
    return _run(context, "INVENTORY_ARCHIVE_RULE_SET", request, build)


def place_hold(*, record_type, record_id, reason, **context):
    """Hold one record, or with a blank ``record_id`` every record of the type (IRP-5)."""
    organization_id = context["organization_id"]
    row_id, hold_id = new_id(), new_id()

    def build():
        kind = _record_type(record_type)
        record = ""
        if record_id:
            record = _record_id(record_id)
            found = TYPES[kind].model.objects.filter(organization_id=organization_id, pk=record)
            if not found.exists():
                raise CommandRefused("RECORD_NOT_FOUND")
        text = _reason(reason)
        values = {"hold_id": str(hold_id), "record_type": kind, "record_id": record}
        values["reason"] = text

        def apply(receipt, actor):
            LegalHold.objects.create(
                id=row_id,
                organization_id=organization_id,
                hold_id=hold_id,
                sequence=1,
                event_type="PLACED",
                record_type=kind,
                record_id=record,
                reason=text,
                **_stamp(receipt, actor),
            )

        return _plan("LEGAL_HOLD", str(row_id), values, apply)

    request = {"record_type": record_type, "record_id": record_id, "reason": reason}
    return _run(context, "INVENTORY_LEGAL_HOLD_PLACE", request, build)


def release_hold(*, hold_id, reason, **context):
    organization_id = context["organization_id"]
    row_id = new_id()

    def build():
        wanted = _record_id(hold_id)
        rows = list(
            LegalHold.objects.filter(organization_id=organization_id, hold_id=wanted).order_by(
                "sequence"
            )
        )
        if not rows:
            raise CommandRefused("HOLD_NOT_FOUND")
        if len(rows) > 1:
            raise CommandRefused("HOLD_RELEASED")
        placed = rows[0]
        text = _reason(reason)
        values = {"hold_id": wanted, "record_type": placed.record_type}
        values.update(record_id=placed.record_id, reason=text)

        def apply(receipt, actor):
            LegalHold.objects.create(
                id=row_id,
                organization_id=organization_id,
                hold_id=wanted,
                sequence=2,
                event_type="RELEASED",
                record_type=placed.record_type,
                record_id=placed.record_id,
                reason=text,
                **_stamp(receipt, actor),
            )

        return _plan("LEGAL_HOLD", str(row_id), values, apply)

    request = {"hold_id": hold_id, "reason": reason}
    return _run(context, "INVENTORY_LEGAL_HOLD_RELEASE", request, build)


def _archive_plan(organization_id, kind, record_id):
    """The checked plan that archives one finished, unheld record with no open work."""
    record = finished(organization_id, kind).filter(pk=record_id).first()
    if record is None:
        raise CommandRefused("RECORD_NOT_FINISHED")
    if is_held(organization_id, kind, record_id):
        raise CommandRefused("LEGAL_HOLD")
    if has_open_work(kind, record):
        raise CommandRefused("OPEN_WORK")
    return _event_plan(organization_id, kind, record_id, "ARCHIVED", "")


def _event_plan(organization_id, kind, record_id, event_type, reason):
    latest = _latest_event(organization_id, kind, record_id)
    archived = latest is not None and latest.event_type == "ARCHIVED"
    if archived == (event_type == "ARCHIVED"):
        raise CommandRefused("ALREADY_ARCHIVED" if archived else "NOT_ARCHIVED")
    sequence = 1 if latest is None else latest.sequence + 1
    row_id = new_id()

    def apply(receipt, actor):
        ArchiveEvent.objects.create(
            id=row_id,
            organization_id=organization_id,
            record_type=kind,
            record_id=record_id,
            sequence=sequence,
            event_type=event_type,
            **_stamp(receipt, actor),
        )

    values = {"record_type": kind, "record_id": record_id, "event_type": event_type}
    if reason:
        values["reason"] = reason
    return _plan("ARCHIVE_EVENT", str(row_id), values, apply)


def archive_record(*, record_type, record_id, **context):
    """Archive one finished record now, whatever its age (for one that was restored)."""
    organization_id = context["organization_id"]

    def build():
        kind = _record_type(record_type)
        return _archive_plan(organization_id, kind, _record_id(record_id))

    request = {"record_type": record_type, "record_id": record_id}
    return _run(context, "INVENTORY_ARCHIVE_RECORD", request, build)


def restore_record(*, record_type, record_id, reason, **context):
    organization_id = context["organization_id"]

    def build():
        kind = _record_type(record_type)
        return _event_plan(
            organization_id, kind, _record_id(record_id), "RESTORED", _reason(reason)
        )

    request = {"record_type": record_type, "record_id": record_id, "reason": reason}
    return _run(context, "INVENTORY_RESTORE_RECORD", request, build)


# The archive job ---------------------------------------------------------------------------------


def months_before(instant, months):
    """``instant`` less whole calendar months, at the month's last day when it is shorter."""
    month_index = instant.year * 12 + instant.month - 1 - months
    year, month = divmod(month_index, 12)
    day = min(instant.day, calendar.monthrange(year, month + 1)[1])
    return instant.replace(year=year, month=month + 1, day=day)


def due(organization_id, record_type, after_months, now):
    """Finished records of the type old enough for the job, never archived or restored before."""
    touched = ArchiveEvent.objects.filter(
        organization_id=organization_id, record_type=record_type, record_id=OuterRef("pk")
    )
    return (
        finished(organization_id, record_type)
        .exclude(Exists(touched))
        .annotate(last_event_at=Max("events__recorded_at"))
        .filter(last_event_at__lte=months_before(now, after_months))
        .order_by("last_event_at", "pk")
    )


def _job_archive(organization_id, kind, record_id):
    job_key = json.dumps([kind, record_id], ensure_ascii=True, separators=(",", ":"))
    operation_id = str(worker_operation_id(organization_id, SERVICE, JOB_COMMAND, job_key))
    actor = Actor(service_identity=SERVICE, job_key=job_key)

    def authorize(_organization):
        Organization.objects.select_for_update().get(pk=organization_id)
        return actor

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=JOB_COMMAND,
        request_digest=digest({"record_type": kind, "record_id": record_id}),
        correlation_id=operation_id,
        request_attempt_id=str(new_id()),
        authorize=authorize,
        prepare=lambda _actor: _archive_plan(organization_id, kind, record_id),
    )


@dataclass
class JobReport:
    archived: int = 0
    skipped: int = 0


def _window(rows, size, now):
    """At most ``size`` ids of ``rows``, oldest first, from a start that moves every day.

    The start is derived from the date, so candidates that stay open cannot keep the ones behind
    them waiting, and nothing has to be stored between runs.
    """
    total = rows.count()
    if not total:
        return []
    ids = rows.values_list("pk", flat=True)
    start = (now.date().toordinal() * size) % total if total > size else 0
    found = list(ids[start : start + size])
    if len(found) < size and start:
        found += list(ids[: min(start, size - len(found))])
    return [str(pk) for pk in found]


def run_job(organization_id, *, now=None, limit=MAX_PER_TYPE):
    """Archive what each rule makes due, one audited command per record.

    Held records and those with open work are left for a later run. A run reads at most
    ``CANDIDATES_PER_ARCHIVE`` times ``limit`` records of a type and archives at most ``limit``;
    the rest wait for another day's run.
    """
    now = now or timezone.now()
    report = JobReport()
    for kind, rule in sorted(current_rules(organization_id).items()):
        holds = _holds(organization_id, kind)
        if rule.after_months is None or holds.filter(record_id="").exists():
            continue
        rows = due(organization_id, kind, rule.after_months, now).exclude(
            pk__in=holds.values("record_id")
        )
        rows = _without_known_open_work(rows, organization_id, kind)
        done = 0
        for record_id in _window(rows, limit * CANDIDATES_PER_ARCHIVE, now):
            if done >= limit:
                break
            record = TYPES[kind].model.objects.get(organization_id=organization_id, pk=record_id)
            # Checked again under the agency lock; this only avoids recording refusals.
            if is_held(organization_id, kind, record_id) or has_open_work(kind, record):
                report.skipped += 1
                continue
            try:
                _job_archive(organization_id, kind, record_id)
            except CommandRefused:
                report.skipped += 1
                continue
            done += 1
            report.archived += 1
    return report
