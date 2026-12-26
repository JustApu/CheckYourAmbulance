"""Inventory activity in plain words (issue #793).

A read-only view over the immutable audit events. It shows who did what, to which item, how much,
where and when, for the locations where the viewer may see stock now (IAZ-5, IRP-2). It never
passes on an audit snapshot, action code, identifier or cost (CST-4, AUD-1).

An event is left out when nothing says where it happened, or when its place is not one the viewer
may see. A transfer needs both of its locations: the narrow view a receiver has of one (IAZ-5)
belongs to the transfer's own page. An action without a description here, at a visible location,
reads "Inventory activity recorded".

Events are read newest first in batches, and at most SCAN_EVENTS of them for one page, so the
page stays available however long the history grows. A page that stops there offers to go on.
"""

from dataclasses import dataclass, field, replace
from datetime import datetime
from zoneinfo import ZoneInfo

from django.utils import timezone

from cya.inventory import reports
from cya.inventory.item_labels import item_label
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    InventoryDestination,
    InventoryDiscrepancy,
    StorageLocation,
    UnitConversion,
)
from cya.inventory.receiving import Access

PAGE_SIZE = 50
PREVIEW_SIZE = 3
BATCH_EVENTS = 200
SCAN_EVENTS = 2000
PREVIEW_SCAN_EVENTS = 600
SHOWN_LINES = 5
MAX_QUERY = 200

ACTION_LABELS = {
    "INVENTORY_RECEIPT_POST": "Stock received",
    "INVENTORY_WITHDRAWAL_POST": "Stock issued",
    "INVENTORY_RETURN_POST": "Stock returned",
    "INVENTORY_TRANSFER_POST": "Stock transferred",
    "INVENTORY_TRANSFER_DISPATCH": "Stock transfer sent",
    "INVENTORY_TRANSFER_RECEIVE": "Stock transfer received",
    "INVENTORY_TRANSFER_CLOSE": "Stock transfer closed",
    "INVENTORY_COUNT_OPEN": "Stock count started",
    "INVENTORY_COUNT_RECORD": "Stock counted",
    "INVENTORY_COUNT_FINISH": "Stock count finished",
    "INVENTORY_COUNT_CANCEL": "Stock count canceled",
    "INVENTORY_SPOT_COUNT": "Spot count recorded",
    "INVENTORY_DISCREPANCY_SET_STATUS": "Stock discrepancy updated",
    "INVENTORY_DISPOSITION_POST": "Stock disposed of",
    "STOCK_HOLD_PLACE": "Stock put on hold",
    "STOCK_HOLD_RELEASE": "Stock hold released",
}
# Work on a document before it moves any stock: on the full page, not on the dashboard.
DRAFT_LABELS = {
    f"INVENTORY_{code}_{verb}": f"{name} draft {done}"
    for code, name in (
        ("RECEIPT", "Receipt"),
        ("WITHDRAWAL", "Withdrawal"),
        ("TRANSFER", "Transfer"),
        ("DISPOSITION", "Disposition"),
    )
    for verb, done in (("CREATE", "started"), ("UPDATE", "changed"), ("DISCARD", "discarded"))
}
LABELS = ACTION_LABELS | DRAFT_LABELS
UNKNOWN_ACTION = "Inventory activity recorded"
RESULT_LABELS = {
    "SUCCEEDED": "Completed",
    "DENIED": "Not permitted",
    "REFUSED": "Not completed",
    "FAILED": "Failed",
    "UNKNOWN": "Outcome unknown",
}
DESTINATIONS = {
    "AMBULANCE": "for an ambulance",
    "TRAINING": "for training",
    "STATION": "for station use",
    "EVENT": "for an event",
    "DONATION": "as a donation",
}
DISCREPANCY_STATUSES = {
    "OPEN": "now open",
    "INVESTIGATING": "now being investigated",
    "RESOLVED": "now resolved",
    "DISMISSED": "now dismissed",
}


@dataclass(frozen=True)
class Activity:
    at: str
    actor: str
    description: str
    details: tuple[str, ...]
    result: str


@dataclass(frozen=True)
class Page:
    events: tuple = ()
    # Where the next page starts, counted in events read; None when there is no older event.
    next_start: int | None = None
    # The newest instant the pages cover, so that new events do not move them. One recorded at
    # that very instant could still repeat an event, never skip one: events are only ever added.
    until: datetime | None = None


@dataclass
class _Known:
    """What a batch of events names, read once for the whole batch."""

    items: dict = field(default_factory=dict)
    variants: dict = field(default_factory=dict)
    units: dict = field(default_factory=dict)
    destinations: dict = field(default_factory=dict)
    discrepancies: dict = field(default_factory=dict)


# Reading an event ----------------------------------------------------------------------------


def _values(event):
    snapshot = event.new_snapshot
    if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 1:
        return {}
    values = snapshot.get("values")
    return values if isinstance(values, dict) else {}


def _text(values, key):
    value = values.get(key)
    return value if isinstance(value, str) else ""


def _whole(values, key):
    value = values.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _lines(values):
    """The event's lines: a document's, the holds placed, or the one hold released."""
    found = []
    for key in ("lines", "holds"):
        rows = values.get(key)
        if isinstance(rows, list):
            found.extend(rows)
    found.append(values.get("hold"))
    return [line for line in found if isinstance(line, dict)]


def _read(events, organization_id):
    """The catalog and discrepancy rows ``events`` name, in one query for each kind."""
    items, variants, units, destinations, discrepancies = set(), set(), set(), set(), set()
    for event in events:
        values = _values(event)
        destinations.add(_text(values, "custom_destination_id"))
        if event.target_type == "INVENTORY_DISCREPANCY" and event.target_id:
            discrepancies.add(str(event.target_id))
        for line in _lines(values):
            items.add(_text(line, "item_id"))
            variants.add(_text(line, "variant_id"))
            units.add(_text(line, "unit_conversion_id"))

    def rows(model, wanted, *related):
        wanted.discard("")
        if not wanted:
            return {}
        found = model.objects.filter(organization_id=organization_id, pk__in=wanted)
        return {str(row.pk): row for row in found.select_related(*related)}

    return _Known(
        items=rows(CatalogItem, items),
        variants=rows(CatalogVariant, variants, "item"),
        units=rows(UnitConversion, units),
        destinations=rows(InventoryDestination, destinations),
        discrepancies=rows(InventoryDiscrepancy, discrepancies, "item", "variant"),
    )


# Describing it -------------------------------------------------------------------------------


def _actor(event):
    if event.actor_user_id and event.actor_user:
        return event.actor_user.display_name or event.actor_user.email or "A user"
    if event.service_identity or event.job_key:
        return "Automated task"
    return "Unknown person"


def _amount(line, item, known):
    """``, 3 box`` as entered, or in base units; empty when the event does not say."""
    base = _whole(line, "base_quantity")
    unit_id = _text(line, "unit_conversion_id")
    if base is not None or not unit_id:
        amount = base
        for key in ("quantity", "counted_quantity"):
            amount = _whole(line, key) if amount is None else amount
        return "" if amount is None else f", {amount} {item.base_unit}"
    unit, amount = known.units.get(unit_id), _whole(line, "quantity")
    return "" if unit is None or amount is None else f", {amount} {unit.unit}"


def _line_text(line, where, known):
    item = known.items.get(_text(line, "item_id"))
    label = item_label(item, known.variants.get(_text(line, "variant_id"))) if item else ""
    return f"{label}{_amount(line, item, known)} {where}" if label else ""


def _outcome_of(values, known):
    """What the withdrawal was for, when the event says."""
    destination = _text(values, "destination")
    if destination == "CUSTOM":
        found = known.destinations.get(_text(values, "custom_destination_id"))
        return f" for {found.name}" if found else ""
    return f" {DESTINATIONS[destination]}" if destination in DESTINATIONS else ""


def _agency_hold(line):
    """Whether the line is a hold on an item or lot at every location (MOV-12)."""
    return line.get("scope") == "AGENCY" and line.get("target_kind") != "QUANTITY"


def _placed(event, values, visible, known):
    """``(place, details)`` for what the viewer may see of the event, or None to leave it out."""
    if event.target_type == "INVENTORY_DISCREPANCY":
        row = known.discrepancies.get(str(event.target_id))
        if row is None or str(row.location_id) not in visible:
            return None
        where = f"at {visible[str(row.location_id)]}"
        label = item_label(row.item, row.variant) if row.item else ""
        status = DISCREPANCY_STATUSES.get(_text(values, "status"), "")
        return f"{label} {where}".strip() + (f", {status}" if status else ""), ()
    source, destination = (
        _text(values, "source_location_id"),
        _text(values, "destination_location_id"),
    )
    if source or destination:
        if source not in visible or destination not in visible:
            return None
        where = f"from {visible[source]} to {visible[destination]}"
        return where, [_line_text(line, where, known) for line in _lines(values)]
    details, seen = [], False
    header = _text(values, "location_id")
    for line in _lines(values):
        location_id = _text(line, "location_id")
        if location_id in visible:
            where = f"at {visible[location_id]}"
        elif _agency_hold(line) and visible:
            where = "at every location"
        else:
            continue
        seen = True
        details.append(_line_text(line, where, known))
    if header:
        return (f"at {visible[header]}", details) if header in visible else None
    return ("", details) if seen else None


def describe(event, visible, known, zone):
    """One event in plain words, or None when the viewer may not see where it happened.

    ``visible`` maps the ids of the locations where the viewer may see stock to their names.
    """
    values = _values(event)
    placed = _placed(event, values, visible, known)
    if placed is None:
        return None
    place, details = placed
    details = [text for text in details if text]
    description = LABELS.get(event.action, UNKNOWN_ACTION)
    if event.outcome != "SUCCEEDED" and event.action in LABELS:
        description = f"Attempted: {description[0].lower()}{description[1:]}"
    if event.action == "INVENTORY_WITHDRAWAL_POST":
        description += _outcome_of(values, known)
    more = len(details) - SHOWN_LINES
    if more > 0:
        details = [*details[:SHOWN_LINES], f"and {more} more line{'' if more == 1 else 's'}"]
    elif not details and place:
        details = [place[0].upper() + place[1:]]
    return Activity(
        at=timezone.localtime(event.recorded_at, zone).strftime("%Y-%m-%d %H:%M %Z"),
        actor=_actor(event),
        description=description,
        details=tuple(details),
        result=RESULT_LABELS.get(event.outcome, "Outcome recorded"),
    )


# Reading a page ------------------------------------------------------------------------------


def _visible_locations(user):
    access = Access(user)
    return {
        str(pk): name
        for pk, name in StorageLocation.objects.filter(
            organization_id=user.organization_id
        ).values_list("pk", "name")
        if access.may("view_stock", pk)
    }


def _scan(user, queryset, *, start, size, limit, needle=""):
    """The next ``size`` events the viewer may see that match, from ``start`` events in."""
    visible = _visible_locations(user)
    if not visible:
        return Page()
    zone = ZoneInfo(user.organization.station_zone)
    # One sort for the page; events are then read in batches. Ids are not all in time order.
    order = list(
        queryset.order_by("-recorded_at", "-id").values_list("pk", flat=True)[
            start : start + limit + 1
        ]
    )
    found = []
    for first in range(0, min(len(order), limit), BATCH_EVENTS):
        wanted = order[first : min(first + BATCH_EVENTS, limit)]
        rows = queryset.select_related("actor_user").in_bulk(wanted)
        known = _read(rows.values(), user.organization_id)
        for offset, pk in enumerate(wanted, start=first):
            activity = describe(rows[pk], visible, known, zone)
            if activity is None:
                continue
            text = (activity.actor, activity.description, *activity.details, activity.result)
            if needle not in " ".join(text).casefold():
                continue
            if len(found) == size:
                return Page(tuple(found), start + offset)
            found.append(activity)
    return Page(tuple(found), start + limit if len(order) > limit else None)


def page(user, *, query="", start=0, until=None):
    """One page of activity for a viewer of the user-activity report (IRP-2, IRP-3)."""
    if "user_activity" not in reports.available_reports(user):
        return Page()
    until = until or timezone.now()
    found = _scan(
        user,
        reports._user_activity_queryset(user.organization_id).filter(recorded_at__lte=until),
        start=max(0, start),
        size=PAGE_SIZE,
        limit=SCAN_EVENTS,
        needle=" ".join(query.split()).casefold()[:MAX_QUERY],
    )
    return replace(found, until=until)


def preview(user):
    """The latest completed stock work, for the dashboard, as a Page.

    Drafts, settings, refused attempts and housekeeping jobs stay on the full page. ``next_start``
    says that older work exists that was not looked at.
    """
    if "user_activity" not in reports.available_reports(user):
        return Page()
    queryset = reports._user_activity_queryset(user.organization_id).filter(
        action__in=ACTION_LABELS, outcome="SUCCEEDED"
    )
    return _scan(user, queryset, start=0, size=PREVIEW_SIZE, limit=PREVIEW_SCAN_EVENTS)
