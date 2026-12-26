"""Vehicles and their readings, as Ambulance checks keeps them (SPEC 19.0.0 MNT-9, issue #805).

Core reaches them only through the VEHICLE_RECORDS hooks (docs/modules.md).
"""

from cya.routing.registries import registered_hooks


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
