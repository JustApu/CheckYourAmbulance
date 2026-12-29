"""Vehicles and their readings, as Ambulance checks keeps them (SPEC 19.0.0 MNT-9, issue #805).

Core reaches them only through the VEHICLE_RECORDS hooks (docs/modules.md).
"""

from cya.core.audit_commands import CommandRefused
from cya.routing.registries import registered_hooks


class ReadingRefused(CommandRefused):
    """A reading that may not be written: the kind or field it is about, and what was found."""

    def __init__(self, reason_code, field=None, detail=None):
        super().__init__(reason_code)
        self.field = field
        self.detail = detail


def vehicles(organization_id, vehicle_ids=None, *, active_only=False, lock=False):
    """The agency's vehicles by name, or those with these ids. ``lock`` holds their rows."""
    return registered_hooks("VEHICLE_RECORDS")["vehicles"](
        organization_id, vehicle_ids, active_only=active_only, lock=lock
    )


def latest_readings(organization_id, vehicle_ids):
    """{vehicle id: {"odometer" or "hours": its newest effective reading (value, unit, at)}}.

    Every id asked for is in the result. The number of queries does not depend on how many.
    """
    return registered_hooks("VEHICLE_RECORDS")["latest_readings"](organization_id, vehicle_ids)


def plan_readings(organization_id, actor_user_id, vehicle_id, readings, **options):
    """What adding these readings writes; for a command that holds the vehicle's row (MTR-1)."""
    return registered_hooks("VEHICLE_RECORDS")["plan_readings"](
        organization_id, actor_user_id, vehicle_id, readings, **options
    )


def plan_correction(organization_id, actor_user_id, vehicle_id, kind, root_id, **options):
    """What correcting one's own maintenance reading writes; same terms as plan_readings()."""
    return registered_hooks("VEHICLE_RECORDS")["plan_correction"](
        organization_id, actor_user_id, vehicle_id, kind, root_id, **options
    )


def plan_invalidation(organization_id, actor_user_id, vehicle_id, kind, root_id, **options):
    """What invalidating another user's maintenance reading writes (ODO-5)."""
    return registered_hooks("VEHICLE_RECORDS")["plan_invalidation"](
        organization_id, actor_user_id, vehicle_id, kind, root_id, **options
    )


def current_readings(organization_id, root_ids):
    """{kind: {reading id: what it says now}}; an invalidated reading is absent (AC-59(5))."""
    return registered_hooks("VEHICLE_RECORDS")["current_readings"](organization_id, root_ids)


def problems(organization_id, *, vehicle_id=None, problem_ids=None, every_vehicle=False):
    """A vehicle's or every vehicle's open problems, or those with these ids; newest first (MWK-7).

    Every user of the agency may view them. There are none without Ambulance checks.
    """
    return registered_hooks("VEHICLE_RECORDS")["problems"](
        organization_id,
        vehicle_id=vehicle_id,
        problem_ids=problem_ids,
        every_vehicle=every_vehicle,
    )


def readings_history(organization_id, vehicle_id, **options):
    """A vehicle's readings of one kind with where each came from and what became of it (MTR-4)."""
    return registered_hooks("VEHICLE_RECORDS")["readings_history"](
        organization_id, vehicle_id, **options
    )


def reading_changes_after(organization_id, vehicle_ids, instant, *, kind=None):
    """Vehicle ids with any reading entry or decision recorded after ``instant`` (MAL-3)."""
    return registered_hooks("VEHICLE_RECORDS")["reading_changes_after"](
        organization_id, vehicle_ids, instant, kind=kind
    )
