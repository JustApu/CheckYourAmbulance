"""System-administrator pages that open and end troubleshooting access (SPEC TEN-8; issue #369).

These pages run in the separate system-administrator mode: request.cya_system_admin is the signed-in
administrator, and only the routing database is used. Opening and ending are POSTs with CSRF and an
operation id, so a resubmitted form is an identical retry. The pages that show an agency's data
under an open access are added by #369 part B.
"""

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cya.accounts.fields import new_id
from cya.routing import troubleshoot
from cya.routing.admin_views import _canonical_uuid, _log_failure, _page, _unavailable
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    TROUBLESHOOT_MAX_HOURS,
    TROUBLESHOOT_REASON_MAX,
    TROUBLESHOOT_REASON_MIN,
    Agency,
    TroubleshootAccess,
)

HOME = "/system-admin/troubleshoot/"

REFUSALS = {
    "agency_not_found": "That agency was not found.",
    "agency_not_active": "That agency is not active.",
    "invalid_scope_kind": "Choose what to look at.",
    "invalid_scope_ids": "The chosen items do not match the scope.",
    "invalid_reason": (
        f"Give a reason of {TROUBLESHOOT_REASON_MIN} to {TROUBLESHOOT_REASON_MAX} characters."
    ),
    "troubleshoot_access_already_open": "You already have open access. End it first.",
    "troubleshoot_access_not_found": "That access was not found.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "operation_id_conflict": "The form was already used for a different request. Try again.",
    "invalid_operation": "The form expired. Try again.",
}


def _render(request, *, error="", status=200, form=None):
    administrator = request.cya_system_admin
    try:
        access = troubleshoot.current_access(str(administrator.pk))
        agencies = (
            []
            if access is not None
            else list(
                Agency.objects.using(ROUTING_ALIAS)
                .filter(state=Agency.ACTIVE)
                .only("id", "name")
                .order_by("name", "id")
            )
        )
        agency_name = (
            Agency.objects.using(ROUTING_ALIAS)
            .filter(pk=access.agency_id)
            .values_list("name", flat=True)
            .first()
            if access is not None
            else None
        )
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("troubleshooting page unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    body = render_to_string(
        "routing/troubleshoot/home.html",
        {
            "access": access,
            "agency_name": agency_name,
            "agencies": agencies,
            "scopes": TroubleshootAccess.SCOPES,
            "form": form or {},
            "error": REFUSALS.get(error, error),
            "operation_id": new_id(),
            "max_hours": TROUBLESHOOT_MAX_HOURS,
            "reason_min": TROUBLESHOOT_REASON_MIN,
            "reason_max": TROUBLESHOOT_REASON_MAX,
            "now": timezone.now(),
        },
        request=request,
    )
    return _page(request, "Troubleshooting access", mark_safe(body), status=status)  # noqa: S308


@never_cache
@require_GET
def home(request):
    return _render(request)


@never_cache
@require_POST
def open_access(request):
    operation_id = request.POST.get("operation_id")
    form = {
        "agency_id": request.POST.get("agency_id", ""),
        "scope_kind": request.POST.get("scope_kind", ""),
        "reason": request.POST.get("reason", ""),
    }
    if not _canonical_uuid(operation_id):
        return _render(request, error="invalid_operation", status=400, form=form)
    # Part A opens configuration scope from this form; the vehicle and user pickers, which
    # search the agency read-only before access opens, come with part B.
    scope_ids = request.POST.getlist("scope_id")
    try:
        troubleshoot.open_access(
            administrator_id=str(request.cya_system_admin.pk),
            agency_id=form["agency_id"],
            scope_kind=form["scope_kind"],
            scope_ids=scope_ids,
            reason=form["reason"],
            operation_id=operation_id,
        )
    except troubleshoot.TroubleshootRefused as exc:
        return _render(request, error=exc.args[0], status=409, form=form)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("troubleshooting access could not be opened", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(HOME)


@never_cache
@require_POST
def end_access(request, access_id):
    if not _canonical_uuid(access_id):
        return _render(request, error="troubleshoot_access_not_found", status=404)
    try:
        troubleshoot.end_access(access_id, administrator_id=str(request.cya_system_admin.pk))
    except troubleshoot.TroubleshootRefused as exc:
        status = 404 if exc.args[0] == "troubleshoot_access_not_found" else 409
        return _render(request, error=exc.args[0], status=status)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("troubleshooting access could not be ended", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(HOME)
