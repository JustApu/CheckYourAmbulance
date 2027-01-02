"""Shared pieces of the per-vehicle configuration pages (issue #130 part 5).

Each page names the policy action it needs (SPEC 3.3); anyone without it gets 403 and an
audited denial. Every change is a form post carrying an operation id rendered into the form,
so a resubmitted form replays rather than repeats.
"""

from django.http import Http404
from django.urls import reverse
from django.utils.http import urlencode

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
from cya.shell import navigation

# One vehicle's configuration, in task order (issue #894): what each tab is called, its short name
# in the vehicle list, the page that owns it and the action that page checks. A tab is shown only
# to those who may open it.
WORKSPACE_TABS = (
    ("details", "Details", "Details", "vehicle-admin", "manage_vehicles"),
    (
        "positions",
        "Compartments and systems",
        "Compartments",
        "vehicle-positions",
        "manage_vehicle_positions",
    ),
    ("kits", "Physical kits", "Kits", "vehicle-kit-instances", "manage_kit_assignment"),
    ("checklists", "Checklists", "Checklists", "vehicle-bindings", "bind_unbind_template"),
    ("files", "Import and export", "Files", "vehicle-files", "export_configuration"),
)


def vehicle_tab_url(name, vehicle_id):
    """The page of one vehicle; the vehicle files page takes the vehicle as a parameter."""
    if name == "vehicle-files":
        return reverse(name) + "?" + urlencode({"vehicle": vehicle_id})
    return reverse(name, args=[vehicle_id])


def workspace_tabs(user, roles):
    """The workspace tabs the user may open. Each page still checks its own action."""
    return [
        (key, label, short, name)
        for key, label, short, name, action in WORKSPACE_TABS
        if navigation.route_available(name) and can(user, roles, action)
    ]


def workspace(user, vehicle, current, *, nested=False):
    """The heading and tabs every configuration page of one vehicle shows (issue #894).

    nested marks a page inside a tab, such as one checklist's editor.
    """
    roles = navigation.roles_for(user)
    if can(user, roles, "manage_vehicles"):
        back = {"url": reverse("vehicle-admin-list"), "label": "All vehicles"}
    else:  # a Supply Officer starts from the physical kits
        back = {"url": reverse("kit-instance-locations"), "label": "All physical kits"}
    return {
        "vehicle": vehicle,
        "back": back,
        "tabs": [
            {
                "label": label,
                "url": vehicle_tab_url(name, vehicle.pk),
                "current": key == current,
                "nested": nested,
            }
            for key, label, _short, name in workspace_tabs(user, roles)
        ],
    }


def vehicle_of(user, vehicle_id):
    """The organization's vehicle, or 404."""
    vehicle = Vehicle.objects.filter(organization_id=user.organization_id, pk=vehicle_id).first()
    if vehicle is None:
        raise Http404("no such vehicle")
    return vehicle
