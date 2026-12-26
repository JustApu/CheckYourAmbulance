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
                "Inventory activity is temporarily unavailable. "
                "Reload the page and try again."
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
        raw_page = request.GET.get("page", "1")
        page = (
            int(raw_page)
            if raw_page.isascii() and raw_page.isdigit() and len(raw_page) < 7
            else 1
        )
        query = " ".join(request.GET.get("q", "").split())[:200]
        events, has_next = activity_feed.events_for(user, query=query, page=page)
    except activity_feed.ActivityTooLarge:
        return _unavailable(request)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("inventory activity unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    return render(
        request,
        "inventory/activity.html",
        {
            "title": "Inventory activity",
            "events": events,
            "query": query,
            "page": max(1, page),
            "has_previous": page > 1,
            "has_next": has_next,
        },
    )
