"""Administration → System administrator access: the agency's view of troubleshooting access.

SPEC TEN-9; issue #369. It lists, from the agency's own audit log, the copies of the routing audit
events TROUBLESHOOT_ACCESS_OPENED and TROUBLESHOOT_ACCESS_ENDED that the routing audit delivery
wrote (#368): who opened access, when, the scope and reason, and when and how it ended; also each
refused attempt whose named vehicles or user did not match, with its reason. Read-only
and Administrator-only (a refusal is audited by deny_section). A row appears once delivered,
normally within a minute.
"""

import logging

from django.core.paginator import Paginator
from django.db import DatabaseError
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.accounts.returns import sign_in_redirect
from cya.core.models import AuditEvent
from cya.routing.audit import SERVICE_IDENTITY
from cya.routing.troubleshoot import ENDED, OPENED
from cya.shell import navigation
from cya.shell.views import deny_section

logger = logging.getLogger(__name__)
PAGE_SIZE = 50
SCOPE_LABELS = {
    "CONFIGURATION": "Configuration",
    "VEHICLES": "Named vehicles",
    "USER": "One user's account",
}
HOW_LABELS = {"ENDED_BY_ADMINISTRATOR": "Ended by the administrator", "EXPIRED": "Expired"}


def _entry(event):
    values = (event.new_snapshot or {}).get("values", {})
    state = values.get("state") or {}
    actor = values.get("actor") or {}
    scope_ids = state.get("scope_ids") or []
    return {
        "recorded_at": event.recorded_at,
        "opened": event.action == OPENED and event.outcome == "SUCCEEDED",
        # An open refused because a named vehicle or user did not match (no ids or email kept).
        "refused": event.action == OPENED and event.outcome != "SUCCEEDED",
        "requested": state.get("requested", 0),
        "administrator": state.get("administrator_email") or actor.get("id") or "",
        "scope": SCOPE_LABELS.get(state.get("scope_kind"), state.get("scope_kind", "")),
        "scope_count": len(scope_ids),
        "scope_ids": scope_ids,
        "reason": state.get("reason", ""),
        "opened_at": state.get("opened_at", ""),
        "expires_at": state.get("expires_at", ""),
        "ended_at": state.get("ended_at", ""),
        "how": HOW_LABELS.get(state.get("how"), state.get("how", "")),
    }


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
            action__in=(OPENED, ENDED),
        ).order_by("-recorded_at", "-id")
        page = Paginator(events, PAGE_SIZE).get_page(request.GET.get("page"))
        context.update(page=page, entries=[_entry(event) for event in page.object_list])
    except DatabaseError:
        logger.error("system administrator access log unavailable")
        context["error"] = "The access log could not be loaded. Reload the page to try again."
        return render(request, "routing/troubleshoot/agency_log.html", context, status=503)
    return render(request, "routing/troubleshoot/agency_log.html", context)
