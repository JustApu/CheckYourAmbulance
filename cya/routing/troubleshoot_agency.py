"""Administration → System administrator access: the agency's view of troubleshooting access.

SPEC TEN-9; issue #369. It lists, from the agency's own audit log, the copies of the routing audit
events TROUBLESHOOT_ACCESS_OPENED and TROUBLESHOOT_ACCESS_ENDED that the routing audit delivery
wrote (#368): who opened access, when, the scope and reason, and when and how it ended; also each
refused attempt whose named vehicles or user did not match, with its reason. Read-only
and Administrator-only (a refusal is audited by deny_section). A row appears once delivered,
normally within a minute.

It also lists each Administrator a system administrator or the server operator added because the
agency's own Administrators could not (AGENCY_ADMINISTRATOR_RECOVERED, issue #453): who, the account
(named from the agency's own user list) and the reason.

For view as a user (SPEC 12.0.0 TEN-15; issue #415) it also shows the form, the target user
(named from the agency's own user list), how the access ended, the number of requests made, and
each refused attempt with its fixed refusal code. The target user is not notified.
"""

import logging

from django.core.paginator import Paginator
from django.db import DatabaseError
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.accounts.models import User
from cya.accounts.returns import sign_in_redirect
from cya.core.models import AuditEvent
from cya.routing.audit import SERVICE_IDENTITY
from cya.routing.troubleshoot import ENDED, OPENED
from cya.shell import navigation
from cya.shell.views import deny_section

logger = logging.getLogger(__name__)
PAGE_SIZE = 50
# cya.routing.agency_admin_recovery.ACTION, named here so this page needs no import of that service.
RECOVERED = "AGENCY_ADMINISTRATOR_RECOVERED"
SCOPE_LABELS = {
    "CONFIGURATION": "Configuration",
    "VEHICLES": "Named vehicles",
    "USER": "One user's account",
    "VIEW_AS": "View as a user",
}
HOW_LABELS = {
    "ENDED_BY_ADMINISTRATOR": "Ended by the administrator",
    "EXPIRED": "Expired",
    "SIGNED_OUT": "The administrator signed out",
    "ADMIN_DEACTIVATED": "The administrator was deactivated",
    "TARGET_INELIGIBLE": "The user no longer qualified",
    "AGENCY_INELIGIBLE": "The agency no longer qualified",
}
# Why a view-as open was refused (TEN-15): the fixed reason codes, never the email entered.
REFUSAL_LABELS = {
    "SCOPE_NOT_FOUND": "not every named vehicle or user matched",
    "VIEW_AS_NO_MATCH": "no user has the email entered",
    "VIEW_AS_SEVERAL_MATCHES": "several users have the email entered",
    "VIEW_AS_TARGET_INACTIVE": "the user is not active",
    "VIEW_AS_TARGET_HAS_NO_ROLES": "the user holds no role",
    "AGENCY_NOT_ACTIVE": "the agency is not active",
    "AGENCY_NOT_CURRENT": "the agency was being upgraded",
    "TROUBLESHOOT_ACCESS_ALREADY_OPEN": "the administrator already had open access",
    "OPERATION_ID_CONFLICT": "the form was reused for a different request",
}


def _entry(event, users):
    values = (event.new_snapshot or {}).get("values", {})
    state = values.get("state") or {}
    actor = values.get("actor") or {}
    scope_ids = state.get("scope_ids") or []
    view_as = state.get("scope_kind") == "VIEW_AS"
    if event.action == RECOVERED:
        return {
            "recovered": True,
            "recorded_at": event.recorded_at,
            "created": bool(state.get("created")),
            "restored": bool(state.get("repaired_by")),
            "target": users.get(state.get("user_id"), state.get("user_id", "")),
            # A run from the server is shown as the operator, never by its login name, which
            # stays in the routing audit log.
            "administrator": state.get("administrator_email")
            or ("The server operator" if actor.get("kind") == "OPERATOR" else actor.get("id"))
            or "",
            "reason": state.get("reason", ""),
        }
    return {
        "view_as": view_as,
        "target": users.get(scope_ids[0], scope_ids[0]) if view_as and scope_ids else "",
        "target_roles": ", ".join(state.get("target_roles") or []),
        "requests": state.get("requests"),
        "refusal": REFUSAL_LABELS.get(event.reason_code, event.reason_code or ""),
        "recorded_at": event.recorded_at,
        "opened": event.action == OPENED and event.outcome == "SUCCEEDED",
        # An open refused because a named vehicle or user did not match (no ids or email kept).
        "refused": event.action == OPENED and event.outcome != "SUCCEEDED",
        "requested": state.get("requested", 0),
        "administrator": state.get("administrator_email") or actor.get("id") or "",
        "scope": SCOPE_LABELS.get(state.get("scope_kind"), state.get("scope_kind", "")),
        "scope_count": 0 if view_as else len(scope_ids),
        "scope_ids": scope_ids,
        "reason": state.get("reason", ""),
        "opened_at": state.get("opened_at", ""),
        "expires_at": state.get("expires_at", ""),
        "ended_at": state.get("ended_at", ""),
        "how": HOW_LABELS.get(state.get("how"), state.get("how", "")),
    }


def _entries(events, organization_id):
    """The page's rows, with each view-as target named from the agency's own user list."""
    events = list(events)
    targets = set()
    for event in events:
        state = ((event.new_snapshot or {}).get("values") or {}).get("state") or {}
        if state.get("scope_kind") == "VIEW_AS" and state.get("scope_ids"):
            targets.add(state["scope_ids"][0])
        if event.action == RECOVERED and state.get("user_id"):
            targets.add(state["user_id"])
    users = {
        str(pk): f"{name} ({email})" if name else email
        for pk, name, email in User.objects.filter(
            organization_id=organization_id, pk__in=targets
        ).values_list("pk", "display_name", "email")
    }
    return [_entry(event, users) for event in events]


@never_cache
@require_GET
def system_administrator_access(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    roles = navigation.roles_for(user)
    if navigation.ADMINISTRATOR not in roles:
        return deny_section(request, user, roles, "VIEW_ADMINISTRATION")
    context = {"title": "System administrator access", "entries": [], "page": None}
    try:
        events = AuditEvent.objects.filter(
            organization_id=user.organization_id,
            service_identity=SERVICE_IDENTITY,
            action__in=(OPENED, ENDED, RECOVERED),
        ).order_by("-recorded_at", "-id")
        page = Paginator(events, PAGE_SIZE).get_page(request.GET.get("page"))
        context.update(page=page, entries=_entries(page.object_list, user.organization_id))
    except DatabaseError:
        logger.error("system administrator access log unavailable")
        context["error"] = "The access log could not be loaded. Reload the page to try again."
        return render(request, "routing/troubleshoot/agency_log.html", context, status=503)
    return render(request, "routing/troubleshoot/agency_log.html", context)
