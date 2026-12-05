"""Select the request's agency before any other middleware or view reads agency data (TEN-4).

The agency comes from the session (SESSION_AGENCY_KEY), which agency sign-in sets from the verified
domain of the signed-in identity (#365, TEN-5). A session without it (signed out, or from before
#365) uses the deployment's one active agency when there is exactly one. A session naming an agency that is not active in the routing database is cleared and the
request refused (403); with no usable agency at all the request fails closed with 503.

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


class AgencyUnavailable(RuntimeError):
    """The agency is fenced, behind its schema, or its routing row went away (TEN-11)."""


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


def selection_for_agency(agency):
    """The routed Selection for an active routing row, or None if its name does not match."""
    if agency.state != Agency.ACTIVE or not _pair_ok(agency):
        return None
    return Selection(
        str(agency.pk),
        agency.database_name,
        agency.maintenance,
        agency.schema_generation,
        routed=True,
    )


@contextmanager
def agency_request(selection):
    """Run the block in the selected agency as a request does (TEN-4, TEN-11).

    A routed selection holds a shared lease on the agency's routing row for the whole block, and
    the block runs only if the agency is not fenced and its schema is current; otherwise
    AgencyUnavailable is raised before it starts. Synchronous only, like use_agency.
    """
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
        maintenance, generation = live
        with use_agency(selection.agency_id, selection.database_name):
            try:
                require_current_schema(selection.agency_id, maintenance, generation)
            except SchemaBehind:
                # This agency waits for its migration; other agencies are unaffected.
                raise AgencyUnavailable("agency schema is behind") from None
            yield


def agency_for_session(session):
    """The Selection for a session; None if it names no usable agency. Synchronous only.

    Returns (selection, refused): refused is True when the session named an agency that is not
    an active routing entry, so the caller clears the session.
    """
    named = session.get(SESSION_AGENCY_KEY) if session is not None else None
    if named is not None:
        agency_id = _canonical(named)
        agency = (
            Agency.objects.filter(pk=agency_id, state=Agency.ACTIVE).first() if agency_id else None
        )
        if agency is None or not _pair_ok(agency):
            return None, True
        return Selection(
            str(agency.pk),
            agency.database_name,
            agency.maintenance,
            agency.schema_generation,
            routed=True,
        ), False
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
        selection, refused = agency_for_session(getattr(request, "session", None))
        if refused:
            request.session.flush()
            return HttpResponse(
                "Agency not available.", status=403, content_type="text/plain; charset=utf-8"
            )
        if selection is None:
            return HttpResponse(
                "Service not configured.", status=503, content_type="text/plain; charset=utf-8"
            )
        try:
            with agency_request(selection):
                request.cya_agency_id = selection.agency_id
                return self.get_response(request)
        except AgencyUnavailable:
            return _upgrading()
