"""Read-only Home panels for maintenance (SPEC 19.0.0 MAL-2)."""

from django.urls import reverse

from cya.maintenance.access import has_group
from cya.maintenance.due_list import due_items
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE, SubjectScope
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE, module_is_subscribed

MAX_ATTENTION_ROWS = 5
ATTENTION_STATES = {"overdue": "Overdue", "due_soon": "Due soon"}


def vehicle_attention(user, now):
    """Due-soon and overdue active vehicle rules visible to a maintenance reader."""
    return _attention(user, now, VEHICLE_SCOPE)


def equipment_attention(user, now):
    """Due-soon and overdue active asset rules visible to an Equipment maintenance reader."""
    return _attention(user, now, ASSET_SCOPE)


def _attention(user, now, scope: SubjectScope):
    module = scope.module
    is_vehicle = scope == VEHICLE_SCOPE
    key = VEHICLE_MAINTENANCE if is_vehicle else EQUIPMENT_MAINTENANCE
    title = "Vehicle maintenance" if is_vehicle else "Equipment maintenance"
    url_name = "vehicle-maintenance" if is_vehicle else "equipment-maintenance"
    subject_key = "vehicle" if is_vehicle else "asset"
    if not module_is_subscribed(module) or not has_group(user, module, "view"):
        return {
            "key": key,
            "title": title,
            "url_name": url_name,
            "rows": (),
            "total": 0,
        }

    due = [
        item
        for item in due_items(user.organization, scope=scope, at=now)
        if item.state in ATTENTION_STATES
    ]
    subject_url_name = "vehicle-maintenance-rule" if is_vehicle else "equipment-maintenance-rule"
    rows = [
        {
            "rule": item.version.name,
            subject_key: item.subject.display_name,
            "state": ATTENTION_STATES[item.state],
            "due_on": item.due_on.isoformat() if item.due_on else "",
            "url": reverse(
                subject_url_name,
                args=[item.version.rule_id],
            ),
        }
        for item in due[:MAX_ATTENTION_ROWS]
    ]
    return {
        "key": key,
        "title": title,
        "url_name": url_name,
        "rows": rows,
        "total": len(due),
    }
