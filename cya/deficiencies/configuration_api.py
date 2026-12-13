"""Administrator API for auditable category and severity configuration (issue #526)."""

import uuid

from django.db import DatabaseError
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.models import Organization
from cya.authorization.backend import AuthorizationUnavailable, load_state
from cya.authorization.guard import PermissionDenied, Principal, require_permission
from cya.authorization.persistence import DatabaseRoleBackend
from cya.checks.api import _reply
from cya.deficiencies import configuration
from cya.deficiencies.api import _json_body, _run

ACTION = "configure_deficiency_categories_severities"
CATEGORY_FIELDS = frozenset(
    {"operation_id", "category_id", "label", "supply_related", "vehicle_related", "active"}
)
CATEGORY_REQUIRED = frozenset(
    {"operation_id", "label", "supply_related", "vehicle_related", "active"}
)
SEVERITY_FIELDS = frozenset({"operation_id", "code", "label", "description", "rank", "active"})
REORDER_FIELDS = frozenset({"operation_id", "ranks"})


def _admin_user(request, correlation_id):
    user = request.cya_user
    if user is None:
        return None, _reply(401, "AUTHENTICATION_REQUIRED", correlation_id)
    try:
        state = load_state(DatabaseRoleBackend(), user)
        organization = Organization.objects.get(pk=user.organization_id)
        principal = Principal(
            str(user.organization_id),
            str(user.pk),
            frozenset(state.grants),
            user.active is True and organization.active is True,
        )
        require_permission(principal, str(user.organization_id), ACTION)
    except PermissionDenied:
        return None, _reply(403, "FORBIDDEN", correlation_id)
    except (AuthorizationUnavailable, Organization.DoesNotExist, DatabaseError):
        return None, _reply(503, "CONFIGURATION_UNAVAILABLE", correlation_id)
    return user, None


@never_cache
@require_http_methods(["GET"])
def configuration_history(request):
    correlation_id = str(uuid.uuid4())
    user, error = _admin_user(request, correlation_id)
    if error:
        return error
    if request.GET:
        return _reply(400, "MALFORMED_REQUEST", correlation_id, [("$", "INVALID_FIELDS")])
    try:
        result = configuration.configuration_history(str(user.organization_id))
    except DatabaseError:
        return _reply(503, "RETRY_LATER", correlation_id)
    return JsonResponse({"status": "OK", "correlation_id": correlation_id, **result})


@never_cache
@require_http_methods(["POST"])
def categories(request):
    def call(user, correlation_id):
        body = _json_body(request, CATEGORY_REQUIRED, CATEGORY_FIELDS - CATEGORY_REQUIRED)
        result = configuration.configure_category(
            category_id=body.get("category_id"),
            label=body["label"],
            supply_related=body["supply_related"],
            vehicle_related=body["vehicle_related"],
            active=body["active"],
            organization_id=str(user.organization_id),
            actor_id=str(user.pk),
            operation_id=body["operation_id"],
            correlation_id=correlation_id,
            request_attempt_id=str(uuid.uuid4()),
        )
        return body["operation_id"], result, lambda stored: stored.body

    return _run(request, "deficiency category configuration", call)


@never_cache
@require_http_methods(["POST"])
def severities(request):
    def call(user, correlation_id):
        body = _json_body(request, SEVERITY_FIELDS)
        result = configuration.configure_severity(
            code=body["code"],
            label=body["label"],
            description=body["description"],
            rank=body["rank"],
            active=body["active"],
            organization_id=str(user.organization_id),
            actor_id=str(user.pk),
            operation_id=body["operation_id"],
            correlation_id=correlation_id,
            request_attempt_id=str(uuid.uuid4()),
        )
        return body["operation_id"], result, lambda stored: stored.body

    return _run(request, "deficiency severity configuration", call)


@never_cache
@require_http_methods(["POST"])
def reorder_severities(request):
    def call(user, correlation_id):
        body = _json_body(request, REORDER_FIELDS)
        result = configuration.reorder_severities(
            ranks=body["ranks"],
            organization_id=str(user.organization_id),
            actor_id=str(user.pk),
            operation_id=body["operation_id"],
            correlation_id=correlation_id,
            request_attempt_id=str(uuid.uuid4()),
        )
        return body["operation_id"], result, lambda stored: stored.body

    return _run(request, "deficiency severity reorder", call)
