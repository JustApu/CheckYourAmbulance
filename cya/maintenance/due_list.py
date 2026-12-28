"""What maintenance is due, computed when it is read (SPEC 19.0.0 §11.4, issue #807).

Nothing here is stored (MDUE-1). The number of queries is the same for any number of vehicles.
"""

from dataclasses import dataclass
from datetime import UTC
from zoneinfo import ZoneInfo

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from cya.maintenance.due_state import (
    CompletedWork,
    MaintenanceRule,
    MeterReading,
    RuleResult,
    StartingPoint,
    TimeInterval,
    UsageInterval,
    calculate_due_state,
)
from cya.maintenance.models import (
    MaintenanceCompletion,
    MaintenanceRuleVersion,
    MaintenanceWorkVersion,
)
from cya.maintenance.rules import current_margins
from cya.maintenance.vehicles import current_readings, latest_readings, vehicles
from cya.routing.modules import VEHICLE_MAINTENANCE

# MDUE-7: due and overdue first. Unknown comes before not due, as it needs someone to act.
STATES = ("overdue", "due_soon", "unknown", "not_due")


@dataclass(frozen=True)
class DueItem:
    """One rule with what it is due for. ``result`` is None for an ended rule."""

    version: MaintenanceRuleVersion
    vehicle: object
    result: RuleResult | None
    reading_recorded_at: object = None
    backdated_reading_units: frozenset[str] = frozenset()

    @property
    def state(self):
        return self.result.state if self.result else "ended"

    @property
    def due_on(self):
        dates = [part.due_on for part in self.result.parts if part.due_on] if self.result else []
        return min(dates, default=None)


def calculator_rule(version):
    """The stored version as the calculator reads it."""
    intervals = []
    if version.time_amount is not None:
        intervals.append(
            TimeInterval(version.time_amount, version.time_unit, version.time_margin_days)
        )
    if version.distance_amount is not None:
        intervals.append(
            UsageInterval(version.distance_amount, version.distance_unit, version.distance_margin)
        )
    if version.hours_amount is not None:
        intervals.append(UsageInterval(version.hours_amount, "engine_hours", version.hours_margin))
    readings = []
    if version.start_odometer is not None:
        readings.append(
            MeterReading(version.start_odometer, version.start_odometer_unit, version.start_on)
        )
    if version.start_hours is not None:
        readings.append(MeterReading(version.start_hours, "engine_hours", version.start_on))
    return MaintenanceRule(
        subject_kind="vehicle",
        starting_point=StartingPoint(version.start_on, tuple(readings)),
        intervals=tuple(intervals),
        fixed_calendar=version.fixed_calendar,
    )


def completed_work(organization_id, rule_ids) -> dict[str, tuple[CompletedWork, ...]]:
    """{rule id: the work in effect that completed it, with what its readings say now}.

    Work done at the same moment is ordered by the record's id, as readings are.
    """
    newer = MaintenanceWorkVersion.objects.filter(
        organization_id=organization_id,
        work_id=OuterRef("version__work_id"),
        revision__gt=OuterRef("version__revision"),
    )
    links = list(
        MaintenanceCompletion.objects.filter(organization_id=organization_id, rule_id__in=rule_ids)
        .exclude(version__event="VOIDED")
        .filter(~Exists(newer))
        .select_related("version", "organization")
    )
    if not links:
        return {}
    versions = [link.version for link in links]
    readings = current_readings(
        organization_id,
        {
            "odometer": {v.odometer_reading_id for v in versions if v.odometer_reading_id},
            "hours": {v.hours_reading_id for v in versions if v.hours_reading_id},
        },
    )
    zone = ZoneInfo(links[0].organization.station_zone)
    work = {}
    for link in links:
        version = link.version
        found = (
            readings["odometer"].get(version.odometer_reading_id),
            readings["hours"].get(version.hours_reading_id),
        )
        work.setdefault(str(link.rule_id), []).append(
            CompletedWork(
                version.performed_at.astimezone(zone).date(),
                f"{version.performed_at.astimezone(UTC):%Y%m%dT%H%M%S%f}/{version.work_id}",
                tuple(
                    MeterReading(row.value, row.unit, row.taken_at.astimezone(zone).date())
                    for row in found
                    if row is not None
                ),
            )
        )
    return {rule_id: tuple(items) for rule_id, items in work.items()}


def current_versions(organization_id):
    """The newest version of every rule of the agency."""
    newer = MaintenanceRuleVersion.objects.filter(
        organization_id=organization_id,
        rule_id=OuterRef("rule_id"),
        revision__gt=OuterRef("revision"),
    )
    return (
        MaintenanceRuleVersion.objects.filter(organization_id=organization_id)
        .filter(~Exists(newer))
        .select_related("rule")
    )


def _items(organization, versions, at, *, active_only=False):
    organization_id = str(organization.pk)
    zone = ZoneInfo(organization.station_zone)
    today = (at or timezone.now()).astimezone(zone).date()
    versions = list(versions)
    subjects = {
        str(vehicle.pk): vehicle
        for vehicle in vehicles(
            organization_id,
            {version.rule.vehicle_id for version in versions},
            active_only=active_only,
        )
    }
    versions = [version for version in versions if version.rule.vehicle_id in subjects]
    _revision, margins = current_margins(organization_id, VEHICLE_MAINTENANCE)
    reading_rows = latest_readings(organization_id, list(subjects))
    readings = {
        vehicle_id: {
            row.unit: MeterReading(row.value, row.unit, row.at.astimezone(zone).date())
            for row in found.values()
        }
        for vehicle_id, found in reading_rows.items()
    }
    work = completed_work(organization_id, [version.rule_id for version in versions])
    items = [
        DueItem(
            version,
            subjects[version.rule.vehicle_id],
            calculate_due_state(
                calculator_rule(version),
                work.get(version.rule_id, ()),
                readings[version.rule.vehicle_id],
                today,
                agency_time_margin_days=margins.time_margin_days,
                agency_usage_margins=margins.usage(),
            )
            if version.active
            else None,
            {
                reading.unit: reading.recorded_at
                for reading in reading_rows.get(version.rule.vehicle_id, {}).values()
                if reading.recorded_at is not None
            },
            frozenset(
                reading.unit
                for reading in reading_rows.get(version.rule.vehicle_id, {}).values()
                if reading.performed_at is not None
                and reading.recorded_at is not None
                and reading.performed_at.astimezone(zone).date()
                < reading.recorded_at.astimezone(zone).date()
            ),
        )
        for version in versions
    ]
    order = {state: place for place, state in enumerate((*STATES, "ended"))}
    return sorted(
        items,
        key=lambda item: (
            order[item.state],
            item.due_on is None,
            item.due_on or today,
            item.vehicle.display_name.casefold(),
            item.version.name.casefold(),
            str(item.version.rule_id),
        ),
    )


def due_items(
    organization,
    *,
    at=None,
    vehicle_id=None,
    rule_id=None,
    vehicle_ids=None,
    rule_ids=None,
    subject_rules=None,
):
    """Every active rule of an active vehicle (MDUE-6), the most urgent first.

    A vehicle that is Out of Service is active, so it stays listed. ``vehicle_id`` narrows the
    query before calculating due state, for filtered reports and subject pages.
    """
    versions = current_versions(str(organization.pk)).filter(active=True)
    if vehicle_id is not None:
        versions = versions.filter(rule__vehicle_id=vehicle_id)
    if vehicle_ids is not None:
        versions = versions.filter(rule__vehicle_id__in=vehicle_ids)
    if rule_id is not None:
        versions = versions.filter(rule_id=rule_id)
    if rule_ids is not None:
        versions = versions.filter(rule_id__in=rule_ids)
    if subject_rules is not None:
        pairs = Q(pk__in=[])
        for subject_id, subject_rule_ids in subject_rules.items():
            pairs |= Q(rule__vehicle_id=subject_id, rule_id__in=subject_rule_ids)
        versions = versions.filter(pairs)
    return _items(organization, versions, at, active_only=True)


def rule_items(organization, *, vehicle_ids=None, at=None):
    """Every rule of the selected vehicles, ended ones last."""
    versions = current_versions(str(organization.pk))
    if vehicle_ids is not None:
        versions = versions.filter(rule__vehicle_id__in=vehicle_ids)
    return _items(organization, versions, at)


def vehicle_items(organization, vehicle_id, *, at=None):
    """Every rule of one vehicle, ended ones last."""
    return rule_items(organization, vehicle_ids={vehicle_id}, at=at)


def rule_history(organization_id, rule_id):
    """Every version of a rule, the newest first (MRL-7)."""
    return (
        MaintenanceRuleVersion.objects.filter(organization_id=organization_id, rule_id=rule_id)
        .select_related("actor_user", "source_template")
        .order_by("-revision")
    )
