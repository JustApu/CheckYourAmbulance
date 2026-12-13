"""Provisioning requests in the system-administration console (SPEC 15.0.0 TEN-10; #478 part B).

One page lists the newest requests and their states (Queued, Running, Done, Refused, Failed,
Needs operator, Cancelled) and holds the form for a new one. Every change is a POST with CSRF
protection and a one-time operation id (cya.routing.provisioning_requests). Nothing is shown or
changed during troubleshooting access, of either form. A Done request links to the new agency's
page, where its domains are added and verified.
"""

import zoneinfo
from functools import wraps

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.template.loader import render_to_string
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cya.accounts.fields import new_id
from cya.routing import provisioning, provisioning_requests, troubleshoot
from cya.routing.admin_views import _canonical_uuid, _log_failure, _page, _unavailable
from cya.routing.models import MODULES, SYNTHETIC_NAME_PREFIX, ProvisioningRequest
from cya.view_as.context import current as current_view_as
from cya.view_as.context import refuse

TITLE = "New agencies"
PAGE = "/system-admin/agencies/requests/"
SAVED = {
    "submitted": "Request queued. An operator approves it on the server before the job runs it.",
    "cancelled": "Request cancelled.",
    "retried": "Request queued again.",
}
ERRORS = {
    "invalid_name": "Give the agency a name of 1 to 200 characters.",
    "invalid_synthetic_name": (
        f"A synthetic test agency's name, and only its name, starts with "
        f'"{SYNTHETIC_NAME_PREFIX}".'
    ),
    "invalid_time_zone": "Choose an IANA time zone, for example America/New_York.",
    "invalid_admin_email": "Enter the first administrator's email address.",
    "no_modules": "Choose at least one module for the agency.",
    "invalid_modules": "Choose modules from the list.",
    "module_not_available": "That module is not available yet.",
    "launch_gate_closed": (
        "A production agency already exists. A second one stays disabled until the multi-agency "
        "launch gate has passed."
    ),
    "capacity_reached": "This host already holds the supported maximum number of agencies.",
    "invalid_operation": "The form expired. Try again.",
    "operation_id_conflict": "The form was used for a different change. Try again.",
    "request_not_found": "That request was not found.",
    "request_not_queued": "Only a queued request can be cancelled; this one has already started.",
    "request_not_failed": "Only a failed request can be retried.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "troubleshooting_access_open": (
        "New agencies are not available while you have troubleshooting access open. End it first."
    ),
}
PILLS = {
    ProvisioningRequest.DONE: "pill-ok",
    ProvisioningRequest.QUEUED: "pill-wait",
    ProvisioningRequest.RUNNING: "pill-wait",
    ProvisioningRequest.FAILED: "pill-failed",
    ProvisioningRequest.NEEDS_OPERATOR: "pill-bad",
}


def console(view):
    """Refuse the page during troubleshooting access of either form, then run it.

    The services check again under the administrator's row lock.
    """

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if current_view_as() is not None:
            refuse("ROUTE_NOT_READABLE")
        try:
            access = troubleshoot.current_access(str(request.cya_system_admin.pk))
        except DatabaseError as exc:
            correlation_id = new_id()
            _log_failure("new agencies unavailable", exc, correlation_id)
            return _unavailable(request, correlation_id)
        if access is not None:
            return _page(
                request,
                TITLE,
                format_html("<p>{}</p>", ERRORS["troubleshooting_access_open"]),
                status=403,
            )
        return view(request, *args, **kwargs)

    return wrapped


def _render(request, *, error="", form=None, status=200):
    try:
        rows = provisioning_requests.recent()
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("new agencies unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    for row in rows:
        row.pill = PILLS.get(row.state, "pill-neutral")
        row.action_operation_id = new_id()
        labels = dict(MODULES)
        row.module_labels = ", ".join(labels.get(key, key) for key in row.modules.split(","))
    body = render_to_string(
        "routing/provisioning/home.html",
        {
            "requests": rows,
            "form": form or {},
            "operation_id": new_id(),
            "zones": sorted(zoneinfo.available_timezones()),
            "synthetic_prefix": SYNTHETIC_NAME_PREFIX,
            # SPEC 16.0.0 TEN-7: every module, none chosen in advance; Inventory is not yet
            # available.
            "module_choices": [
                {
                    "key": key,
                    "label": label,
                    "available": key in provisioning.SUBSCRIBABLE_MODULES,
                }
                for key, label in MODULES
            ],
            "error": ERRORS.get(error, ""),
            "saved": "" if error else SAVED.get(request.GET.get("saved", ""), ""),
        },
        request=request,
    )
    return _page(request, TITLE, mark_safe(body), status=status)


@never_cache
@require_GET
@console
def home(request):
    return _render(request)


def _status(code):
    if code == "request_not_found":
        return 404
    if code in ("invalid_operation",) or code.startswith("invalid_"):
        return 400
    if code in ("system_admin_actor_inactive", "troubleshooting_access_open"):
        return 403
    return 409


@never_cache
@require_POST
@console
def submit(request):
    form = {
        "name": request.POST.get("name", ""),
        "time_zone": request.POST.get("time_zone", ""),
        "admin_email": request.POST.get("admin_email", ""),
        "synthetic": request.POST.get("synthetic") == "on",
        "modules": request.POST.getlist("modules"),
    }
    try:
        provisioning_requests.submit(
            actor_id=str(request.cya_system_admin.pk),
            operation_id=request.POST.get("operation_id"),
            **form,
        )
    except provisioning_requests.RequestRefused as exc:
        code = exc.args[0]
        return _render(request, error=code, form=form, status=_status(code))
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("provisioning request could not be saved", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(f"{PAGE}?saved=submitted")


def _change(request, request_id, service, saved):
    if not _canonical_uuid(request_id):
        return _render(request, error="request_not_found", status=404)
    try:
        service(
            request_id,
            actor_id=str(request.cya_system_admin.pk),
            operation_id=request.POST.get("operation_id"),
        )
    except provisioning_requests.RequestRefused as exc:
        code = exc.args[0]
        return _render(request, error=code, status=_status(code))
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("provisioning request could not be changed", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(f"{PAGE}?saved={saved}")


@never_cache
@require_POST
@console
def cancel(request, request_id):
    return _change(request, request_id, provisioning_requests.cancel, "cancelled")


@never_cache
@require_POST
@console
def retry(request, request_id):
    return _change(request, request_id, provisioning_requests.retry, "retried")
