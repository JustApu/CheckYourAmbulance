"""The human-readable Inventory activity feed (issue #793)."""

import logging

from django.db import DatabaseError
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.inventory import activity_feed, reports
from cya.inventory.import_views import _deny
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)


def _unavailable(request):
    return render(
        request,
        "inventory/activity.html",
        {
            "title": "Inventory activity unavailable",
            "error": (
                "Inventory activity is temporarily unavailable. Reload the page and try again."
            ),
            "unavailable": True,
        },
        status=503,
    )


@never_cache
@require_module(INVENTORY)
@require_GET
def activity_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if "user_activity" not in reports.available_reports(user):
            return _deny(request, user, "VIEW_INVENTORY_ACTIVITY")
        raw = request.GET.get("start", "0")
        start = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else 0
        query = " ".join(request.GET.get("q", "").split())[: activity_feed.MAX_QUERY]
        found = activity_feed.page(user, query=query, start=start)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("inventory activity unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    return render(
        request,
        "inventory/activity.html",
        {
            "title": "Inventory activity",
            "events": found.events,
            "query": query,
            "start": start,
            "next_start": found.next_start,
        },
    )
