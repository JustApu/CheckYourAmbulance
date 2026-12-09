"""System-administrator agency console (SPEC TEN-2/TEN-8/TEN-14; issues #367, #468).

The agencies page lists one row per agency. Each agency's own page, keyed by its id, holds what a
system administrator can do for it: its sign-in domains, administrator recovery (#453),
troubleshooting access (TEN-8) and offboarding (TEN-14). It also shows the agency's time zone,
which is set at agency setup and can't be changed here (TIME-5, issue #477), and lists its past
and pending zone changes, which an operator makes on the server (issue #481). Every change is a POST with CSRF
protection and a one-time operation id, recorded in the routing audit log. A closed agency's page
offers only removing a domain, so another agency can use it (TEN-14, amendment 14.2.0; #480).
"""

import uuid
from datetime import UTC, datetime

from django.db import DatabaseError
from django.db.models import Count, Q
from django.http import HttpResponseRedirect
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cya.accounts.fields import new_id
from cya.routing import domains
from cya.routing.admin_views import _canonical_uuid, _log_failure, _page, _unavailable
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import Agency, AgencyDomain, AgencyOffboarding, RoutingAuditEvent
from cya.routing.troubleshoot_read import AgencyUnavailable, agency_reader

HOME = "/system-admin/agencies/"
# Confirmations after a change (#438): the redirect names one of these, never free text.
SAVED = {
    "domain_added": "Domain added. Add its TXT record, then check it.",
    "domain_verified": "Domain verified.",
    "domain_removed": "Domain removed.",
    "offboarding_started": "Offboarding started. Only the agency's Administrators can sign in now.",
    "offboarding_cancelled": "Offboarding cancelled. The agency is back in its earlier state.",
}
ERRORS = {
    "agency_not_active": "Domains can only be added to an active agency.",
    "agency_not_found": "That agency was not found.",
    "agency_not_offboarding": "That agency is not offboarding.",
    "agency_not_startable": "Offboarding can start only for an active or suspended agency.",
    "invalid_reason": "Give a reason of 10 to 500 characters.",
    "domain_already_owned": "That domain already belongs to an agency.",
    "domain_not_found": "That agency domain was not found.",
    "invalid_domain": "Enter a valid domain name without a scheme or path.",
    "invalid_operation": "The form expired. Try again.",
    "operation_id_conflict": "The form was used for a different change. Try again.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "verification_record_missing": "The matching DNS TXT record was not found yet.",
}


def agency_url(agency_id):
    """The agency's console page. The path is built from a parsed UUID, never from request text,
    so a redirect to it stays on this console (callers have already refused a non-UUID)."""
    return f"{HOME}{uuid.UUID(str(agency_id))}/"


def _saved(request, error):
    return "" if error else SAVED.get(request.GET.get("saved", ""), "")


def _render(request, *, error="", status=200):
    """The agencies page: one row per agency, closed ones included (TEN-14)."""
    try:
        agencies = list(
            Agency.objects.using(ROUTING_ALIAS)
            .order_by("name", "id")
            .only("id", "name", "state")
            .annotate(
                domain_count=Count("domains"),
                verified_count=Count("domains", filter=Q(domains__verified_at__isnull=False)),
            )
        )
        due = dict(
            AgencyOffboarding.objects.using(ROUTING_ALIAS)
            .filter(end__isnull=True)
            .values_list("agency_id", "drop_due_at")
        )
        for agency in agencies:
            agency.drop_due_at = due.get(agency.pk)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency console unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    body = render_to_string(
        "routing/domains/home.html",
        {
            "agencies": agencies,
            "error": ERRORS.get(error, error),
            "saved": _saved(request, error),
        },
        request=request,
    )
    return _page(request, "Agencies", mark_safe(body), status=status)


def _render_agency(request, agency_id, *, error="", form=None, status=200):
    """One agency's page, or the agencies page with agency_not_found (404)."""
    if not _canonical_uuid(agency_id):
        return _render(request, error="agency_not_found", status=404)
    try:
        agency = (
            Agency.objects.using(ROUTING_ALIAS)
            .filter(pk=agency_id)
            # The zone is read here too, so a routing failure is caught below rather than by
            # a later deferred-field query outside this try (Codex, PR #490).
            .only("id", "name", "state", "station_zone")
            .first()
        )
        if agency is None:
            return _render(request, error="agency_not_found", status=404)
        domain_rows = list(
            AgencyDomain.objects.using(ROUTING_ALIAS)
            .filter(agency_id=agency.pk)
            .order_by("domain", "id")
        )
        for row in domain_rows:
            row.verify_operation_id = new_id()
            row.remove_operation_id = new_id()
        offboardings = list(
            AgencyOffboarding.objects.using(ROUTING_ALIAS)
            .filter(agency_id=agency.pk)
            .select_related("end")
            .order_by("-started_at", "-id")
        )
        zone_changes = _zone_changes(agency.pk)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency console unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    history = []
    open_offboarding = None
    for row in offboardings:
        end = getattr(row, "end", None)
        if end is None:
            open_offboarding = row
        else:
            history.append({"row": row, "end": end})
    body = render_to_string(
        "routing/domains/agency.html",
        {
            "agency": agency,
            "active": agency.state == Agency.ACTIVE,
            "closed": agency.state == Agency.CLOSED,
            "startable": agency.state in (Agency.ACTIVE, Agency.SUSPENDED),
            "time_zone": _agency_time_zone(agency),
            "zone_changes": zone_changes,
            "offboarding": open_offboarding,
            "history": history,
            "domains": domain_rows,
            "form": form or {},
            "error": ERRORS.get(error, error),
            "saved": _saved(request, error),
            "operation_id": new_id(),
            "domain_id": new_id(),
            "offboarding_operation_id": new_id(),
        },
        request=request,
    )
    return _page(request, agency.name, mark_safe(body), status=status)


# The routing audit events of a zone change (cya.routing.zone_changes), which the console reads:
# the routing runtime login may read the audit log, not the zone-change tables.
ZONE_RECORDED = "AGENCY_ZONE_CHANGE_RECORDED"
ZONE_ENDS = {"AGENCY_ZONE_CHANGE_APPLIED": "Applied", "AGENCY_ZONE_CHANGE_CANCELLED": "Cancelled"}


def _utc_text(value):
    """An RFC 3339 UTC instant from an audit snapshot, as the console shows it."""
    try:
        instant = datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    except ValueError:
        return str(value)
    return instant.strftime("%Y-%m-%d %H:%M UTC")


def _zone_changes(agency_id):
    """The agency's past and pending zone changes, newest first (TIME-5 "The console").

    Each one is read from its routing audit events: the recorded change (old and new zones, the
    effective instant and the reason) and how it ended, if it has. A change with no end is
    Pending."""
    events = (
        RoutingAuditEvent.objects.using(ROUTING_ALIAS)
        .filter(
            agency_id=str(agency_id),
            target_type="agency_zone_change",
            outcome="SUCCEEDED",
            action__in=[ZONE_RECORDED, *ZONE_ENDS],
        )
        .order_by("recorded_at", "id")
        .values_list("action", "target_id", "new_snapshot", "recorded_at")
    )
    changes = {}
    for action, target_id, new, recorded_at in events:
        new = new if isinstance(new, dict) else {}
        if action == ZONE_RECORDED:
            changes[str(target_id)] = {
                "old_zone": new.get("old_zone", ""),
                "new_zone": new.get("new_zone", ""),
                "effective_at": _utc_text(new.get("effective_at", "")),
                "effective_key": str(new.get("effective_at", "")),
                "reason": new.get("reason", ""),
                "recorded_at": recorded_at,
                "status": "Pending",
                "ended_at": None,
            }
        elif str(target_id) in changes:
            changes[str(target_id)].update(status=ZONE_ENDS[action], ended_at=recorded_at)
    return sorted(
        changes.values(), key=lambda c: (c["effective_key"], c["recorded_at"]), reverse=True
    )


def _agency_time_zone(agency):
    """The agency's IANA zone (TIME-5); None when it isn't recorded and can't be read.

    The routing entry carries it (#484), so it is shown in every state. An entry made before that
    copy, until record_agency_zone has run, falls back to an active agency's own database, read
    read-only under the TEN-11 lease.
    """
    if agency.station_zone:
        return agency.station_zone
    if agency.state != Agency.ACTIVE:
        return None
    from cya.accounts.models import Organization

    try:
        with agency_reader(str(agency.pk)):
            return (
                Organization.objects.filter(pk=agency.pk)
                .values_list("station_zone", flat=True)
                .first()
            )
    except (AgencyUnavailable, DatabaseError) as exc:
        _log_failure("agency time zone unavailable", exc, new_id())
        return None


def _domain_agency_id(domain_id):
    """The agency a domain belongs to, read before a change so its page can be shown after."""
    if not _canonical_uuid(domain_id):
        return None
    return (
        AgencyDomain.objects.using(ROUTING_ALIAS)
        .filter(pk=domain_id)
        .values_list("agency_id", flat=True)
        .first()
    )


def _refused(request, agency_id, error, status):
    if agency_id is None:
        return _render(request, error=error, status=status)
    return _render_agency(request, str(agency_id), error=error, status=status)


@never_cache
@require_GET
def home(request):
    return _render(request)


@never_cache
@require_GET
def agency(request, agency_id):
    return _render_agency(request, agency_id)


@never_cache
@require_POST
def add(request, agency_id):
    form = {"domain": request.POST.get("domain", "")}
    operation_id = request.POST.get("operation_id")
    domain_id = request.POST.get("domain_id")
    if not _canonical_uuid(agency_id):
        return _render(request, error="agency_not_found", status=404)
    if not _canonical_uuid(operation_id) or not _canonical_uuid(domain_id):
        return _render_agency(request, agency_id, error="invalid_operation", form=form, status=400)
    try:
        domains.add_domain(
            form["domain"],
            agency_id=agency_id,
            actor_id=str(request.cya_system_admin.pk),
            operation_id=operation_id,
            domain_id=domain_id,
        )
    except domains.DomainChangeRefused as exc:
        return _render_agency(request, agency_id, error=exc.args[0], form=form, status=409)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency domain could not be added", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(f"{agency_url(agency_id)}?saved=domain_added")


def _domain_change(request, domain_id, service, failure, saved):
    operation_id = request.POST.get("operation_id")
    if not _canonical_uuid(domain_id) or not _canonical_uuid(operation_id):
        return _render(request, error="invalid_operation", status=400)
    try:
        agency_id = _domain_agency_id(domain_id)
        service(
            domain_id,
            actor_id=str(request.cya_system_admin.pk),
            operation_id=operation_id,
        )
    except domains.DomainChangeRefused as exc:
        status = 404 if exc.args[0] == "domain_not_found" else 409
        return _refused(request, agency_id, exc.args[0], status)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure(failure, exc, correlation_id)
        return _unavailable(request, correlation_id)
    # A replayed removal finds its domain already gone, so its agency is unknown: the list instead.
    target = agency_url(agency_id) if agency_id else HOME
    return HttpResponseRedirect(f"{target}?saved={saved}")


@never_cache
@require_POST
def verify(request, domain_id):
    return _domain_change(
        request,
        domain_id,
        domains.verify_domain,
        "agency domain verification unavailable",
        "domain_verified",
    )


@never_cache
@require_POST
def remove(request, domain_id):
    return _domain_change(
        request,
        domain_id,
        domains.remove_domain,
        "agency domain could not be removed",
        "domain_removed",
    )
