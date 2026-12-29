"""Public integration hooks for the Vehicle checks module."""

from __future__ import annotations

from functools import wraps
from typing import NamedTuple

from django.apps import apps

from cya.deficiencies.transitions import (  # noqa: F401
    ACTIVE_STATUSES,
    CLOSED_ADMINISTRATOR,
    CLOSED_UNVERIFIABLE,
    CLOSED_VERIFIED,
)
from cya.routing.modules import VEHICLE_CHECKS, module_is_subscribed

# Every service installs Ambulance checks. Only a scoped test install (cya.testing.scoped_settings,
# issue #720) lacks it; Inventory's lookups below then find nothing.
INSTALLED = apps.is_installed("cya.deficiencies")


def vehicle_check_subject(vehicle_id):
    """Build the check subject for a vehicle from a trusted vehicle-checks route or job."""
    from cya.vehicle_checks.subjects import CheckSubject

    return CheckSubject.vehicle(vehicle_id)


def equipment_check_subject(asset_id):
    """Build the check subject for an asset from a trusted Equipment maintenance route or job."""
    from cya.vehicle_checks.subjects import CheckSubject

    return CheckSubject.asset(asset_id)


# Re-exported for the shared stored-file code (issue #737), which reaches Ambulance checks only here.
if INSTALLED:
    from cya.deficiencies.models import (
        DeficiencyLock,
        DeficiencyPhoto,
        DeficiencyPhotoEvent,
        DeficiencyProjection,
        PhotoPurgeDelivery,
    )
else:
    DeficiencyLock = DeficiencyPhoto = DeficiencyPhotoEvent = None
    DeficiencyProjection = PhotoPurgeDelivery = None


def _finds_nothing_uninstalled(empty):
    """Make a lookup return ``empty()`` in a test install without Ambulance checks."""

    def decorate(lookup):
        @wraps(lookup)
        def found(*args, **kwargs):
            return lookup(*args, **kwargs) if INSTALLED else empty()

        return found

    return decorate


def seed_organization(organization_id, now):
    """Create the deficiency defaults needed by new vehicle checks organizations."""
    from cya.deficiencies.categories import ensure_default_categories
    from cya.deficiencies.severity import ensure_default_severities

    ensure_default_severities(organization_id, now)
    ensure_default_categories(organization_id, now)


def after_command(receipt):
    """Run after every audited command's domain effects, before the success audit and COMMIT."""
    from cya.obligations import refresh

    refresh.refresh_for_receipt(receipt)


# Home panels (HOME_PANELS, issue #739): core's Home and Problems badge call these by name.


def home_in_progress(user, now):
    from cya.vehicle_checks import home_panels

    return home_panels.in_progress(user, now)


def home_readiness(user, now):
    from cya.vehicle_checks import home_panels

    return home_panels.readiness(user, now)


def home_due_today(picture):
    from cya.vehicle_checks import home_panels

    return home_panels.due_today(picture)


def home_problems(user):
    from cya.vehicle_checks import home_panels

    return home_panels.problems(user)


def home_expiring(user, now):
    from cya.vehicle_checks import home_panels

    return home_panels.expiring(user, now)


def home_open_problem_count(user):
    from cya.vehicle_checks import home_panels

    return home_panels.open_problem_count(user)


def home_last_check(user):
    from cya.vehicle_checks import home_panels

    return home_panels.last_check(user)


def home_supervisor(user, picture):
    from cya.vehicle_checks import home_panels

    return home_panels.supervisor(user, picture)


def home_mine(user, now):
    from cya.vehicle_checks import home_panels

    return home_panels.mine(user, now)


def home_vehicle_choices(user):
    from cya.vehicle_checks import home_panels

    return home_panels.vehicle_choices(user)


def home_zone_of(user):
    from cya.vehicle_checks import home_panels

    return home_panels.zone_of(user)


def home_message_for(request, user):
    from cya.vehicle_checks import home_panels

    return home_panels.message_for(request, user)


def troubleshoot_configuration(organization_id, core_keys):
    from cya.vehicle_checks import troubleshoot

    return troubleshoot.configuration(organization_id, core_keys)


def troubleshoot_vehicle(organization_id, vehicle_id):
    from cya.vehicle_checks import troubleshoot

    return troubleshoot.vehicle(organization_id, vehicle_id)


def troubleshoot_vehicle_ids_by_name(organization_id, names):
    from cya.vehicle_checks import troubleshoot

    return troubleshoot.vehicle_ids_by_name(organization_id, names)


def live_vehicle(organization_id, vehicle_id):
    from cya.vehicle_checks import live_authorizers

    return live_authorizers.vehicle(organization_id, vehicle_id)


def live_session_participant(user_id, organization_id, vehicle_id, session_id):
    from cya.vehicle_checks import live_authorizers

    return live_authorizers.session_participant(user_id, organization_id, vehicle_id, session_id)


def vehicle_crew(receipt, vehicle_id):
    from cya.vehicle_checks import crew_recipients

    return crew_recipients.vehicle_crew(receipt, vehicle_id)


def zone_change_spec(operation_id, old_zone, new_zone, effective_at, reason):
    from cya.schedules import zone_change

    return zone_change.ZoneChange(operation_id, old_zone, new_zone, effective_at, reason)


def zone_plan_zone_change(organization_id, change):
    from cya.schedules import zone_change

    return zone_change.plan_zone_change(organization_id, change)


def zone_apply_zone_change(organization_id, change):
    from cya.schedules import zone_change

    return zone_change.apply_zone_change(organization_id, change)


def zone_receipt_exists(organization_id, operation_id):
    from cya.schedules import zone_change

    return zone_change.receipt_exists(organization_id, operation_id)


def zone_later_revisions(organization_id, new_zone, effective_at):
    from cya.schedules import zone_change

    return zone_change.later_revisions(organization_id, new_zone, effective_at)


def vehicles(organization_id):
    """The organization's vehicles, unevaluated: callers keep their own filters and ordering."""
    from cya.checklists.models import Vehicle

    return Vehicle.objects.filter(organization_id=organization_id)


class VehicleRecord(NamedTuple):
    pk: object
    display_name: str
    number: str | None
    active: bool


def vehicle_records(organization_id, vehicle_ids=None, *, active_only=False, lock=False):
    """The agency's vehicles for maintenance, by name; ``lock`` holds the rows, in id order."""
    from cya.checklists.models import Vehicle

    rows = Vehicle.objects.filter(organization_id=organization_id)
    if vehicle_ids is not None:
        rows = rows.filter(pk__in={str(value) for value in vehicle_ids})
    if active_only:
        rows = rows.filter(active=True)
    if lock:
        rows = rows.select_for_update().order_by("pk")
    else:
        rows = rows.order_by("display_name", "pk")
    return [VehicleRecord(*row) for row in rows.values_list(*VehicleRecord._fields)]


class LatestReading(NamedTuple):
    value: object
    unit: str
    at: object
    performed_at: object = None
    recorded_at: object = None


def vehicle_latest_readings(organization_id, vehicle_ids):
    """{vehicle id: {"odometer" or "hours": its newest effective reading}}, in two queries."""
    from cya.odometer.models import EngineHoursEntry, OdometerEntry
    from cya.odometer.readings import latest_readings

    ids = [str(value) for value in vehicle_ids]
    found = {vehicle_id: {} for vehicle_id in ids}
    for vehicle_id, row in latest_readings(OdometerEntry, organization_id, ids).items():
        found[vehicle_id]["odometer"] = LatestReading(
            row.value, row.unit, row.seq_at, row.performed_at, row.recorded_at
        )
    for vehicle_id, row in latest_readings(EngineHoursEntry, organization_id, ids).items():
        found[vehicle_id]["hours"] = LatestReading(
            row.value, "engine_hours", row.seq_at, row.performed_at, row.recorded_at
        )
    return found


def vehicle_readings_history(*args, **options):
    from cya.odometer.history import readings_history

    return readings_history(*args, **options)


def vehicle_reading_changes_after(organization_id, vehicle_ids, instant, *, kind=None):
    from cya.odometer.history import changed_vehicles_after

    return changed_vehicles_after(organization_id, vehicle_ids, instant, kind=kind)


class VehicleProblem(NamedTuple):
    pk: str
    vehicle_id: str
    summary: str
    reported_at: object
    status: str
    vehicle_name: str


def vehicle_problems(organization_id, *, vehicle_id=None, problem_ids=None, every_vehicle=False):
    """A vehicle's open problems, every vehicle's, or those with these ids, newest first (MWK-7).

    Every user of the agency may view its problems. An agency without Ambulance checks has none
    to show, even those from when it had the module.
    """
    from cya.deficiencies.models import DeficiencyProjection
    from cya.inspections.workflow_views import STATUS_LABELS

    if not module_is_subscribed(VEHICLE_CHECKS):
        return []
    # The shared deficiency table may also contain asset problems. These Vehicle checks
    # projections remain vehicle-only even when a caller supplies explicit problem IDs.
    rows = DeficiencyProjection.objects.filter(
        organization_id=organization_id, deficiency__vehicle_id__isnull=False
    )
    if problem_ids is None:
        rows = rows.filter(status__in=ACTIVE_STATUSES)
        if not every_vehicle:
            rows = rows.filter(deficiency__vehicle_id=vehicle_id)
    else:
        rows = rows.filter(deficiency_id__in={str(value) for value in problem_ids})
    return [
        VehicleProblem(
            str(row.deficiency_id),
            str(row.deficiency.vehicle_id),
            row.deficiency.summary,
            row.deficiency.reported_at,
            STATUS_LABELS.get(row.status, row.status),
            row.deficiency.vehicle.display_name,
        )
        for row in rows.select_related("deficiency__vehicle").order_by(
            "-deficiency__reported_at", "-deficiency_id"
        )
    ]


# Problems about an asset (EQC-11, issue #836), for the pages and work of Equipment maintenance. Whoever
# calls these has checked the person's right to see the problem; each command checks its own.


def asset_problem_list(request, organization_id, named_assets):
    from cya.inspections import asset_problems

    return asset_problems.listing(request, organization_id, named_assets)


def asset_problem(user, problem_id):
    """What the page of an asset's problem shows; None if there is none with this id."""
    from cya.inspections import asset_problems

    return asset_problems.problem(user, problem_id)


def asset_problem_summaries(organization_id, *, asset_id=None, problem_ids=None):
    """An asset's open problems, or those with these ids, newest first."""
    from cya.inspections import asset_problems

    return asset_problems.summaries(organization_id, asset_id=asset_id, problem_ids=problem_ids)


def asset_schedule_changed(organization_id, asset_id, *, horizon=None):
    """Bring what the asset owes up to date after its schedule or checklist changed (EQC-9), for
    what opens within ``horizon`` hours, or the usual ones."""
    from cya.obligations.asset_obligations import keep_up_to_date

    keep_up_to_date(organization_id, asset_id, horizon=horizon)


def asset_due_times(organization_id, asset_id, at, *, since, until):
    """What the asset owed for these due times, with what was exempt (EQC-12)."""
    from cya.obligations.asset_due import due_times

    return due_times(organization_id, asset_id, at, since=since, until=until)


def asset_check_history(organization_id, at, **filters):
    """The checks of assets as they were at ``at``, for a report (RPT-12)."""
    from cya.checks.asset_history import asset_checks

    return asset_checks(organization_id, at, **filters)


def asset_due_history(organization_id, at, **filters):
    """What assets owed and what was done for it, as it was at ``at``, for a report (RPT-12).

    None when that is more than ``limit`` stored rows, or too many changes of status.
    """
    from cya.maintenance.assets import TooManyStatusChanges
    from cya.obligations.asset_due import TooManyRows
    from cya.obligations.asset_history import asset_due

    try:
        return asset_due(organization_id, at, **filters)
    except (TooManyRows, TooManyStatusChanges):
        return None


def asset_due_states():
    """{state: its name} of an asset's due time in a report."""
    from cya.obligations.asset_history import STATES

    return dict(STATES)


def asset_problem_history(organization_id, at, **filters):
    """The problems of assets as they were at ``at``, for a report (RPT-12)."""
    from cya.deficiencies.asset_history import asset_problems

    return asset_problems(organization_id, at, **filters)


def asset_problem_statuses():
    """{status: its name} of a problem, in the order of its life."""
    from cya.inspections.workflow_views import STATUS_LABELS

    return dict(STATUS_LABELS)


def asset_change_effect(organization_id, asset_id, change, now):
    """What a change of the asset's schedule or checklist would do to what is owed (CFG-6)."""
    from cya.obligations.asset_effect import change_effect

    return change_effect(organization_id, asset_id, change, now)


def asset_problem_step_fields(step):
    from cya.inspections import asset_problems

    return asset_problems.step_fields(step)


def asset_problem_step(step, **values):
    """Take one step of an asset's problem; a DeficiencyError says why it was refused."""
    from cya.inspections import asset_problems

    return asset_problems.take_step(step, **values)


def asset_problem_saved(step):
    """What to say after a step was saved; None for a step that does not exist."""
    from cya.inspections import asset_problems

    return asset_problems.SAVED.get(step)


def asset_problem_choices(organization_id, now):
    """The categories and severity levels a report may name now."""
    from cya.inspections.workflows import report_options

    return report_options(organization_id, now)


def report_asset_problem(**values):
    from cya.deficiencies.asset_report import report_asset_problem as report

    return report(**values)


def asset_problem_error():
    """The exception with which a problem command refuses (code, status, path)."""
    from cya.deficiencies.service import DeficiencyError

    return DeficiencyError


def asset_problem_parts(request, context, *names):
    """{name: HTML} of parts that the pages of both kinds of problem show, rendered here because a
    module's templates do not include another module's."""
    from django.template.loader import render_to_string

    templates = {
        "styles": "inspections/inspection.css",
        "filters": "inspections/deficiency_filters.html",
        "pagination": "inspections/deficiency_pagination.html",
        "photos": "inspections/photos_panel.html",
        "photos_script": "inspections/photos.js",
    }
    return {name: render_to_string(templates[name], context, request) for name in names}


def asset_problem_photos(name, request, **values):
    """Answer a photo request about an asset's problem with the shared photo API (PHO-1 to PHO-9)."""
    from cya.deficiencies import photos_api

    view = {
        "photos": photos_api.photos,
        "image": photos_api.photo_image,
        "removals": photos_api.photo_removals,
        "purges": photos_api.photo_purges,
    }[name]
    return view(request, about_asset=True, **values)


def vehicle_current_readings(*args, **options):
    from cya.odometer.maintenance import current_readings

    return current_readings(*args, **options)


def vehicle_plan_readings(*args, **options):
    from cya.odometer.maintenance import plan_readings

    return plan_readings(*args, **options)


def vehicle_plan_invalidation(*args, **options):
    from cya.odometer.maintenance import plan_invalidation

    return plan_invalidation(*args, **options)


def vehicle_plan_correction(*args, **options):
    from cya.odometer.maintenance import plan_correction

    return plan_correction(*args, **options)


@_finds_nothing_uninstalled(dict)
def vehicle_labels(organization_id, vehicle_ids):
    """Display names for this agency's requested vehicle IDs, without exposing model relations."""
    from cya.checklists.models import Vehicle

    ids = {str(value) for value in vehicle_ids if value}
    if not ids:
        return {}
    return {
        str(vehicle_id): label
        for vehicle_id, label in Vehicle.objects.filter(
            organization_id=organization_id, pk__in=ids
        ).values_list("pk", "display_name")
    }


class VehicleContext(NamedTuple):
    pk: object
    display_name: str
    active: bool


@_finds_nothing_uninstalled(dict)
def vehicle_contexts(organization_id, vehicle_ids):
    """Batch display and active state for agency vehicles, without exposing model objects."""
    from cya.checklists.models import Vehicle

    ids = {str(value) for value in vehicle_ids if value}
    if not ids:
        return {}
    return {
        str(pk): VehicleContext(pk, label, active)
        for pk, label, active in Vehicle.objects.filter(
            organization_id=organization_id, pk__in=ids
        ).values_list("pk", "display_name", "active")
    }


@_finds_nothing_uninstalled(list)
def vehicle_options(organization_id, *, active_only=False, limit=None):
    """Ordered plain ID/label/active choices for Inventory forms."""
    from cya.checklists.models import Vehicle

    rows = Vehicle.objects.filter(organization_id=organization_id)
    if active_only:
        rows = rows.filter(active=True)
    rows = rows.order_by("display_name", "id")
    if limit is not None:
        rows = rows[:limit]
    return [
        VehicleContext(pk, label, active)
        for pk, label, active in rows.values_list("pk", "display_name", "active")
    ]


def inspection_items(organization_id):
    """The organization's inspection items, unevaluated."""
    from cya.checklists.models import Item

    return Item.objects.filter(organization_id=organization_id)


@_finds_nothing_uninstalled(dict)
def inspection_item_labels(organization_id, item_ids):
    """Names for this agency's requested inspection item IDs, scoped in one batch."""
    from cya.checklists.models import Item

    ids = {str(value) for value in item_ids if value}
    if not ids:
        return {}
    return {
        str(item_id): label
        for item_id, label in Item.objects.filter(
            organization_id=organization_id, pk__in=ids
        ).values_list("pk", "label")
    }


class InspectionItemContext(NamedTuple):
    pk: object
    label: str


@_finds_nothing_uninstalled(dict)
def inspection_item_contexts(organization_id, item_ids):
    """Batch plain ID/label values for agency inspection items."""
    from cya.checklists.models import Item

    ids = {str(value) for value in item_ids if value}
    if not ids:
        return {}
    return {
        str(pk): InspectionItemContext(pk, label)
        for pk, label in Item.objects.filter(
            organization_id=organization_id, pk__in=ids
        ).values_list("pk", "label")
    }


@_finds_nothing_uninstalled(bool)
def inspection_item_exists(organization_id, item_id):
    """Whether an inspection item ID belongs to the requested agency."""
    from cya.checklists.models import Item

    return Item.objects.filter(organization_id=organization_id, pk=item_id).exists()


def problems(organization_id):
    """The organization's problems (deficiencies), unevaluated."""
    from cya.deficiencies.models import Deficiency

    return Deficiency.objects.filter(organization_id=organization_id)


class ProblemContext(NamedTuple):
    """Small, organization-scoped problem data needed by Inventory integration journeys."""

    pk: str
    item_id: str | None
    vehicle_id: str | None
    summary: str
    vehicle_active: bool


class QuantityEvidence(NamedTuple):
    """The latest count and target for one linked quantity-check problem, or no evidence."""

    expected_quantity: int
    unit: str
    observed_quantity: int


@_finds_nothing_uninstalled(dict)
def problem_contexts(organization_id, problem_ids):
    """Batch the problem summary and link IDs Inventory may show; foreign IDs return nothing."""
    from cya.deficiencies.models import Deficiency

    ids = {str(value) for value in problem_ids if value}
    if not ids:
        return {}
    rows = list(
        Deficiency.objects.filter(organization_id=organization_id, pk__in=ids).values_list(
            "pk", "item_id", "vehicle_id", "summary"
        )
    )
    vehicles = vehicle_contexts(organization_id, [vehicle_id for _, _, vehicle_id, _ in rows])
    return {
        str(pk): ProblemContext(
            pk=str(pk),
            item_id=str(item_id) if item_id else None,
            vehicle_id=str(vehicle_id) if vehicle_id else None,
            summary=summary,
            vehicle_active=bool(
                vehicle_id and vehicles.get(str(vehicle_id)) and vehicles[str(vehicle_id)].active
            ),
        )
        for pk, item_id, vehicle_id, summary in rows
    }


@_finds_nothing_uninstalled(lambda: None)
def problem_quantity_evidence(organization_id, problem_id, item_id, vehicle_id):
    """Return plain quantity evidence for a linked problem; Inventory never follows its FKs."""
    from cya.deficiencies.models import DeficiencyEvidence

    found = (
        DeficiencyEvidence.objects.filter(
            organization_id=organization_id,
            deficiency_id=problem_id,
            check_record__item_id=item_id,
            check_record__vehicle_id=vehicle_id,
            check_record__quantity__isnull=False,
        )
        .select_related(
            "check_record__item_requirement_version",
            "check_record__item_def",
            "check_record__kit_definition_item",
        )
        .order_by("-recorded_at", "-id")
        .first()
    )
    if found is None:
        return None
    check = found.check_record
    content = check.item_requirement_version or check.item_def or check.kit_definition_item
    if content is None or content.kind != "QUANTITY" or content.expected_quantity is None:
        return None
    return QuantityEvidence(
        expected_quantity=content.expected_quantity,
        unit=(content.unit or "").strip(),
        observed_quantity=check.quantity,
    )


def problem_evidence(organization_id):
    """The organization's vehicle-problem evidence rows, unevaluated."""
    from cya.deficiencies.models import DeficiencyEvidence

    return DeficiencyEvidence.objects.filter(
        organization_id=organization_id,
        deficiency__vehicle_id__isnull=False,
    )
