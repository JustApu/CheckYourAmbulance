"""Permission-filtered human-readable Inventory activity (issue #793).

This is a presentation projection over immutable audit events. It never returns audit snapshots,
actions, target identifiers or correlation identifiers to a template. Only the action allowlist
below gets a specific description, and line details are built from a strict field allowlist after
current location permissions are checked.
"""

from dataclasses import dataclass
from zoneinfo import ZoneInfo

from django.utils import timezone

from cya.inventory import reports
from cya.inventory.access import Access
from cya.inventory.item_labels import item_label
from cya.inventory.models import CatalogItem, CatalogVariant, InventoryDiscrepancy, StorageLocation

MAX_EVENTS = 5000
PAGE_SIZE = 100

ACTION_LABELS = {
    "INVENTORY_RECEIPT_POST": "Stock received",
    "INVENTORY_WITHDRAWAL_POST": "Stock issued",
    "INVENTORY_TRANSFER_POST": "Stock transferred",
    "INVENTORY_TRANSFER_DISPATCH": "Stock transfer dispatched",
    "INVENTORY_TRANSFER_RECEIVE": "Stock transfer received",
    "INVENTORY_TRANSFER_CLOSE": "Stock transfer closed",
    "INVENTORY_COUNT_OPEN": "Stock count opened",
    "INVENTORY_COUNT_RECORD": "Stock count updated",
    "INVENTORY_SPOT_COUNT": "Spot count recorded",
    "INVENTORY_DISCREPANCY_SET_STATUS": "Stock discrepancy updated",
    "INVENTORY_DISPOSITION_POST": "Stock disposed",
    "STOCK_HOLD_PLACE": "Stock held",
    "STOCK_HOLD_RELEASE": "Stock hold released",
}
TRANSFER_ACTIONS = frozenset(
    {
        "INVENTORY_TRANSFER_POST",
        "INVENTORY_TRANSFER_DISPATCH",
        "INVENTORY_TRANSFER_RECEIVE",
        "INVENTORY_TRANSFER_CLOSE",
    }
)


@dataclass(frozen=True)
class Activity:
    at: str
    actor: str
    description: str
    details: tuple[str, ...]
    result: str


class ActivityTooLarge(ValueError):
    """The bounded read found more events than can be projected safely in one request."""


def _values(event):
    snapshot = event.new_snapshot
    if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 1:
        return None
    values = snapshot.get("values")
    return values if isinstance(values, dict) else None


def _location_ids(values):
    found = set()
    for key in ("location_id", "source_location_id", "destination_location_id"):
        value = values.get(key)
        if isinstance(value, str) and value:
            found.add(value)
    lines = values.get("lines", ())
    if isinstance(lines, list):
        for line in lines:
            if isinstance(line, dict):
                value = line.get("location_id")
                if isinstance(value, str) and value:
                    found.add(value)
    return found


def _actor(event):
    if event.actor_user_id and event.actor_user:
        return event.actor_user.display_name or event.actor_user.email or "A user"
    if event.service_identity or event.job_key:
        return "Automated task"
    return "Unknown actor"


def _result(event):
    return {
        "SUCCEEDED": "Completed",
        "DENIED": "Not permitted",
        "REFUSED": "Not completed",
        "FAILED": "Failed",
        "UNKNOWN": "Outcome unknown",
    }.get(event.outcome, "Outcome recorded")


def _line_details(values, visible_locations, organization_id, *, transfer=False):
    lines = values.get("lines", ())
    if not isinstance(lines, list):
        return ()
    item_ids = {
        line.get("item_id")
        for line in lines
        if isinstance(line, dict) and isinstance(line.get("item_id"), str)
    }
    variant_ids = {
        line.get("variant_id")
        for line in lines
        if isinstance(line, dict) and isinstance(line.get("variant_id"), str)
    }
    items = {
        str(item.pk): item
        for item in CatalogItem.objects.filter(
            organization_id=organization_id, pk__in=[value for value in item_ids if value]
        )
    }
    variants = {
        str(variant.pk): variant
        for variant in CatalogVariant.objects.filter(
            organization_id=organization_id, pk__in=[value for value in variant_ids if value]
        )
    }
    details = []
    for line in lines[:5]:
        if not isinstance(line, dict):
            continue
        location_id = line.get("location_id")
        if location_id in visible_locations:
            where = f"at {visible_locations[location_id].name}"
        elif (
            transfer
            and values.get("source_location_id") in visible_locations
            and values.get("destination_location_id") in visible_locations
        ):
            source = visible_locations[values["source_location_id"]].name
            destination = visible_locations[values["destination_location_id"]].name
            where = f"from {source} to {destination}"
        else:
            continue
        item = items.get(line.get("item_id"))
        if item is None:
            continue
        variant = variants.get(line.get("variant_id")) if line.get("variant_id") else None
        amount = next(
            (
                line.get(key)
                for key in ("base_quantity", "quantity", "counted_quantity")
                if isinstance(line.get(key), int) and not isinstance(line.get(key), bool)
            ),
            None,
        )
        if line.get("unit_conversion_id") and not isinstance(line.get("base_quantity"), int):
            amount = None
        label = item_label(item, variant)
        if not label:
            continue
        quantity = f", {amount} {item.base_unit}" if amount is not None else ""
        details.append(f"{label}{quantity} {where}")
    if len(lines) > 5 and details:
        details.append("Additional permitted lines")
    return tuple(details)


def project_event(event, access, zone):
    """Project one current-organization event, or return None when its domain is not visible."""
    values = _values(event)
    action = event.action if event.action in ACTION_LABELS else ""
    if values is None:
        if action or getattr(event, "target_type", None) or getattr(event, "target_id", None):
            return None
        description, details = "Inventory activity recorded", ()
    elif not action:
        ids = _location_ids(values)
        if event.target_type and not ids:
            return None
        known = {
            str(row.pk): row
            for row in StorageLocation.objects.filter(
                organization_id=event.organization_id, pk__in=ids
            )
        }
        if len(known) != len(ids):
            return None
        visible = {key: row for key, row in known.items() if access.may("view_stock", key)}
        if ids and not visible:
            return None
        description = "Inventory activity recorded"
        details = tuple(f"At {row.name}" for row in visible.values())
    else:
        ids = _location_ids(values)
        if (
            action == "INVENTORY_DISCREPANCY_SET_STATUS"
            and not ids
            and event.target_type == "INVENTORY_DISCREPANCY"
            and event.target_id
        ):
            location_id = (
                InventoryDiscrepancy.objects.filter(
                    organization_id=event.organization_id, pk=event.target_id
                )
                .values_list("location_id", flat=True)
                .first()
            )
            if location_id:
                ids.add(str(location_id))
        known = {
            str(row.pk): row
            for row in StorageLocation.objects.filter(
                organization_id=event.organization_id, pk__in=ids
            )
        }
        if len(known) != len(ids):
            return None
        visible = {key: row for key, row in known.items() if access.may("view_stock", key)}
        if ids and not visible:
            # IAZ-5's receive-only transfer exception does not expose quantities, actors or a
            # unique reference through an activity feed. The transfer page retains that contract.
            return None
        if not ids:
            return None
        description = ACTION_LABELS[action]
        if action in TRANSFER_ACTIONS and len(visible) != len(known):
            # The receiver-only transfer listing has a narrowly defined four-field exception.
            # This feed has no safe reference field, so it omits the event entirely.
            return None
        else:
            details = _line_details(
                values,
                visible,
                event.organization_id,
                transfer=action in TRANSFER_ACTIONS,
            )
            if not details:
                details = tuple(f"At {row.name}" for row in visible.values())
    local = timezone.localtime(event.recorded_at, zone)
    return Activity(
        at=local.strftime("%Y-%m-%d %H:%M %Z"),
        actor=_actor(event),
        description=description,
        details=details,
        result=_result(event),
    )


def events_for(user, *, query="", page=1, preview=False):
    """Return projected events, filtering current permission before any page/preview limit."""
    if "user_activity" not in reports.available_reports(user):
        return (), False
    queryset = reports._user_activity_queryset(user.organization_id).select_related("actor_user")
    raw = list(queryset.order_by("-recorded_at", "-id")[: MAX_EVENTS + 1])
    if len(raw) > MAX_EVENTS:
        raise ActivityTooLarge
    access = Access(user)
    zone = ZoneInfo(user.organization.station_zone)
    projected = []
    needle = " ".join(query.split()).casefold()[:200]
    for event in raw:
        if (
            preview
            and event.outcome == "SUCCEEDED"
            and event.actor_user_id is None
            and event.job_key
        ):
            continue
        item = project_event(event, access, zone)
        if item is None:
            continue
        text = " ".join((item.actor, item.description, *item.details, item.result)).casefold()
        if needle and needle not in text:
            continue
        projected.append(item)
    if preview:
        return tuple(projected[:3]), len(projected) > 3
    start = (max(1, page) - 1) * PAGE_SIZE
    return tuple(projected[start : start + PAGE_SIZE]), len(projected) > start + PAGE_SIZE
