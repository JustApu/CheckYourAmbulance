"""Daily due-state transitions and email alerts for maintenance rules (SPEC MAL-1 to MAL-4)."""

import json
import logging
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from django.db import DatabaseError
from django.urls import reverse
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.authorization.backend import AuthorizationUnavailable
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, CommandDenied, Plan, run_command
from cya.maintenance import vehicles
from cya.maintenance.access import has_group
from cya.maintenance.due_list import due_items
from cya.maintenance.models import (
    MaintenanceAlert,
    MaintenanceAlertEvent,
    MaintenanceSetting,
    MaintenanceWorkVersion,
)
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE, SubjectScope, scope_for_module
from cya.notifications.enqueue import MAX_RECIPIENTS, enqueue
from cya.routing.modules import module_is_subscribed
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
SERVICE = "worker.maintenance_alerts"
COMMAND = "MAINTENANCE_DUE_ALERT_DAILY"
EVENT = "maintenance.vehicle_rule_due"
EQUIPMENT_EVENT = "maintenance.equipment_rule_due"
EVENTS = {VEHICLE_SCOPE: EVENT, ASSET_SCOPE: EQUIPMENT_EVENT}
SOURCE = "maintenance_rule_due_transition"


class AlertReport:
    def __init__(self):
        self.transitions = 0
        self.notifications = 0
        self.baselined = 0
        self.backdated = 0
        self.errors = 0


def _cycle(item):
    """A corrected rule anchor or due target starts a distinct cycle (MAL-3)."""
    result = item.result
    parts = []
    for part in result.parts:
        parts.append(
            {
                "kind": part.kind,
                "unit": part.unit,
                "counted_from": part.counted_from.isoformat() if part.counted_from else None,
                "counted_from_value": (
                    str(part.counted_from_value) if part.counted_from_value is not None else None
                ),
                "due_on": part.due_on.isoformat() if part.due_on else None,
                "due_value": str(part.due_value) if part.due_value is not None else None,
            }
        )
    return digest(
        {
            "rule": str(item.version.rule_id),
            "start_on": item.version.start_on.isoformat(),
            "parts": parts,
        }
    )


def _operation(organization_id, key):
    return str(worker_operation_id(organization_id, SERVICE, COMMAND, key))


def _event_id(organization_id, module, subject_kind, subject_id, rule_id, cycle_key, stage):
    return str(
        uuid5(
            NAMESPACE_URL,
            f"cya:{organization_id}:{module}:{subject_kind}:{subject_id}:{rule_id}:{cycle_key}:{stage}",
        )
    )


def _job(organization_id, key, scope, *, baseline, snapshot_at, report):
    """Commit one due-cycle event per stage, and its per-recipient rows, atomically."""
    operation_id = _operation(organization_id, key)
    station_zone = Organization.objects.only("station_zone").get(pk=organization_id).station_zone
    request = {
        "code": "MAINTENANCE_ALERT_BASELINED" if baseline else "MAINTENANCE_ALERTS_CHECKED",
        "module": scope.module,
        "subject_kind": scope.kind,
        "day": snapshot_at.astimezone(ZoneInfo(station_zone)).date().isoformat(),
    }

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if not org.active:
            raise CommandDenied()
        return Actor(service_identity=SERVICE, job_key=key)

    def prepare(_actor):
        # All maintenance writers take the same organization lock. Read the live due state only
        # after run_command has acquired it, so a concurrent rule/work/reading change cannot be
        # overwritten by an older snapshot computed before the transaction.
        org = Organization.objects.get(pk=organization_id)
        items = list(due_items(org, scope=scope, at=snapshot_at))
        if baseline:
            items = _baseline_items(organization_id, scope, items, snapshot_at)
        values = {**request, "rules_checked": len(items)}
        recipients_now = None

        def apply(receipt, _current):
            nonlocal recipients_now
            for item in items:
                if item.state not in {"due_soon", "overdue"}:
                    continue
                rule_id = str(item.version.rule_id)
                subject_id = str(item.subject.pk)
                cycle_key = _cycle(item)
                stage = item.state.upper()
                event_id = _event_id(
                    organization_id,
                    scope.module,
                    scope.kind,
                    subject_id,
                    rule_id,
                    cycle_key,
                    stage,
                )
                if MaintenanceAlertEvent.objects.filter(
                    organization_id=organization_id,
                    module=scope.module,
                    subject_kind=scope.kind,
                    subject_id=subject_id,
                    rule_id=rule_id,
                    cycle_key=cycle_key,
                    stage=stage,
                ).exists():
                    continue
                prior_event = (
                    MaintenanceAlertEvent.objects.filter(
                        organization_id=organization_id,
                        module=scope.module,
                        subject_kind=scope.kind,
                        subject_id=subject_id,
                        rule_id=rule_id,
                        cycle_key=cycle_key,
                    )
                    .order_by("-recorded_at", "-id")
                    .first()
                )
                outcome = "BASELINE" if baseline else "SENT"
                if not baseline and _backdated_input(
                    item,
                    stage,
                    prior_event.recorded_at if prior_event else None,
                ):
                    outcome = "BACKDATED"
                event = MaintenanceAlertEvent.objects.create(
                    id=event_id,
                    organization_id=organization_id,
                    module=scope.module,
                    subject_kind=scope.kind,
                    subject_id=subject_id,
                    rule_id=rule_id,
                    cycle_key=cycle_key,
                    stage=stage,
                    outcome=outcome,
                    command=receipt,
                    recorded_at=receipt.recorded_at,
                )
                if outcome == "BASELINE":
                    report.baselined += 1
                    continue
                report.transitions += 1
                if outcome == "BACKDATED":
                    report.backdated += 1
                    continue
                if recipients_now is None:
                    recipients_now = _view_recipients(organization_id, scope)
                event_type = EVENTS[scope]
                subject_field = f"{scope.kind}_name"
                deep_link = (
                    f"/vehicle-maintenance/vehicles/{item.subject.pk}/"
                    if scope == VEHICLE_SCOPE
                    else reverse("equipment-maintenance-rule", args=[item.version.rule_id])
                )
                for start in range(0, len(recipients_now), MAX_RECIPIENTS):
                    rows = enqueue(
                        receipt,
                        source_event_type=SOURCE,
                        source_event_id=event.pk,
                        event_type=event_type,
                        template_key=event_type,
                        payload={
                            subject_field: item.subject.display_name,
                            "rule_name": item.version.name,
                            "state": stage.lower().replace("_", " "),
                        },
                        deep_link=deep_link,
                        user_ids=recipients_now[start : start + MAX_RECIPIENTS],
                        channels=("EMAIL",),
                    )
                    alerts = [
                        MaintenanceAlert(
                            organization_id=organization_id,
                            event=event,
                            recipient_user_id=row.recipient_user_id,
                            outbox=row,
                        )
                        for row in rows
                    ]
                    if alerts:
                        MaintenanceAlert.objects.bulk_create(alerts)
                    report.notifications += len(alerts)

        return Plan(
            response_body=values,
            apply=apply,
            target_type="ORGANIZATION",
            target_id=organization_id,
            new_snapshot={"schema_version": 1, "values": values},
        )

    correlation = str(uuid5(NAMESPACE_URL, f"{operation_id}:attempt"))
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=COMMAND,
        request_digest=digest(request),
        correlation_id=correlation,
        request_attempt_id=correlation,
        authorize=authorize,
        prepare=prepare,
    )


def _baseline_items(organization_id, scope, items, resumed_at):
    """Only baseline due rules whose inputs were unchanged after the resume instant.

    Due state is computed from the current rule, readings, work, and warning margins. The date
    argument alone cannot reconstruct those inputs as of an earlier instant, so any post-resume
    write leaves that rule for the first ordinary daily pass instead of suppressing its alert.
    """
    candidates = [item for item in items if item.version.recorded_at <= resumed_at]
    if not candidates:
        return []
    if MaintenanceSetting.objects.filter(
        organization_id=organization_id,
        module=scope.module,
        recorded_at__gt=resumed_at,
    ).exists():
        return []
    subject_ids = {str(item.subject.pk) for item in candidates}
    changed = (
        vehicles.reading_changes_after(organization_id, subject_ids, resumed_at)
        if scope.has_readings
        else set()
    )
    changed.update(
        str(subject_id)
        for subject_id in MaintenanceWorkVersion.objects.filter(
            organization_id=organization_id,
            **{f"work__{scope.column}__in": subject_ids},
            recorded_at__gt=resumed_at,
        )
        .values_list(f"work__{scope.column}", flat=True)
        .distinct()
    )
    return [item for item in candidates if str(item.subject.pk) not in changed]


def _view_recipients(organization_id, scope):
    """Keep MAL-2's current viewers as the email audience for each due transition.

    MAL-4 permits naming additional recipients, and NOT-1 requires those recipients to have the
    same permission. Since every user with that permission is already in this audience, enabled
    targets must never replace or narrow the baseline.
    """
    if isinstance(scope, str):
        try:
            scope = scope_for_module(scope)
        except ValueError:
            return []
    if scope not in {VEHICLE_SCOPE, ASSET_SCOPE} or not module_is_subscribed(scope.module):
        return []
    candidates = User.objects.filter(organization_id=organization_id, active=True).select_related(
        "organization"
    )
    return [
        str(user.pk)
        for user in candidates.order_by("id").iterator()
        if has_group(user, scope.module, "view")
    ]


def _backdated_input(item, stage, observed_at):
    """Suppress only when the latest late input already held this stage when it was recorded."""
    from django.db.models import Exists, OuterRef, Subquery

    from cya.maintenance.models import MaintenanceCompletion, MaintenanceWorkVersion

    zone = ZoneInfo(item.version.organization.station_zone)
    inputs = []

    for part in item.result.parts:
        if part.kind != "usage":
            continue
        for unit, recorded_at in (item.reading_recorded_at or {}).items():
            matches = unit == part.unit or (part.unit in {"mi", "km"} and unit in {"mi", "km"})
            if not matches or (observed_at is not None and recorded_at <= observed_at):
                continue
            inputs.append((recorded_at, unit in item.backdated_reading_units))

    newer = MaintenanceWorkVersion.objects.filter(
        organization_id=item.version.organization_id,
        work_id=OuterRef("work_id"),
        revision__gt=OuterRef("revision"),
    )
    work_ids = MaintenanceCompletion.objects.filter(
        organization_id=item.version.organization_id,
        rule_id=item.version.rule_id,
    ).values("version__work_id")
    work_versions = (
        MaintenanceWorkVersion.objects.filter(
            organization_id=item.version.organization_id,
            work_id__in=Subquery(work_ids),
        )
        .filter(~Exists(newer))
        .values_list("performed_at", "recorded_at")
    )
    for performed_at, recorded_at in work_versions.iterator():
        if observed_at is not None and recorded_at <= observed_at:
            continue
        late = performed_at.astimezone(zone).date() < recorded_at.astimezone(zone).date()
        inputs.append((recorded_at, late))

    settings = (
        MaintenanceSetting.objects.filter(
            organization_id=item.version.organization_id,
            module=item.scope.module,
        )
        .order_by("-revision")
        .first()
    )
    if settings is not None and (observed_at is None or settings.recorded_at > observed_at):
        inputs.append((settings.recorded_at, False))

    if not inputs:
        return False
    latest_recorded_at = max(recorded_at for recorded_at, _late in inputs)
    if not any(late for recorded_at, late in inputs if recorded_at == latest_recorded_at):
        return False

    for part in item.result.parts:
        if part.kind != "usage":
            continue
        reading_kind = "hours" if part.unit == "engine_hours" else "odometer"
        if item.scope.has_readings and vehicles.reading_changes_after(
            item.version.organization_id,
            [item.subject.pk],
            latest_recorded_at,
            kind=reading_kind,
        ):
            return False

    historical = due_items(
        item.version.organization,
        scope=item.scope,
        at=latest_recorded_at,
        subject_rules={str(item.subject.pk): {str(item.version.rule_id)}},
    )
    return any(
        str(candidate.version.rule_id) == str(item.version.rule_id)
        and candidate.state == stage.lower()
        for candidate in historical
    )


def still_visible(row, user):
    """Recheck one row through the digest's batchable current visibility projection."""
    return still_visible_many([row], user).get(row.pk, False)


def still_visible_many(rows, user):
    """Check a digest chunk with one due-state query for all of its maintenance alerts."""
    rows = list(rows)
    from cya.maintenance import contract_alerts

    about_contracts = [row for row in rows if row.source_event_type == contract_alerts.SOURCE]
    if about_contracts:
        rows = [row for row in rows if row.source_event_type != contract_alerts.SOURCE]
        return {
            **contract_alerts.still_visible_many(about_contracts, user),
            **(still_visible_many(rows, user) if rows else {}),
        }
    result = {row.pk: False for row in rows}
    if not rows or not user.active or not user.organization.active:
        return result
    row_by_id = {
        row.pk: row
        for row in rows
        if row.event_type in EVENTS.values()
        and row.source_event_type == SOURCE
        and row.recipient_user_id == user.pk
        and row.organization_id == user.organization_id
    }
    if not row_by_id:
        return result
    alerts = {
        alert.outbox_id: alert
        for alert in MaintenanceAlert.objects.filter(
            organization_id=user.organization_id,
            outbox_id__in=row_by_id,
            recipient_user_id=user.pk,
        ).select_related("event")
    }
    valid = {}
    for outbox_id, alert in alerts.items():
        row = row_by_id[outbox_id]
        event = alert.event
        scope = next(
            (
                candidate
                for candidate in (VEHICLE_SCOPE, ASSET_SCOPE)
                if candidate.module == event.module and candidate.kind == event.subject_kind
            ),
            None,
        )
        if (
            scope is not None
            and row.event_type == EVENTS[scope]
            and module_is_subscribed(scope.module)
            and has_group(user, scope.module, "view")
            and event.outcome == "SENT"
            and str(row.source_event_id) == str(event.pk)
        ):
            valid[outbox_id] = (alert, scope)
    if not valid:
        return result
    from cya.maintenance.due_list import due_items

    current = {}
    for scope in (VEHICLE_SCOPE, ASSET_SCOPE):
        subject_rules = {}
        for alert, alert_scope in valid.values():
            if alert_scope == scope:
                subject_rules.setdefault(str(alert.event.subject_id), set()).add(
                    str(alert.event.rule_id)
                )
        if subject_rules:
            current.update(
                {
                    (scope, str(item.subject.pk), str(item.version.rule_id)): item
                    for item in due_items(
                        user.organization, scope=scope, subject_rules=subject_rules
                    )
                }
            )
    for outbox_id, (alert, scope) in valid.items():
        event = alert.event
        item = current.get((scope, str(event.subject_id), str(event.rule_id)))
        result[outbox_id] = bool(
            item and item.state.upper() == event.stage and _cycle(item) == event.cycle_key
        )
    return result


def notify_due_alerts(organization_id, scope, *, now=None, resumed_at=None):
    """Observe a module/subject scope once per agency-local day and enqueue each transition once."""
    if not isinstance(scope, SubjectScope):
        raise TypeError("maintenance alerts require an explicit subject scope")
    now = now or timezone.now()
    org = Organization.objects.get(pk=organization_id)
    report = AlertReport()
    if not module_is_subscribed(scope.module):
        return report
    zone = ZoneInfo(org.station_zone)
    local = now.astimezone(zone)
    if resumed_at is not None:
        baseline_key = json.dumps(
            ["BASELINE", scope.module, scope.kind, resumed_at.isoformat()], separators=(",", ":")
        )
        if not __baseline_recorded(organization_id, baseline_key):
            try:
                # Baseline exactly what was already due when the module resumed. Using the first
                # worker's current snapshot could hide a real transition that happened after
                # resume but before the delayed daily job ran.
                _job(
                    organization_id,
                    baseline_key,
                    scope,
                    baseline=True,
                    snapshot_at=resumed_at,
                    report=report,
                )
            except (AuthorizationUnavailable, DatabaseError, ValueError):
                logger.exception("maintenance alert baseline failed")
                report.errors += 1
                return report
    day_key = json.dumps(
        ["DAILY", scope.module, scope.kind, local.date().isoformat()], separators=(",", ":")
    )
    try:
        _job(
            organization_id,
            day_key,
            scope,
            baseline=False,
            snapshot_at=now,
            report=report,
        )
    except (AuthorizationUnavailable, DatabaseError, ValueError):
        logger.exception("maintenance due alert pass failed")
        report.errors += 1
    return report


def __baseline_recorded(organization_id, key):
    from cya.core.models import CommandReceipt

    operation_id = _operation(organization_id, key)
    return CommandReceipt.objects.filter(
        organization_id=organization_id, operation_id=operation_id
    ).exists()
