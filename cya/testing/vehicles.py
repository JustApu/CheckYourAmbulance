"""Synthetic vehicle fixtures for tests of modules that use shared vehicle identity."""

from uuid import uuid4


def create_vehicle(*, organization, user, vin, display_name, number=None):
    """Create a vehicle through the audited public command and return its id."""
    from cya.operations.vehicles import create_vehicle as create

    result = create(
        organization_id=str(organization.pk),
        actor_id=str(user.pk),
        operation_id=str(uuid4()),
        correlation_id=str(uuid4()),
        request_attempt_id=str(uuid4()),
        vin=vin,
        display_name=display_name,
        number=number,
    )
    return result.body["vehicle_id"]


def set_vehicle_active(*, organization, user, vehicle_id, active):
    """Set activity through the audited public command and return its result."""
    from cya.operations.vehicles import set_vehicle_active as set_active

    return set_active(
        organization_id=str(organization.pk),
        actor_id=str(user.pk),
        operation_id=str(uuid4()),
        correlation_id=str(uuid4()),
        request_attempt_id=str(uuid4()),
        vehicle_id=str(vehicle_id),
        active=active,
    )
