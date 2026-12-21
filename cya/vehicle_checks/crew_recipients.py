"""The people a VEHICLE_CREW notification names (SPEC 15.4 ASG-7)."""


def vehicle_crew(receipt, vehicle_id):
    """The person ids of the vehicle's current crew when the receipt's event was recorded."""
    from cya.operations.assignments import current_crew

    crew = current_crew(str(receipt.organization_id), str(vehicle_id), at=receipt.recorded_at)
    return [a.person_id for a in crew]
