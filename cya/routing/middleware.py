"""Select the request's agency before any other middleware or view reads agency data (TEN-4).

The agency comes from the session (SESSION_AGENCY_KEY), which agency sign-in sets from the verified
domain of the signed-in identity (#365, TEN-5). A session without it (signed out, or from before
#365) uses the deployment's one active agency when there is exactly one. A session naming an agency that is not active in the routing database is cleared and the
request refused (403); with no usable agency at all the request fails closed with 503.

An offboarding agency (TEN-14, issue #335 part B) is selected only until its drop's due instant,
and its requests reach the agency database through a read-only connection that screens each
statement; cya.view_as.offboarding then admits only its Administrators, read-only. Signing out is
admitted for any user, still through the read-only connection: the sign-out is recorded in the
routing audit log (cya.accounts.signin.record_offboarding), not in the agency database.

The middleware is synchronous only (sync_capable, not async_capable) and runs after the session
middleware (signed cookies, no database). Under ASGI, Django then runs it and the synchronous
middleware and views after it in one thread, so the connection installed by use_agency is the one
the view uses (issue #363, plan revision 3). cya.routing.checks fails if an async-only middleware
is placed after it.
"""

import uuid
from contextlib import contextmanager

from django.http import HttpResponse

from cya.routing import names
from cya.routing.context import Selection, selected, use_agency
from cya.routing.models import Agency
from cya.routing.schema import SchemaBehind, request_lease, require_current_schema

SESSION_AGENCY_KEY = "cya_agency_id"
# Requests to exactly these paths use the routing database only (the contact intake, TEN-16).
# An exact match, not a prefix, so that a route added later is never routing-only by accident.
ROUTING_ONLY_PATHS = frozenset({"/intake/contact/"})
# Agency sign-in starts and completes with no agency selected: the callback chooses the agency from
# the verified identity (cya.accounts.signin.agency_for_identity) and selects it itself, through
# agency_request. A session's earlier agency never applies to them.
AGENCY_FREE_PATHS = frozenset({"/auth/login/", "/auth/callback/"})
# Signing out of an offboarding agency records the sign-out, so it is not read-only (TEN-14).
SIGN_OUT_PATH = "/auth/logout/"


class AgencyUnavailable(RuntimeError):
    """The agency is fenced, behind its schema, or its routing row went away (TEN-11)."""


class SelectionChanged(AgencyUnavailable):
    """The agency's state no longer matches the selection once the lease is held (TEN-14).

    Raised before the block runs, so the caller may select the agency again and retry: an agency
    selected as active that has since started offboarding then gets the offboarding selection.
    """


def the_active_agency():
    """The one active agency, or None when there is not exactly one."""
    agencies = list(Agency.objects.filter(state=Agency.ACTIVE)[:2])
    return agencies[0] if len(agencies) == 1 else None


def _pair_ok(agency):
    """A routing row is used only if its name is the TEN-4 name of its id."""
    try:
        names.matching(agency.pk, agency.database_name)
    except (names.InvalidDatabaseName, ValueError):
        return False
    return True


def _canonical(value):
    if not isinstance(value, str):
        return None
    try:
        return value if str(uuid.UUID(value)) == value else None
    except ValueError:
        return None


def _offboarding_id(agency_id, now=None):
    """The open offboarding's id while its drop is not yet due, else None (TEN-14)."""
    from django.utils import timezone

    from cya.routing.offboarding import open_offboarding

    record = open_offboarding(agency_id)
    if record is None or record.drop_due_at <= (now or timezone.now()):
        return None
    return str(record.pk)


def selection_for_agency(agency, *, allow_offboarding=False):
    """The routed Selection for an active routing row, or None if its name does not match.

    With allow_offboarding (agency sign-in, TEN-14), an offboarding agency whose drop is not yet
    due is selected too, with its offboarding_id set.
    """
    offboarding_id = None
    if agency.state == Agency.OFFBOARDING and allow_offboarding:
        offboarding_id = _offboarding_id(agency.pk)
        if offboarding_id is None:
            return None
    elif agency.state != Agency.ACTIVE:
        return None
    if not _pair_ok(agency):
        return None
    return Selection(
        str(agency.pk),
        agency.database_name,
        agency.maintenance,
        agency.schema_generation,
        routed=True,
        offboarding_id=offboarding_id,
    )


def _selection_current(selection):
    """Whether the agency's state, read under the request lease, still matches the selection.

    Starting, cancelling and ending an offboarding each change routing_agency.state, which waits
    for the lease, so the state and open offboarding read here hold until the block ends
    (connections are READ COMMITTED). An active selection needs an ACTIVE agency; an offboarding
    one needs the same open offboarding, not yet due.
    """
    from django.db import connections

    from cya.routing.context import ROUTING_ALIAS

    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute(
            "SELECT state FROM routing_agency WHERE id = %s LOCK IN SHARE MODE",
            [selection.agency_id],
        )
        row = cursor.fetchone()
    if row is None:
        return False
    if selection.offboarding_id is None:
        return row[0] == Agency.ACTIVE
    return (
        row[0] == Agency.OFFBOARDING
        and _offboarding_id(selection.agency_id) == selection.offboarding_id
    )


@contextmanager
def agency_request(selection):
    """Run the block in the selected agency as a request does (TEN-4, TEN-11).

    A routed selection holds a shared lease on the agency's routing row for the whole block, and
    the block runs only if the agency is not fenced and its schema is current; otherwise
    AgencyUnavailable is raised before it starts. Synchronous only, like use_agency.

    An offboarding selection's connection is always read-only and screens each statement
    (TEN-14), sign-in and sign-out included: they record themselves in the routing audit log
    (cya.accounts.signin.record_offboarding). If the agency's state changed after it was
    selected, SelectionChanged is raised before the block starts.
    """
    read_only = selection.offboarding_id is not None
    if selection.maintenance:
        raise AgencyUnavailable("agency is in maintenance")
    if not selection.routed:
        # Only the test runner's agency: no routing row to lease, and the runner migrated it.
        with use_agency(selection.agency_id, selection.database_name):
            yield
        return
    # TEN-11: the lease is held until the block ends, so raising the fence waits for it; the
    # fence is read again under the lease.
    with request_lease(selection.agency_id) as live:
        if live is None:  # the routing row went away after it was read
            raise AgencyUnavailable("agency routing row is gone")
        if not _selection_current(selection):
            raise SelectionChanged("agency state changed after it was selected")
        maintenance, generation = live
        with use_agency(
            selection.agency_id,
            selection.database_name,
            read_only=read_only,
            guard_statements=read_only,
        ):
            try:
                require_current_schema(selection.agency_id, maintenance, generation)
            except SchemaBehind:
                # This agency waits for its migration; other agencies are unaffected.
                raise AgencyUnavailable("agency schema is behind") from None
            yield


def agency_for_session(session):
    """The Selection for a session; None if it names no usable agency. Synchronous only.

    Returns (selection, refused): refused is True when the session named an agency that is not
    an active routing entry, or an offboarding one whose drop is due, so the caller clears the
    session.
    """
    named = session.get(SESSION_AGENCY_KEY) if session is not None else None
    if named is not None:
        agency_id = _canonical(named)
        agency = (
            Agency.objects.filter(
                pk=agency_id, state__in=[Agency.ACTIVE, Agency.OFFBOARDING]
            ).first()
            if agency_id
            else None
        )
        if agency is None:
            return None, True
        selection = selection_for_agency(agency, allow_offboarding=True)
        if selection is None:
            return None, True
        return selection, False
    already = selected()
    if already is not None:
        # Only under the test runner's selection: production work starts with none selected.
        return already, False
    agency = the_active_agency()
    if agency is None or not _pair_ok(agency):
        return None, False
    return Selection(
        str(agency.pk),
        agency.database_name,
        agency.maintenance,
        agency.schema_generation,
        routed=True,
    ), False


def _upgrading():
    return HttpResponse(
        "Agency being upgraded. Try again shortly.",
        status=503,
        content_type="text/plain; charset=utf-8",
    )


class AgencyMiddleware:
    sync_capable = True
    async_capable = False

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # View-as ignores any agency id in the administrator's session. Resolve and hold the
        # same checked read-only lease used by the approved troubleshooting reader.
        from cya.view_as.context import current as current_view_as

        view_as = current_view_as()
        if view_as is not None:
            # Aliased: a bare import would make AgencyUnavailable local to the whole method and
            # break the `except AgencyUnavailable` of the ordinary path below (UnboundLocalError).
            from cya.routing.troubleshoot_read import AgencyUnavailable as ReaderUnavailable
            from cya.routing.troubleshoot_read import agency_reader

            try:
                with agency_reader(view_as.agency_id):
                    request.cya_agency_id = view_as.agency_id
                    return self.get_response(request)
            except ReaderUnavailable:
                return _upgrading()
        if getattr(request, "cya_system_admin_route", False):
            # A system administrator has no agency context. Their routes access routing
            # records only and must not acquire the deployment's default agency.
            return self.get_response(request)
        if request.path_info in ROUTING_ONLY_PATHS:
            # The contact intake (TEN-16) writes routing records only, for no agency and no user.
            request.cya_routing_only_route = True
            return self.get_response(request)
        if request.path_info in AGENCY_FREE_PATHS:
            return self.get_response(request)
        # A selection made stale by an offboarding start, cancellation or drop (SelectionChanged,
        # raised before the view runs) is made once more from the session.
        started = False
        for last_try in (False, True):
            selection, refused = agency_for_session(getattr(request, "session", None))
            if refused:
                request.session.flush()
                return HttpResponse(
                    "Agency not available.", status=403, content_type="text/plain; charset=utf-8"
                )
            if selection is None:
                return HttpResponse(
                    "Service not configured.",
                    status=503,
                    content_type="text/plain; charset=utf-8",
                )
            try:
                with agency_request(selection):
                    request.cya_agency_id = selection.agency_id
                    request.cya_offboarding_id = selection.offboarding_id
                    started = True
                    return self.get_response(request)
            except SelectionChanged:
                if started or last_try:
                    return _upgrading()
            except AgencyUnavailable:
                return _upgrading()
