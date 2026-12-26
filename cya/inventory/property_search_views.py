"""The two-way property search page (SPEC 10.13 PROP-14, issue #619).

One search finds who has an asset or item, and what a person, organization, vehicle or place has
or had. It needs ``property`` somewhere and shows only property whose home grants it (IAZ-2,
IAZ-5), so a holder with none of it is not confirmed to exist. No cost is shown; the reports show
values where *financial view* allows (CST-3).
"""

import logging

from django.db import DatabaseError
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.authorization.backend import AuthorizationUnavailable
from cya.inventory import property_reports, reports
from cya.inventory.assignment_views import KIND_LABELS
from cya.inventory.property_views import _label, _require, _unavailable
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
TEMPLATE = "inventory/property_search.html"
TOO_MANY = "Too much property matches that search. Search for something more specific."


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def property_search(request):
    user, _access, response = _require(request, TEMPLATE)
    if response is not None:
        return response
    query = " ".join(request.GET.get("q", "").split())[: property_reports.MAX_SEARCH_TEXT]
    found = error = None
    try:
        if query:
            ctx = reports.ReportContext(user)
            found = property_reports.search(ctx, query)
            for asset in found.assets:
                _label(asset)
            for fact in (*found.accountable, *found.issued, *found.returned):
                fact.kind_label = KIND_LABELS.get(fact.latest.kind, fact.latest.kind)
                fact.days_late = fact.days_overdue(ctx.today)
    except reports.ReportTooLarge:
        found, error = None, TOO_MANY
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("property search unavailable (%s)", type(failure).__name__)
        return _unavailable(request, TEMPLATE)
    return render(
        request,
        TEMPLATE,
        {
            "title": "Find property",
            "query": query,
            "found": found,
            "error": error,
            "limit": property_reports.SEARCH_LIMIT,
        },
        status=400 if error else 200,
    )
