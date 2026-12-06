"""System-administrator agency/domain console (SPEC TEN-2/TEN-8; issue #367)."""

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cya.accounts.fields import new_id
from cya.routing import domains
from cya.routing.admin_views import _canonical_uuid, _log_failure, _page, _unavailable
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import Agency, AgencyDomain, HostAlertRelayAgency

HOME = "/system-admin/agencies/"
# Confirmations after a change (#438): the redirect names one of these, never free text.
SAVED = {
    "domain_added": "Domain added. Add its TXT record, then check it.",
    "domain_verified": "Domain verified.",
    "domain_removed": "Domain removed.",
    "relay_saved": "Host-alert relay organization saved.",
}
ERRORS = {
    "agency_not_active": "Domains can only be added to an active agency.",
    "domain_already_owned": "That domain already belongs to an agency.",
    "domain_not_found": "That agency domain was not found.",
    "invalid_domain": "Enter a valid domain name without a scheme or path.",
    "invalid_operation": "The form expired. Try again.",
    "host_relay_change_busy": "The host-alert relay setting is busy. Try again.",
    "operation_id_conflict": "The form was used for a different change. Try again.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "verification_record_missing": "The matching DNS TXT record was not found yet.",
}


def _render(request, *, error="", form=None, status=200):
    try:
        agencies = list(
            Agency.objects.using(ROUTING_ALIAS).order_by("name", "id").only("id", "name", "state")
        )
        domain_rows = list(
            AgencyDomain.objects.using(ROUTING_ALIAS)
            .select_related("agency")
            .order_by("domain", "id")
        )
        for row in domain_rows:
            row.verify_operation_id = new_id()
            row.remove_operation_id = new_id()
        relay_selection = (
            HostAlertRelayAgency.objects.using(ROUTING_ALIAS).select_related("agency").first()
        )
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency-domain console unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    body = render_to_string(
        "routing/domains/home.html",
        {
            "agencies": agencies,
            "domains": domain_rows,
            "form": form or {},
            "error": ERRORS.get(error, error),
            "operation_id": new_id(),
            "domain_id": new_id(),
            "relay_selection": relay_selection,
            "relay_operation_id": new_id(),
            "saved": "" if error else SAVED.get(request.GET.get("saved", ""), ""),
        },
        request=request,
    )
    return _page(request, "Agencies and domains", mark_safe(body), status=status)


@never_cache
@require_GET
def home(request):
    return _render(request)


@never_cache
@require_POST
def add(request):
    form = {
        "agency_id": request.POST.get("agency_id", ""),
        "domain": request.POST.get("domain", ""),
    }
    operation_id = request.POST.get("operation_id")
    domain_id = request.POST.get("domain_id")
    if not _canonical_uuid(operation_id) or not _canonical_uuid(domain_id):
        return _render(request, error="invalid_operation", form=form, status=400)
    try:
        domains.add_domain(
            form["domain"],
            agency_id=form["agency_id"],
            actor_id=str(request.cya_system_admin.pk),
            operation_id=operation_id,
            domain_id=domain_id,
        )
    except domains.DomainChangeRefused as exc:
        return _render(request, error=exc.args[0], form=form, status=409)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency domain could not be added", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(f"{HOME}?saved=domain_added")


@never_cache
@require_POST
def verify(request, domain_id):
    operation_id = request.POST.get("operation_id")
    if not _canonical_uuid(domain_id) or not _canonical_uuid(operation_id):
        return _render(request, error="invalid_operation", status=400)
    try:
        domains.verify_domain(
            domain_id,
            actor_id=str(request.cya_system_admin.pk),
            operation_id=operation_id,
        )
    except domains.DomainChangeRefused as exc:
        status = 404 if exc.args[0] == "domain_not_found" else 409
        return _render(request, error=exc.args[0], status=status)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency domain verification unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(f"{HOME}?saved=domain_verified")


@never_cache
@require_POST
def remove(request, domain_id):
    operation_id = request.POST.get("operation_id")
    if not _canonical_uuid(domain_id) or not _canonical_uuid(operation_id):
        return _render(request, error="invalid_operation", status=400)
    try:
        domains.remove_domain(
            domain_id,
            actor_id=str(request.cya_system_admin.pk),
            operation_id=operation_id,
        )
    except domains.DomainChangeRefused as exc:
        status = 404 if exc.args[0] == "domain_not_found" else 409
        return _render(request, error=exc.args[0], status=status)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency domain could not be removed", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(f"{HOME}?saved=domain_removed")


@never_cache
@require_POST
def set_relay_agency(request):
    agency_id = request.POST.get("agency_id", "")
    operation_id = request.POST.get("operation_id")
    if not _canonical_uuid(agency_id) or not _canonical_uuid(operation_id):
        return _render(request, error="invalid_operation", status=400)
    try:
        domains.set_host_alert_relay_agency(
            agency_id,
            actor_id=str(request.cya_system_admin.pk),
            operation_id=operation_id,
        )
    except domains.DomainChangeRefused as exc:
        return _render(request, error=exc.args[0], status=409)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("host-alert relay selection unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(f"{HOME}?saved=relay_saved")
