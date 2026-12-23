"""Public integration hooks for the Vehicle checks module."""

from __future__ import annotations

# Re-exported for the shared stored-file code (issue #737), which reaches Ambulance checks only here.
from cya.deficiencies.models import (  # noqa: F401
    DeficiencyLock,
    DeficiencyPhoto,
    DeficiencyPhotoEvent,
    DeficiencyProjection,
    PhotoPurgeDelivery,
)
from cya.deficiencies.transitions import (  # noqa: F401
    ACTIVE_STATUSES,
    CLOSED_ADMINISTRATOR,
    CLOSED_UNVERIFIABLE,
    CLOSED_VERIFIED,
)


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


def zone_current_revisions(organization_id):
    from cya.schedules import zone_change

    return zone_change.current_revisions(organization_id)


def zone_later_revisions(current, effective_at):
    from cya.schedules import zone_change

    return zone_change.later_revisions(current, effective_at)


def vehicles(organization_id):
    """The organization's vehicles, unevaluated: callers keep their own filters and ordering."""
    from cya.checklists.models import Vehicle

    return Vehicle.objects.filter(organization_id=organization_id)


def inspection_items(organization_id):
    """The organization's inspection items, unevaluated."""
    from cya.checklists.models import Item

    return Item.objects.filter(organization_id=organization_id)


def problems(organization_id):
    """The organization's problems (deficiencies), unevaluated."""
    from cya.deficiencies.models import Deficiency

    return Deficiency.objects.filter(organization_id=organization_id)


def problem_evidence(organization_id):
    """The organization's problem evidence rows, unevaluated."""
    from cya.deficiencies.models import DeficiencyEvidence

    return DeficiencyEvidence.objects.filter(organization_id=organization_id)
