"""Starting and cancelling an agency's offboarding in the console (SPEC 14.0.0 TEN-14; #335).

Both are forms on the agency's console page, sent by POST with CSRF protection and a one-time
operation id, like the domain forms beside them (cya.routing.domains_views).
"""

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from cya.accounts.fields import new_id
from cya.routing import offboarding
from cya.routing.admin_views import _canonical_uuid, _log_failure, _unavailable
from cya.routing.domains_views import _render, _render_agency, agency_url


def _change(request, agency_id, service, failure, saved):
    operation_id = request.POST.get("operation_id")
    if not _canonical_uuid(agency_id):
        return _render(request, error="agency_not_found", status=404)
    if not _canonical_uuid(operation_id):
        return _render_agency(request, agency_id, error="invalid_operation", status=400)
    try:
        service(
            agency_id,
            actor_id=str(request.cya_system_admin.pk),
            operation_id=operation_id,
            reason=request.POST.get("reason", ""),
        )
    except offboarding.OffboardingRefused as exc:
        status = 404 if exc.args[0] == "agency_not_found" else 409
        return _render_agency(request, agency_id, error=exc.args[0], status=status)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure(failure, exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(f"{agency_url(agency_id)}?saved={saved}")


@never_cache
@require_POST
def start(request, agency_id):
    return _change(
        request,
        agency_id,
        offboarding.start_offboarding,
        "agency offboarding could not start",
        "offboarding_started",
    )


@never_cache
@require_POST
def cancel(request, agency_id):
    return _change(
        request,
        agency_id,
        offboarding.cancel_offboarding,
        "agency offboarding could not cancel",
        "offboarding_cancelled",
    )
