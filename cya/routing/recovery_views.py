"""System-administrator console: recover an agency's Administrator access (issue #453).

One system administrator adds an Administrator to an agency whose own Administrators cannot (owner
decisions, 2026-12-06: also in the console, no second approval, no email; the action is logged).
The form posts its operation id, and a refused or failed attempt shows the form again with the
same id, so submitting again never makes a second change. An id already spent on another request
comes back fresh. See cya.routing.agency_admin_recovery.
"""

from django.db import DatabaseError
from django.http import Http404
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.fields import new_id
from cya.routing import agency_admin_recovery as recovery
from cya.routing.admin_views import _canonical_uuid, _log_failure, _page, _unavailable
from cya.routing.audit import RoutingActor
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import Agency, AgencyDomain

ERRORS = {
    "account_inactive": "Only inactive accounts have that email. Ask for one to be reactivated.",
    "agency_not_active": "The agency is not active.",
    "agency_unavailable": "The agency is under maintenance. Try again later.",
    "already_administrator": "That account is already an Administrator.",
    "domain_not_verified": "The email is not on a domain verified for this agency.",
    "email_ambiguous": "More than one active account has that email.",
    "invalid_email": "Enter a valid email address.",
    "invalid_operation": "The form expired. Try again.",
    "invalid_reason": f"Enter a reason of at most {recovery.MAX_REASON} characters.",
    "operation_id_conflict": "The form was used for a different request. Check the details and submit again.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "unavailable": "The change could not be confirmed. Submit again; it will not be made twice.",
}


def _agency(agency_id, states=(Agency.ACTIVE,)):
    if not _canonical_uuid(agency_id):
        raise Http404
    agency = (
        Agency.objects.using(ROUTING_ALIAS)
        .filter(pk=agency_id, state__in=states)
        .only("id", "name", "state")
        .first()
    )
    if agency is None:
        raise Http404
    return agency


def _render(request, agency, *, form=None, error="", result=None, status=200):
    domains = list(
        AgencyDomain.objects.using(ROUTING_ALIAS)
        .filter(agency_id=agency.pk, verified_at__isnull=False)
        .order_by("domain")
        .values_list("domain", flat=True)
    )
    form = form or {}
    body = render_to_string(
        "routing/recovery/form.html",
        {
            "agency": agency,
            "domains": domains,
            "form": form,
            "operation_id": form.get("operation_id") or new_id(),
            "error": ERRORS.get(error, error),
            "result": result,
            "max_reason": recovery.MAX_REASON,
        },
        request=request,
    )
    return _page(
        request, f"Recover administrator access: {agency.name}", mark_safe(body), status=status
    )


@never_cache
@require_http_methods(["GET", "POST"])
def recover(request, agency_id):
    try:
        if request.method == "GET":
            return _render(request, _agency(agency_id))
        # A retry reaches the service while the agency is suspended, so a recovery the agency
        # committed can restore its routing record; a new request there is still not found
        # (Codex, PR #454 comment 7471891720).
        agency = _agency(agency_id, (Agency.ACTIVE, Agency.SUSPENDED))
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency recovery page unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    form = {
        "email": request.POST.get("email", ""),
        "reason": request.POST.get("reason", ""),
        "operation_id": request.POST.get("operation_id", ""),
    }
    if not _canonical_uuid(form["operation_id"]):
        if agency.state != Agency.ACTIVE:
            raise Http404
        form["operation_id"] = ""
        return _render(request, agency, form=form, error="invalid_operation", status=400)
    try:
        result = recovery.recover_agency_administrator(
            agency_id=str(agency.pk),
            email=form["email"],
            reason=form["reason"],
            actor=RoutingActor.system_admin(str(request.cya_system_admin.pk)),
            operation_id=form["operation_id"],
        )
    except recovery.RecoveryRefused as exc:
        # Only a retry of a recovery the agency committed reaches a suspended agency; anything
        # else there is not found, whatever the refusal.
        if agency.state != Agency.ACTIVE:
            raise Http404 from None
        if exc.args[0] == "operation_id_conflict":
            # This id is spent on another request: the form comes back with a fresh one.
            form["operation_id"] = ""
        return _render(request, agency, form=form, error=exc.args[0], status=409)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency recovery could not be confirmed", exc, correlation_id)
        return _render(request, agency, form=form, error="unavailable", status=503)
    return _render(request, agency, form=form, result=result)
