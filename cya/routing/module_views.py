"""System-administrator console: an agency's modules (SPEC 16.0.0 TEN-7, issue #541).

The page lists every module, whether the agency has it, what subscribing or ending shows or
hides, and its change history. Each change is a POST with CSRF protection, a one-time operation
id and a reason; a refused or failed attempt shows the form again with the same id, so
submitting again never makes a second change. See cya.routing.module_changes.
"""

from django.db import DatabaseError
from django.http import Http404
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.fields import new_id
from cya.routing import module_changes
from cya.routing.admin_views import _canonical_uuid, _log_failure, _page, _unavailable
from cya.routing.audit import RoutingActor
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import MODULES, Agency, AgencyModuleChange
from cya.routing.modules import subscribed_modules

ERRORS = {
    "agency_not_active": "The agency is not active.",
    "already_subscribed": "The agency already has this module.",
    "invalid_change": "Choose whether to subscribe or end the subscription.",
    "invalid_module": "Choose a module.",
    "invalid_operation": "The form expired. Try again.",
    "invalid_reason": f"Enter a reason of at most {module_changes.MAX_REASON} characters.",
    "last_module": "An agency keeps at least one module. Subscribe it to another module first.",
    "module_not_available": "This module is not available yet.",
    "not_subscribed": "The agency does not have this module.",
    "operation_id_conflict": "The form was used for a different request. Check the details and submit again.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "troubleshooting_access_open": (
        "Modules cannot be changed while you have troubleshooting access open. End it first."
    ),
    "inventory_access_bootstrap_failed": (
        "Inventory starting access could not be recorded. No subscription change was made; retry or contact the operator."
    ),
    "maintenance_access_bootstrap_failed": (
        "The module's starting access could not be recorded. No subscription change was made; retry or contact the operator."
    ),
    "unavailable": "The change could not be confirmed. Submit again; it will not be made twice.",
}

# What a change shows or hides for the agency, said before it is confirmed (TEN-7).
EFFECTS = {
    "vehicle_checks": (
        "Vehicles, checklists, kits, schedules, inspections and checks, paper entry, seals, "
        "odometer, problems and their photos, vehicle status, crew assignment and readiness"
    ),
    "inventory": ("Catalog, suppliers, station stock, accountable property and their history"),
    "vehicle_maintenance": (
        "The Vehicle maintenance page and its permissions, vehicles and suppliers"
    ),
    "equipment_maintenance": (
        "The Equipment maintenance page and its permissions, vehicles and suppliers"
    ),
    "purchasing": ("The Purchasing page and its categories, cost centers, projects and locations"),
}

SOURCE_LABELS = {
    AgencyModuleChange.MIGRATION: "Kept at the 16.0.0 release",
    AgencyModuleChange.PROVISIONING: "Chosen at setup",
    AgencyModuleChange.CONSOLE: "Changed in the console",
}


def _agency(agency_id):
    if not _canonical_uuid(agency_id):
        raise Http404
    agency = (
        Agency.objects.using(ROUTING_ALIAS)
        .filter(pk=agency_id)
        .exclude(state=Agency.CLOSED)
        .only("id", "name", "state")
        .first()
    )
    if agency is None:
        raise Http404
    return agency


def _render(request, agency, *, form=None, error="", result=None, status=200):
    current = subscribed_modules(agency.pk)
    labels = dict(MODULES)
    form = form or {}
    rows = [
        {
            "key": key,
            "label": label,
            "subscribed": key in current,
            "available": key in module_changes.SUBSCRIBABLE_MODULES,
            "last": current == {key},
            "effects": EFFECTS[key],
        }
        for key, label in MODULES
    ]
    history = [
        {
            "recorded_at": change.recorded_at,
            "module": labels.get(change.module, change.module),
            "subscribed": change.subscribed,
            "source": SOURCE_LABELS.get(change.source, change.source),
            "reason": change.reason,
        }
        for change in AgencyModuleChange.objects.using(ROUTING_ALIAS)
        .filter(agency_id=agency.pk)
        .order_by("-recorded_at", "-id")[:50]
    ]
    body = render_to_string(
        "routing/modules/agency.html",
        {
            "agency": agency,
            "active": agency.state == Agency.ACTIVE,
            "rows": rows,
            "history": history,
            "form": form,
            "operation_id": form.get("operation_id") or new_id(),
            "error": ERRORS.get(error, error),
            "result": result,
            "result_label": labels.get(result.module) if result else "",
            "max_reason": module_changes.MAX_REASON,
        },
        request=request,
    )
    return _page(request, f"Modules: {agency.name}", mark_safe(body), status=status)


@never_cache
@require_http_methods(["GET", "POST"])
def agency_modules(request, agency_id):
    try:
        agency = _agency(agency_id)
        if request.method == "GET":
            return _render(request, agency)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency modules page unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    form = {
        "module": request.POST.get("module", ""),
        "change": request.POST.get("change", ""),
        "reason": request.POST.get("reason", ""),
        "operation_id": request.POST.get("operation_id", ""),
    }
    if not _canonical_uuid(form["operation_id"]):
        form["operation_id"] = ""
        return _render(request, agency, form=form, error="invalid_operation", status=400)
    subscribed = {"subscribe": True, "end": False}.get(form["change"])
    try:
        result = module_changes.change_module(
            agency_id=str(agency.pk),
            module=form["module"],
            subscribed=subscribed,
            reason=form["reason"],
            actor=RoutingActor.system_admin(str(request.cya_system_admin.pk)),
            operation_id=form["operation_id"],
        )
    except module_changes.ModuleChangeRefused as exc:
        if exc.args[0] == "operation_id_conflict":
            form["operation_id"] = ""
        return _render(request, agency, form=form, error=exc.args[0], status=409)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("agency module change could not be confirmed", exc, correlation_id)
        return _render(request, agency, form=form, error="unavailable", status=503)
    return _render(request, agency, result=result)
