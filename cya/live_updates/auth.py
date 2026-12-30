"""Current signed-cookie identity and per-vehicle authorization for WebSockets."""

import logging
import time
from contextlib import contextmanager

from channels.db import database_sync_to_async
from django.conf import settings

from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY, _is_uuid
from cya.accounts.models import User
from cya.routing.context import use_agency
from cya.routing.middleware import agency_for_session
from cya.routing.models import Agency
from cya.routing.registries import registered_hooks
from cya.routing.schema import SchemaBehind, request_lease, require_current_schema
from cya.shell.navigation import ALL_ROLES, roles_for

logger = logging.getLogger(__name__)

SOCKET_ROUTE = "vehicle-live-updates"
ASSET_SOCKET_ROUTE = "asset-live-updates"


def _authorizer(name):
    """The module's live-update authorizer called *name*, or None.

    Fails closed: an authorizer that is not registered or cannot be loaded is None, which every
    caller answers with a refusal. It never raises past the refusal and never grants access. Any
    failure while loading a registered authorizer counts (a missing module, a syntax error, an
    error while the module initializes); only the loading is covered, so an exception raised when
    a loaded authorizer runs still propagates as before.
    """
    try:
        return registered_hooks("LIVE_UPDATE_AUTHORIZERS").get(name)
    except Exception:
        logger.exception("live-update authorizer %s could not be loaded", name)
        return None


def _active_socket_access(session, vehicle_id):
    user_id = session.get(SESSION_USER_KEY)
    auth_time = session.get(SESSION_AUTH_TIME_KEY)
    if not _is_uuid(user_id) or type(auth_time) is not int:
        return None
    age = time.time() - auth_time
    if not -60 <= age <= settings.CYA_SESSION_MAX_AGE:
        return None
    return _current_access(user_id, vehicle_id, auth_time)


def _current_access(user_id, subject_id, auth_time, *, subject_kind="vehicle"):
    """Recheck account, current roles, subject visibility and session age in the database."""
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
    if subject_kind == "asset":
        authorize = _authorizer("asset")
        allowed = (
            authorize(user, str(user.organization_id), subject_id)
            if authorize is not None
            else False
        )
    elif subject_kind == "vehicle":
        authorize = _authorizer("vehicle")
        allowed = (
            authorize(str(user.organization_id), subject_id) if authorize is not None else False
        )
    else:
        return None
    if not allowed:
        return None
    return str(user.pk), str(user.organization_id)


def _session_participant(user_id, organization_id, vehicle_id, session_id):
    """Whether the user is a recorded participant of this session on this vehicle.

    The rule the checklist API applies to session_id (cya.attention.api._session): only a
    participant may read a session's rows, so only a participant's socket joins its group
    (SPEC 8.3.0 §17.3).
    """
    authorize = _authorizer("session_participant")
    if authorize is None:
        return False
    return authorize(user_id, organization_id, vehicle_id, session_id)


# Each callback receives the socket's agency Selection and enters it itself: Django keeps
# connections thread-critical, so an agency selected in async code would not reach this thread
# (cya.routing.context, issue #363).


@database_sync_to_async
def socket_agency(session):
    """The socket's agency Selection from its session, or None (cya.routing.middleware)."""
    selection, _refused = agency_for_session(session)
    return selection


def _socket_module_available(agency_id, route_name=SOCKET_ROUTE):
    """Whether the agency has the module of the live-update socket (SPEC 16.0.0 TEN-7)."""
    from cya.routing.modules import CORE, agency_modules, has_module, route_module

    module = route_module(route_name)
    return module is not None and (module == CORE or has_module(agency_modules(agency_id), module))


@contextmanager
def _agency_work(agency, route_name=SOCKET_ROUTE):
    """Hold the agency's request lease (TEN-11) around a callback's agency database work.

    Yields False, and runs no agency query, when the agency's routing row is gone, the agency is
    fenced (read under the lease) or its database is behind this release's migrations. Raising
    the fence waits for every lease, so no callback's database work overlaps a migration
    (cya.routing.schema). WebSockets do not pass through the HTTP middleware, so the schema check
    is made here as well.
    """
    if not agency.routed:  # only the test runner's agency: no routing row, migrated by the runner
        with use_agency(agency.agency_id, agency.database_name):
            yield _socket_module_available(agency.agency_id, route_name)
        return
    with request_lease(agency.agency_id) as live:
        if live is None:
            yield False
            return
        # Read under the lease: an agency that is no longer active (suspended, offboarding under
        # TEN-14 or closed) has its sockets refused at connect and closed at their next recheck.
        if not Agency.objects.filter(pk=agency.agency_id, state=Agency.ACTIVE).exists():
            yield False
            return
        # SPEC 16.0.0 TEN-7 (issue #541): the socket's module, read at each recheck too.
        if not _socket_module_available(agency.agency_id, route_name):
            yield False
            return
        maintenance, generation = live
        with use_agency(agency.agency_id, agency.database_name):
            try:
                require_current_schema(agency.agency_id, maintenance, generation)
            except SchemaBehind:
                yield False
                return
            yield True


def _session_usable(session):
    """The session checks that need no query, so an unusable session is refused without one."""
    user_id = session.get(SESSION_USER_KEY)
    auth_time = session.get(SESSION_AUTH_TIME_KEY)
    if not _is_uuid(user_id) or type(auth_time) is not int:
        return False
    return -60 <= time.time() - auth_time <= settings.CYA_SESSION_MAX_AGE


@database_sync_to_async
def session_participant(agency, user_id, organization_id, vehicle_id, session_id):
    with _agency_work(agency) as open_:
        return open_ and _session_participant(user_id, organization_id, vehicle_id, session_id)


@database_sync_to_async
def socket_access(agency, session, vehicle_id, *, subject_kind="vehicle"):
    if not _session_usable(session):
        return None
    route = ASSET_SOCKET_ROUTE if subject_kind == "asset" else SOCKET_ROUTE
    with _agency_work(agency, route) as open_:
        if not open_:
            return None
        user_id = session.get(SESSION_USER_KEY)
        auth_time = session.get(SESSION_AUTH_TIME_KEY)
        if not _is_uuid(user_id) or type(auth_time) is not int:
            return None
        age = time.time() - auth_time
        if not -60 <= age <= settings.CYA_SESSION_MAX_AGE:
            return None
        return _current_access(user_id, vehicle_id, auth_time, subject_kind=subject_kind)


@database_sync_to_async
def socket_access_still_valid(
    agency, user_id, organization_id, vehicle_id, auth_time, *, subject_kind="vehicle"
):
    # A fenced agency's sockets are closed at their next reauthorization and refused at connect.
    route = ASSET_SOCKET_ROUTE if subject_kind == "asset" else SOCKET_ROUTE
    with _agency_work(agency, route) as open_:
        if not open_:
            return False
        access = _current_access(user_id, vehicle_id, auth_time, subject_kind=subject_kind)
    return access == (str(user_id), str(organization_id))


# View-as (TEN-15, #417): the socket is the system administrator's, bound to one access. It is
# authorized as the target user's own socket would be, read through the read-only agency
# connection, and only while the access is open and the administrator, the target and the agency
# all still qualify (troubleshoot.check_view_as ends the access when one does not).


def _view_as_access(context, vehicle_id, *, subject_kind="vehicle"):
    from cya.routing import troubleshoot
    from cya.routing import troubleshoot_read as read

    route = ASSET_SOCKET_ROUTE if subject_kind == "asset" else SOCKET_ROUTE
    if not _socket_module_available(context.agency_id, route):
        return None

    try:
        with read.agency_reader(context.agency_id):
            access = _current_access(
                context.target_user_id, vehicle_id, time.time(), subject_kind=subject_kind
            )
    except read.AgencyUnavailable:
        access = None
    # check_view_as runs whatever the target check found (#433 7449982931): it is the step that
    # ends the access, recording how, when the target or the agency has stopped qualifying. A
    # failed target check that returned first would close the socket and leave the access open.
    qualifies = troubleshoot.check_view_as(context.access_id, context.administrator_id)
    if access is None or access[0] != context.target_user_id or qualifies is None:
        return None
    # The routing access is read last (SPEC 12.2.1, #433 7449535369 and 7449711316): after every
    # other check, one read confirms that this access is still open and unexpired, so an access
    # that ends while any earlier step runs fails this check instead of passing it.
    from django.utils import timezone

    from cya.routing.context import ROUTING_ALIAS
    from cya.routing.models import TroubleshootAccess

    still_open = (
        TroubleshootAccess.objects.using(ROUTING_ALIAS)
        .filter(pk=context.access_id, end__isnull=True, expires_at__gt=timezone.now())
        .exists()
    )
    return access if still_open else None


@database_sync_to_async
def view_as_access(context, vehicle_id, *, subject_kind="vehicle"):
    """(target id, organization id) while the target may read the subject, else None."""
    return _view_as_access(context, vehicle_id, subject_kind=subject_kind)


@database_sync_to_async
def view_as_participant(context, organization_id, vehicle_id, session_id):
    from cya.routing import troubleshoot_read as read

    try:
        with read.agency_reader(context.agency_id):
            return _session_participant(
                context.target_user_id, organization_id, vehicle_id, session_id
            )
    except read.AgencyUnavailable:
        return False
