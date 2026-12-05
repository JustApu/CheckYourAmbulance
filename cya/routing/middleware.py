"""Select the request's agency before any other middleware or view reads agency data (TEN-4).

The agency comes from the session (SESSION_AGENCY_KEY), which agency sign-in (#365) will set.
Until then, a session without it uses the deployment's one active agency, the rule sign-in already
applies. A session naming an agency that is not active in the routing database is cleared and the
request refused (403); with no usable agency at all the request fails closed with 503.

The middleware is synchronous only (sync_capable, not async_capable) and runs after the session
middleware (signed cookies, no database). Under ASGI, Django then runs it and the synchronous
middleware and views after it in one thread, so the connection installed by use_agency is the one
the view uses (issue #363, plan revision 3). cya.routing.checks fails if an async-only middleware
is placed after it.
"""

import uuid

from django.http import HttpResponse

from cya.routing import names
from cya.routing.context import Selection, selected, use_agency
from cya.routing.models import Agency
from cya.routing.schema import SchemaBehind, request_lease, require_current_schema

SESSION_AGENCY_KEY = "cya_agency_id"
# Requests to exactly these paths use the routing database only (the contact intake, TEN-16).
# An exact match, not a prefix, so that a route added later is never routing-only by accident.
ROUTING_ONLY_PATHS = frozenset({"/intake/contact/"})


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
            from cya.routing.troubleshoot_read import AgencyUnavailable, agency_reader

            try:
                with agency_reader(view_as.agency_id):
                    request.cya_agency_id = view_as.agency_id
                    return self.get_response(request)
            except AgencyUnavailable:
                return _upgrading()
        if getattr(request, "cya_system_admin_route", False):
            # A system administrator has no agency context. Their routes access routing
            # records only and must not acquire the deployment's default agency.
            return self.get_response(request)
        if request.path_info in ROUTING_ONLY_PATHS:
            # The contact intake (TEN-16) writes routing records only, for no agency and no user.
            request.cya_routing_only_route = True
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
        if selection.maintenance:
            return _upgrading()
        if not selection.routed:
            # Only the test runner's agency: no routing row to lease, and the runner migrated it.
            with use_agency(selection.agency_id, selection.database_name):
                request.cya_agency_id = selection.agency_id
                return self.get_response(request)
        # TEN-11: the request holds a shared lease on its agency's routing row until it ends, so
        # raising the fence waits for it; the fence is read again under the lease.
        with request_lease(selection.agency_id) as live:
            if live is None:  # the routing row went away after the session was read
                return _upgrading()
            maintenance, generation = live
            with use_agency(selection.agency_id, selection.database_name):
                try:
                    require_current_schema(selection.agency_id, maintenance, generation)
                except SchemaBehind:
                    # This agency waits for its migration; other agencies are unaffected.
                    return _upgrading()
                request.cya_agency_id = selection.agency_id
                return self.get_response(request)
