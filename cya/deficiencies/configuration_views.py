"""Administrator page for issue #526's audited deficiency configuration APIs."""

from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.kits import admin_pages

ACTION = "configure_deficiency_categories_severities"
DENIAL = "CONFIGURE_DEFICIENCY_CATEGORIES_SEVERITIES"


@never_cache
@require_GET
def configuration_page(request):
    _allowed, refused = admin_pages.allowed(request, ACTION, DENIAL)
    if refused:
        return refused
    return render(
        request,
        "deficiencies/configuration.html",
        {
            "title": "Deficiency categories and severity",
            "config": {
                "history_url": reverse("api-deficiency-configuration"),
                "categories_url": reverse("api-deficiency-category-configuration"),
                "severities_url": reverse("api-deficiency-severity-configuration"),
                "reorder_url": reverse("api-deficiency-severity-reorder"),
            },
        },
    )
