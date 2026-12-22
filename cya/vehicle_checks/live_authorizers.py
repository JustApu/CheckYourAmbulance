"""Ambulance checks' answers to the live-update socket's authorization (SPEC 8.3.0 §17.3).

Core's `cya.live_updates.auth` asks these through the LIVE_UPDATE_AUTHORIZERS hook while it holds
the agency's request lease, in the thread and agency context of the socket callback. Each one is a
single read of the agency database.
"""


def vehicle(organization_id, vehicle_id):
    """Whether the active vehicle is in that organization."""
    from cya.checklists.models import Vehicle

    return Vehicle.objects.filter(
        pk=vehicle_id, organization_id=organization_id, active=True
    ).exists()


def session_participant(user_id, organization_id, vehicle_id, session_id):
    """Whether the user is a recorded participant of this session on this vehicle.

    The rule the checklist API applies to session_id (cya.attention.api._session): only a
    participant may read a session's rows, so only a participant's socket joins its group
    (SPEC 8.3.0 §17.3).
    """
    from cya.inspections.models import InspectionSession, SessionParticipant

    return SessionParticipant.objects.filter(
        session__in=InspectionSession.objects.filter(
            organization_id=organization_id, vehicle_id=vehicle_id, pk=session_id
        ),
        user_id=user_id,
    ).exists()
