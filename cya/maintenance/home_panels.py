"""Read-only Home panels for maintenance (SPEC 19.0.0 MAL-2)."""

from django.urls import reverse

from cya.maintenance.access import has_group
from cya.maintenance.due_list import due_items
from cya.routing.modules import VEHICLE_MAINTENANCE, module_is_subscribed

MAX_ATTENTION_ROWS = 5
ATTENTION_STATES = {"overdue": "Overdue", "due_soon": "Due soon"}


def vehicle_attention(user, now):
    """Due-soon and overdue active vehicle rules visible to a maintenance reader."""
    if not module_is_subscribed(VEHICLE_MAINTENANCE) or not has_group(
        user, VEHICLE_MAINTENANCE, "view"
    ):
        return {
            "key": VEHICLE_MAINTENANCE,
            "title": "Vehicle maintenance",
            "url_name": "vehicle-maintenance",
            "rows": (),
            "total": 0,
        }

    due = [item for item in due_items(user.organization, at=now) if item.state in ATTENTION_STATES]
    rows = [
        {
            "rule": item.version.name,
            "vehicle": item.vehicle.display_name,
            "state": ATTENTION_STATES[item.state],
            "due_on": item.due_on.isoformat() if item.due_on else "",
            "url": reverse("vehicle-maintenance-rule", args=[item.version.rule_id]),
        }
        for item in due[:MAX_ATTENTION_ROWS]
    ]
    return {
        "key": VEHICLE_MAINTENANCE,
        "title": "Vehicle maintenance",
        "url_name": "vehicle-maintenance",
        "rows": rows,
        "total": len(due),
    }
