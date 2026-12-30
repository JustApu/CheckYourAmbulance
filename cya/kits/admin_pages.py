"""Shared pieces of the per-vehicle configuration pages (issue #130 part 5).

Each page names the policy action it needs (SPEC 3.3); anyone without it gets 403 and an
audited denial. Every change is a form post carrying an operation id rendered into the form,
so a resubmitted form replays rather than repeats.
"""

from django.http import Http404
from django.shortcuts import render

from cya.checklists.models import Vehicle
from cya.core.admin_pages import (  # noqa: F401  the shared helpers keep their old names here
    LIST_LIMIT,
    LOCAL_DATETIME,
    REUSED,
    allowed,
    can,
    local_effective_at,
    new_operation_id,
    operation_id_from,
)


def vehicle_of(user, vehicle_id):
    """The organization's vehicle, or 404."""
    vehicle = Vehicle.objects.filter(organization_id=user.organization_id, pk=vehicle_id).first()
    if vehicle is None:
        raise Http404("no such vehicle")
    return vehicle


def vehicle_choice(request, user, *, title, intro, url_name):
    """The vehicle list a configuration page starts from, each linking to `url_name`."""
    found = list(
        Vehicle.objects.filter(organization_id=user.organization_id)
        .order_by("-active", "display_name", "id")
        .values("id", "display_name", "number", "key", "active")[:LIST_LIMIT]
    )
    context = {
        "title": title,
        "intro": intro,
        "url_name": url_name,
        "vehicles": found,
        "list_limit": LIST_LIMIT,
    }
    return render(request, "kits/vehicle_choice.html", context)
