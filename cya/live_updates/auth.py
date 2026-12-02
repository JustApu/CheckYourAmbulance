"""Current signed-cookie identity and per-vehicle authorization for WebSockets."""

import time

from channels.db import database_sync_to_async
from django.conf import settings

from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY, _is_uuid
from cya.accounts.models import User
from cya.checklists.models import Vehicle
from cya.routing.context import use_agency
from cya.routing.middleware import agency_for_session
from cya.routing.schema import fenced
from cya.shell.navigation import ALL_ROLES, roles_for


def _active_socket_access(session, vehicle_id):
    user_id = session.get(SESSION_USER_KEY)
    auth_time = session.get(SESSION_AUTH_TIME_KEY)
    if not _is_uuid(user_id) or type(auth_time) is not int:
        return None
    age = time.time() - auth_time
    if not -60 <= age <= settings.CYA_SESSION_MAX_AGE:
        return None
    return _current_access(user_id, vehicle_id, auth_time)


def _current_access(user_id, vehicle_id, auth_time):
    """Recheck account, current roles, vehicle ownership and session age in the database."""
    if time.time() - auth_time > settings.CYA_SESSION_MAX_AGE:
        return None
    user = (
        User.objects.select_related("organization")
        .filter(pk=user_id, active=True, organization__active=True)
        .first()
    )
    if user is None:
        return None
    if not roles_for(user) & ALL_ROLES:
        return None
    if not Vehicle.objects.filter(
        pk=vehicle_id, organization_id=user.organization_id, active=True
    ).exists():
        return None
    return str(user.pk), str(user.organization_id)


def _session_participant(user_id, organization_id, vehicle_id, session_id):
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


# Each callback receives the socket's agency Selection and enters it itself: Django keeps
# connections thread-critical, so an agency selected in async code would not reach this thread
# (cya.routing.context, issue #363).


@database_sync_to_async
def socket_agency(session):
    """The socket's agency Selection from its session, or None (cya.routing.middleware)."""
    selection, _refused = agency_for_session(session)
    return selection


@database_sync_to_async
def session_participant(agency, user_id, organization_id, vehicle_id, session_id):
    if fenced(agency.agency_id):
        return False
    with use_agency(agency.agency_id, agency.database_name):
        return _session_participant(user_id, organization_id, vehicle_id, session_id)


@database_sync_to_async
def socket_access(agency, session, vehicle_id):
    # The session checks come first, so an unusable session is refused without a query.
    with use_agency(agency.agency_id, agency.database_name):
        access = _active_socket_access(session, vehicle_id)
    if access is None or fenced(agency.agency_id):
        return None
    return access


@database_sync_to_async
def socket_access_still_valid(agency, user_id, organization_id, vehicle_id, auth_time):
    # Each callback re-reads the TEN-11 fence; a fenced agency's sockets are closed at their next
    # reauthorization and refused at connect (cya.routing.schema).
    if fenced(agency.agency_id):
        return False
    with use_agency(agency.agency_id, agency.database_name):
        access = _current_access(user_id, vehicle_id, auth_time)
    return access == (str(user_id), str(organization_id))
