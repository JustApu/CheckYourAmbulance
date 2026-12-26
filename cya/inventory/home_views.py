"""The Inventory landing page and permission-aware dashboard (issue #603)."""

import logging
import uuid

from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandDenied, CommandRefused, OutcomeUnknown, RetryLater
from cya.core.audit_transactions import AuditPersistenceFailure
from cya.shell import navigation
from cya.shell.views import deny_section
from tools.command_identity import human_operation_id

logger = logging.getLogger(__name__)


@never_cache
@require_GET
def home(request):
    """Render the Inventory dashboard without allowing writes through the read route."""
    return _home(request)


@never_cache
@require_POST
def save_dashboard(request):
    """Save the signed-in user's layout through the separately guarded write route."""
    return _home(request)


def _home(request):
    """Render the permission-filtered Inventory dashboard."""
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    roles = navigation.roles_for(user)
    if not roles and not navigation.has_custom_inventory_role(user):
        return deny_section(request, user, roles, "VIEW_INVENTORY")
    from cya.inventory import dashboard, dashboard_data, dashboard_preferences
    from cya.inventory import navigation as inventory_navigation

    audits_due = 0
    try:
        permissions = inventory_navigation.permissions(user)
        if permissions["can_use_property"]:
            # Property audits (#616): due and overdue schedules the user may see, derived on read.
            from cya.inventory.property_audits import visible_schedules

            audits_due = sum(
                1 for row in visible_schedules(user) if row.state in ("due", "overdue")
            )
    except (AuthorizationUnavailable, DatabaseError, ValueError):
        permissions, audits_due = {}, 0

    error = None
    status = 200
    submitted_positions = {}
    submitted_hidden = []
    operation_id = str(uuid.uuid4())
    if request.method == "POST":
        try:
            submitted_positions = {
                key: request.POST.get(f"position-{key}", "")
                for key in dashboard.available_widget_keys(permissions)
            }
            submitted_hidden = request.POST.getlist("hidden")
            operation_id = str(human_operation_id(request.POST.get("operation_id", "")))
            result = dashboard_preferences.save_layout(
                organization_id=str(user.organization_id),
                actor_id=str(user.pk),
                permissions=permissions,
                positions=submitted_positions,
                hidden=submitted_hidden,
                context={
                    "operation_id": operation_id,
                    "correlation_id": str(uuid.uuid4()),
                    "request_attempt_id": str(uuid.uuid4()),
                },
            )
            if result.operation_reused:
                error = (
                    "This request ID was already used for different details. "
                    "Your new layout was not saved."
                )
                operation_id = str(uuid.uuid4())
                status = 409
            else:
                return redirect(f"{reverse('inventory-home')}?saved=1")
        except (ValueError, TypeError):
            error = "Choose one unique position for every available widget."
        except (CommandDenied, PermissionError):
            return deny_section(request, user, roles, "SAVE_INVENTORY_DASHBOARD")
        except (
            AuditPersistenceFailure,
            AuthorizationUnavailable,
            DatabaseError,
            OutcomeUnknown,
            RetryLater,
        ):
            logger.error("inventory dashboard preference unavailable")
            error = "Dashboard preferences are temporarily unavailable. Please try again."

    try:
        saved_layout = dashboard_preferences.get_layout(str(user.organization_id), str(user.pk))
    except DatabaseError:
        logger.error("inventory dashboard preference unavailable")
        saved_layout = None
        error = error or (
            "Your saved dashboard could not be loaded. Showing permission-based defaults."
        )
    widgets = dashboard.ordered_widgets(permissions, saved_layout)
    layout_controls = dashboard.layout_controls(permissions, saved_layout)
    quick_actions = dashboard.available_quick_actions(permissions)
    summaries = {}
    summary_unavailable = False
    for widget in widgets:
        try:
            summaries.update(
                dashboard_data.widget_summaries(user, permissions, widget_keys=(widget.key,))
            )
        except (AuthorizationUnavailable, CommandRefused, DatabaseError, ValueError):
            logger.error("inventory dashboard summary unavailable for %s", widget.key)
            summary_unavailable = True
    if summary_unavailable:
        error = error or "Some dashboard summaries are temporarily unavailable."
    widgets = tuple(
        {
            "key": widget.key,
            "label": widget.label,
            "url_name": widget.url_name,
            "url_query": widget.url_query,
            "summary": summaries.get(widget.key),
        }
        for widget in widgets
    )
    if request.method == "POST":
        layout_controls = tuple(
            {
                **control,
                "position": submitted_positions.get(control["widget"].key, control["position"]),
                "hidden": control["widget"].key in submitted_hidden,
            }
            for control in layout_controls
        )
    return render(
        request,
        "inventory/dashboard.html",
        {
            "title": "Inventory",
            "audits_due": audits_due,
            "widgets": widgets,
            "summaries": summaries,
            "layout_controls": layout_controls,
            "quick_actions": quick_actions,
            "operation_id": operation_id,
            "error": error,
            **permissions,
        },
        status=status,
    )
