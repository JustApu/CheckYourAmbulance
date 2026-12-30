"""The Inventory-owned identity fields shared with Equipment maintenance (issue #811).

The hooks return only EQA-2/3 fields. They never expose Inventory custody, responsibility, cost,
condition or home-location data to a caller in another module.
"""

import re
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime
from typing import NamedTuple

from django.db.models import Case, DateTimeField, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Cast, Coalesce

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.inventory import property as property_assets
from cya.inventory.item_labels import ItemChoice, safe_choice_options
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    PropertyAsset,
    PropertyAssetEvent,
    StorageLocation,
)
from cya.routing.modules import (
    ASSET_RECORDS,
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    agency_modules,
    has_module,
    module_is_subscribed,
)
from cya.routing.registries import registered_hooks

CONTROL = re.compile(r"[\x00-\x1f\x7f]")
PLACE_CHOICE_LIMIT = 1000
STATUS_ROWS = 10000  # as MAX_ROWS of the calculations for vehicles


class AssetRecord(NamedTuple):
    id: str
    asset_tag: str
    name: str
    serial_number: str
    make: str
    model_name: str
    category: str
    active: bool
    status: str
    in_inventory: bool
    place_kind: str
    place_location_id: str | None
    place_label: str
    place_vehicle_id: str | None
    place_name: str | None
    revision: int


class AssetSubject(NamedTuple):
    """What a maintenance command needs of an asset: who it is, and whether it is in use."""

    pk: str
    asset_tag: str
    name: str
    active: bool

    @property
    def display_name(self):
        return f"{self.asset_tag} — {self.name}"


class StatusChange(NamedTuple):
    id: str
    recorded_at: datetime
    status: str
    reason: str  # only of a change made in Equipment maintenance


class StatusPage(NamedTuple):
    offset: int  # of the first change here
    total: int
    changes: tuple


PLACE_HIDDEN = "Place not visible"
STORAGE_HIDDEN = "Storage location not visible"


def _available(organization_id):
    return has_module(agency_modules(organization_id), ASSET_RECORDS)


def _context(row, vehicle_names=None, *, place_visible=False):
    vehicle_names = vehicle_names or {}
    hidden = _in_inventory(row) and not place_visible
    if hidden:
        place_label = PLACE_HIDDEN
    elif row.place_kind == "STORAGE":
        place_label = STORAGE_HIDDEN
        if place_visible and row.location_id:
            place_label = row.location.name
    elif row.place_kind == "VEHICLE":
        place_label = vehicle_names.get(str(row.place_vehicle_id), "(vehicle not shown)")
    elif row.place_kind == "NAMED":
        place_label = row.place_name
    else:
        place_label = "Not recorded"
    return AssetRecord(
        id=str(row.pk),
        asset_tag=row.asset_tag,
        name=row.name,
        serial_number=row.serial_number,
        make=row.make,
        model_name=row.model_name,
        category=row.category,
        active=row.status not in property_assets.CLOSED_STATUSES,
        status=row.status,
        in_inventory=_in_inventory(row),
        place_kind="NOT_VISIBLE" if hidden else row.place_kind,
        place_location_id=(
            str(row.location_id)
            if row.place_kind == "STORAGE" and row.location_id and place_visible
            else None
        ),
        place_label=place_label,
        place_vehicle_id=(
            str(row.place_vehicle_id) if row.place_vehicle_id and not hidden else None
        ),
        place_name=None if hidden else row.place_name,
        revision=row.revision,
    )


def _in_inventory(row):
    """An asset is in Inventory once it has a catalog item and a home location (EQA-5)."""
    return row.item_id is not None and row.home_location_id is not None


def _place_visible(access, row, place_kind, location_id, *, inventory_enabled):
    """Who may see where an asset is, or was (EQA-5, EQA-6).

    With Inventory, every kind of place of an asset in Inventory needs property view at its home;
    an asset only in Equipment maintenance needs it for a storage location, at that location.
    Without Inventory, everyone who may view the equipment sees it.
    """
    if not inventory_enabled:
        return True
    if row is not None and _in_inventory(row):
        return access.allows("property", row.home_location_id)
    return place_kind != "STORAGE" or bool(location_id and access.allows("property", location_id))


def asset_subjects(organization_id, asset_ids=None, *, active_only=False, lock=False):
    """The agency's own assets, or those among ``asset_ids``, in the order of their tags.

    For Equipment maintenance, which has checked its own permission: this needs none of
    Inventory's, and tells no place. ``lock`` holds the rows, in the order of their ids. A command
    already holds the agency's row in share mode, so the order of locks is the one of every asset
    command: the agency, then the asset.
    """
    if not _available(organization_id):
        return []
    rows = PropertyAsset.objects.filter(organization_id=organization_id)
    if asset_ids is not None:
        rows = rows.filter(pk__in={str(value) for value in asset_ids})
    if active_only:
        rows = rows.exclude(status__in=property_assets.CLOSED_STATUSES)
    if lock:
        rows = rows.select_for_update().order_by("pk")
    else:
        rows = rows.order_by("asset_tag", "pk")
    return [
        AssetSubject(str(pk), tag, name, status not in property_assets.CLOSED_STATUSES)
        for pk, tag, name, status in rows.values_list("pk", "asset_tag", "name", "status")
    ]


def _status_events(organization_id, **asset):
    """Each asset's first event and its changes of status; the database lets no other event change it."""
    if not _available(organization_id):
        return PropertyAssetEvent.objects.none()
    return PropertyAssetEvent.objects.filter(
        Q(sequence=1) | Q(event_type="STATUS_CHANGED"), organization_id=organization_id, **asset
    )


_CHANGE = ("pk", "recorded_at", "status", "reason", "command__command_type")


def _status_change(pk, recorded_at, status, reason, command_type):
    """The reason of a change made in Inventory is left out: that of an issue can say to whom (EQC-14)."""
    here = command_type.startswith("EQUIPMENT_ASSET_")
    return StatusChange(str(pk), recorded_at, status, reason if here else "")


def status_histories(organization_id, starts):
    """{asset id: the changes of its status that matter from its start on, whoever made them}.

    ``starts`` is {moment: asset ids}. Each history begins where the asset was last in service at or
    before its moment: nothing earlier has a part in what it owes from then on. The answer is None for
    more than STATUS_ROWS changes in all, because without some of them it could be wrong. For Equipment
    maintenance, which has checked its own permission.
    """
    if not starts:
        return {}
    since = Case(
        *(When(asset_id__in=ids, then=Value(moment)) for moment, ids in starts.items()),
        output_field=DateTimeField(),
    )
    in_service = (
        _status_events(organization_id, asset_id=OuterRef("asset_id"))
        .filter(status="IN_SERVICE", recorded_at__lte=Cast(since, DateTimeField()))
        .order_by("-sequence")
        .values("sequence")[:1]
    )
    rows = list(
        _status_events(organization_id, asset_id__in={pk for ids in starts.values() for pk in ids})
        .filter(sequence__gte=Coalesce(Subquery(in_service), 1))
        .order_by("asset_id", "sequence")
        .values_list("asset_id", *_CHANGE)[: STATUS_ROWS + 1]
    )
    if len(rows) > STATUS_ROWS:
        return None
    found = {}
    for asset_id, *change in rows:
        found.setdefault(str(asset_id), []).append(_status_change(*change))
    return {asset_id: tuple(changes) for asset_id, changes in found.items()}


def status_page(organization_id, asset_id, offset, limit):
    """At most ``limit`` changes of the asset's status, the newest first.

    An offset past the end gives the last change, so that no link leads outside the list.
    """
    rows = _status_events(organization_id, asset_id=asset_id).order_by("-sequence")
    total = rows.count()
    offset = max(0, min(offset, total - 1))
    rows = rows.values_list(*_CHANGE)[offset : offset + limit]
    return StatusPage(offset, total, tuple(_status_change(*row) for row in rows))


def status_until(organization_id, asset_id, statuses, before):
    """The last moment up to ``before`` at which the asset had one of these statuses, or None."""
    events = _status_events(organization_id, asset_id=asset_id).order_by("sequence")
    last = events.filter(status__in=statuses, recorded_at__lte=before).last()
    if last is None:
        return None
    after = events.filter(sequence__gt=last.sequence).first()
    return before if after is None else min(before, after.recorded_at)


def recorded_place(organization_id, asset_id):
    """The asset's place under the names a check has for it; the caller holds the asset's lock."""
    if not _available(organization_id):
        return None
    row = (
        PropertyAsset.objects.filter(organization_id=organization_id, pk=asset_id)
        .values_list("place_kind", "location_id", "place_vehicle_id", "place_name")
        .first()
    )
    if row is None:
        return None
    names = ("place_kind", "place_location_id", "place_vehicle_id", "place_name")
    return dict(zip(names, row, strict=True))


def asset_record_contexts(user, asset_ids):
    """Return identity and place for only the requested assets in this organization."""
    organization_id = str(user.organization_id)
    if not _available(organization_id):
        return {}
    ids = {str(value) for value in asset_ids if value}
    if not ids:
        return {}
    rows = list(
        PropertyAsset.objects.select_related("location").filter(
            organization_id=organization_id, pk__in=ids
        )
    )
    vehicle_names = _vehicle_names(organization_id, rows)
    inventory_enabled = has_module(agency_modules(organization_id), INVENTORY)
    access = property_assets.Access(user) if inventory_enabled else None
    return {
        str(row.pk): _context(
            row,
            vehicle_names,
            place_visible=_place_visible(
                access, row, row.place_kind, row.location_id, inventory_enabled=inventory_enabled
            ),
        )
        for row in rows
    }


def asset_record_options(user, *, active_only=True, limit=500, offset=0):
    """Return bounded, ordered identity and place choices without Inventory-only fields."""
    organization_id = str(user.organization_id)
    if not _available(organization_id):
        return []
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("asset option limit must be from 1 to 500")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("asset option offset must be a non-negative integer")
    rows = PropertyAsset.objects.select_related("location").filter(organization_id=organization_id)
    if active_only:
        rows = rows.exclude(status__in=("RETIRED", "WRITTEN_OFF"))
    found = list(rows.order_by("asset_tag", "id")[offset : offset + limit])
    vehicle_names = _vehicle_names(organization_id, found)
    inventory_enabled = has_module(agency_modules(organization_id), INVENTORY)
    access = property_assets.Access(user) if inventory_enabled else None
    return [
        _context(
            row,
            vehicle_names,
            place_visible=_place_visible(
                access, row, row.place_kind, row.location_id, inventory_enabled=inventory_enabled
            ),
        )
        for row in found
    ]


def _vehicle_names(organization_id, rows):
    ids = [row.place_vehicle_id for row in rows if row.place_vehicle_id]
    if not ids:
        return {}
    records = _vehicle_records(organization_id, ids)
    if records is None:
        return {}
    return {str(row.pk): row.display_name for row in records}


def _vehicle_records(organization_id, vehicle_ids=None, *, active_only=False):
    """Use the maintenance hook when the VEHICLE_RECORDS module mark is available."""
    from cya.routing.registries import collect

    if not collect("VEHICLE_RECORDS"):
        return None
    from cya.maintenance.vehicles import vehicles

    return vehicles(organization_id, vehicle_ids, active_only=active_only)


def duplicate_serial_in_model(organization_id, *, serial_number, make, model_name, exclude_id=None):
    """Whether the agency already uses this serial for the same make and model (EQA-2)."""
    if not _available(organization_id):
        return False
    serial_number = " ".join(serial_number.split())
    make = " ".join(make.split())
    model_name = " ".join(model_name.split())
    if not serial_number or not make or not model_name:
        return False
    rows = PropertyAsset.objects.filter(
        organization_id=organization_id,
        serial_number=serial_number,
        make=make,
        model_name=model_name,
    )
    if exclude_id is not None:
        rows = rows.exclude(pk=exclude_id)
    return rows.exists()


def asset_custody_contexts(user, asset_ids):
    """Return custody names only for Inventory assets at homes where ``user`` has property view."""
    organization_id = str(user.organization_id)
    if not has_module(agency_modules(organization_id), INVENTORY):
        return {}
    rows = property_assets.visible_assets(user).filter(pk__in={str(value) for value in asset_ids})
    return {
        str(row.pk): {
            "custodian": row.custodian.name if row.custodian_id else None,
            "responsible": row.responsible.name if row.responsible_id else None,
        }
        for row in rows.select_related("custodian", "responsible")
    }


def asset_place_history(user, asset_id):
    """Place transitions only, with their prior and new place, time and optional note.

    Nothing for an asset in Inventory whose place the user may not see: ``AssetRecord.place_kind``
    is then NOT_VISIBLE, and the page says that the history is withheld.
    """
    organization_id = str(user.organization_id)
    asset = (
        PropertyAsset.objects.filter(organization_id=organization_id, pk=asset_id)
        .only("item_id", "home_location_id")
        .first()
    )
    inventory_enabled = has_module(agency_modules(organization_id), INVENTORY)
    access = property_assets.Access(user) if inventory_enabled else None
    if asset is not None and _in_inventory(asset):
        if inventory_enabled and not access.allows("property", asset.home_location_id):
            return []
    rows = list(
        PropertyAssetEvent.objects.select_related("location")
        .filter(organization_id=organization_id, asset_id=asset_id)
        .order_by("sequence")
    )
    if not rows:
        return []
    vehicle_ids = [row.place_vehicle_id for row in rows if row.place_vehicle_id]
    vehicle_names = {}
    if vehicle_ids:
        records = _vehicle_records(organization_id, vehicle_ids)
        if records is not None:
            vehicle_names = {str(row.pk): row.display_name for row in records}

    def hidden(event):
        return not _place_visible(
            access,
            asset,
            event.place_kind,
            event.location_id,
            inventory_enabled=inventory_enabled,
        )

    def place(event):
        if hidden(event):
            label = STORAGE_HIDDEN
        elif event.place_kind == "STORAGE":
            label = event.location.name
        elif event.place_kind == "VEHICLE":
            label = vehicle_names.get(str(event.place_vehicle_id), "(vehicle not shown)")
        elif event.place_kind == "NAMED":
            label = event.place_name or "(none)"
        else:
            label = "Not recorded"
        return {"kind": event.place_kind, "label": label}

    history = []
    previous = rows[0]
    for event in rows[1:]:
        if event.event_type == "MOVED":
            from_place = place(previous)
            to_place = place(event)
            history.append(
                {
                    "recorded_at": event.recorded_at,
                    "from_place": from_place,
                    "to_place": to_place,
                    "note": "" if hidden(previous) or hidden(event) else event.reason,
                }
            )
        previous = event
    return list(reversed(history))


def recorded_places(user, places):
    """{key: the name of a place that an asset had}, for a report (EQC-10, RPT-12).

    ``places`` is {key: (asset id, place kind, location id, vehicle id, place name)}, as a record of
    that time has them. Who may see it is decided by today's rights, as in ``asset_place_history``.
    """
    organization_id = str(user.organization_id)
    if not places or not _available(organization_id):
        return dict.fromkeys(places, PLACE_HIDDEN)
    found = {
        str(row.pk): row
        for row in PropertyAsset.objects.filter(
            organization_id=organization_id, pk__in={str(place[0]) for place in places.values()}
        ).only("item_id", "home_location_id")
    }
    location_ids = {str(place[2]) for place in places.values() if place[2]}
    locations = {
        str(pk): name
        for pk, name in StorageLocation.objects.filter(
            organization_id=organization_id, pk__in=location_ids
        ).values_list("pk", "name")
    }
    vehicle_ids = {str(place[3]) for place in places.values() if place[3]}
    records = _vehicle_records(organization_id, vehicle_ids) if vehicle_ids else None
    vehicles = {str(row.pk): row.display_name for row in records or ()}
    inventory_enabled = has_module(agency_modules(organization_id), INVENTORY)
    access = property_assets.Access(user) if inventory_enabled else None

    def name(asset_id, kind, location_id, vehicle_id, place_name):
        asset = found.get(str(asset_id))
        if asset is None:
            return PLACE_HIDDEN
        if not _place_visible(
            access, asset, kind, location_id, inventory_enabled=inventory_enabled
        ):
            return PLACE_HIDDEN if _in_inventory(asset) else STORAGE_HIDDEN
        if kind == "STORAGE":
            return locations.get(str(location_id), STORAGE_HIDDEN)
        if kind == "VEHICLE":
            return vehicles.get(str(vehicle_id), "(vehicle not shown)")
        return (place_name if kind == "NAMED" else None) or "Not recorded"

    return {key: name(*place) for key, place in places.items()}


def places_at(user, moments, *, limit):
    """{key: the name of the asset's place then}; ``moments`` is {key: (asset id, instant)}.

    The place is the last one recorded by that instant. Of each asset's history only the last change
    by the first of these moments is read, and what came after that up to the last one. The answer
    is None when that is more than ``limit`` changes, because without some of them it could be wrong.
    """
    if not moments:
        return {}
    organization_id = str(user.organization_id)
    asset_ids = {str(asset_id) for asset_id, _at in moments.values()}
    first = min(at for _asset_id, at in moments.values())
    last = max(at for _asset_id, at in moments.values())
    before = (
        PropertyAssetEvent.objects.filter(
            organization_id=organization_id, asset_id=OuterRef("pk"), recorded_at__lte=first
        )
        .order_by("-sequence")
        .values("pk")[:1]
    )
    starts = (
        PropertyAsset.objects.filter(organization_id=organization_id, pk__in=asset_ids)
        .annotate(start=Subquery(before))
        .values_list("start", flat=True)
    )
    rows = list(
        PropertyAssetEvent.objects.filter(
            Q(pk__in=[pk for pk in starts if pk is not None])
            | Q(recorded_at__gt=first, recorded_at__lte=last),
            organization_id=organization_id,
            asset_id__in=asset_ids,
        )
        .order_by("sequence")
        .values_list(
            "asset_id", "recorded_at", "place_kind", "location_id", "place_vehicle_id", "place_name"
        )[: limit + 1]
    )
    if len(rows) > limit:
        return None
    of = defaultdict(list)
    for asset_id, *event in rows:
        of[str(asset_id)].append(event)
    places = {}
    for key, (asset_id, at) in moments.items():
        known = of[str(asset_id)]
        count = bisect_right(known, at, key=lambda event: event[0])
        place = known[count - 1][1:] if count else ("UNKNOWN", None, None, None)
        places[key] = (asset_id, *place)
    return recorded_places(user, places)


def asset_check_place_labels(user, asset_id, checks):
    """Display check-time places under the same per-place policy as place history."""
    rows = list(checks)
    if not rows:
        return {}
    organization_id = str(user.organization_id)
    asset = (
        PropertyAsset.objects.filter(organization_id=organization_id, pk=asset_id)
        .only("item_id", "home_location_id")
        .first()
    )
    inventory_enabled = has_module(agency_modules(organization_id), INVENTORY)
    access = property_assets.Access(user) if inventory_enabled else None
    vehicle_ids = {row.get("place_vehicle_id") for row in rows if row.get("place_vehicle_id")}
    location_ids = {row.get("place_location_id") for row in rows if row.get("place_location_id")}
    vehicle_records = _vehicle_records(organization_id, vehicle_ids) if vehicle_ids else []
    vehicle_names = {str(row.pk): row.display_name for row in (vehicle_records or [])}
    storage_names = {
        str(row.pk): row.name
        for row in StorageLocation.objects.filter(
            organization_id=organization_id, pk__in=location_ids
        )
    }
    labels = {}
    for check in rows:
        check_id = str(check.get("id", ""))
        kind = check.get("place_kind")
        location_id = check.get("place_location_id")
        if not _place_visible(
            access, asset, kind, location_id, inventory_enabled=inventory_enabled
        ):
            label = {
                "VEHICLE": "a vehicle",
                "STORAGE": "a storage location",
                "NAMED": "a place",
            }.get(kind, "not recorded")
        elif kind == "STORAGE":
            label = storage_names.get(str(location_id), "a storage location")
        elif kind == "VEHICLE":
            label = vehicle_names.get(str(check.get("place_vehicle_id")), "a vehicle")
        elif kind == "NAMED":
            label = check.get("place_name") or "a place"
        else:
            label = "not recorded"
        labels[check_id] = label
    return labels


def inventory_add_options(user):
    """Choices the caller may use to add an asset to Inventory at a permitted home."""
    organization_id = str(user.organization_id)
    if not has_module(agency_modules(organization_id), INVENTORY):
        return {"enabled": False, "items": [], "variants": [], "homes": [], "conditions": []}
    from cya.inventory.conditions import active_conditions

    access = property_assets.Access(user)
    homes = [
        {"id": str(row.pk), "name": row.name}
        for row in StorageLocation.objects.filter(organization_id=organization_id, state="ACTIVE")
        .exclude(kind="IN_TRANSIT")
        .order_by("name", "id")
        if access.allows("property", row.pk)
    ]
    items = list(
        CatalogItem.objects.filter(
            organization_id=organization_id,
            kind="INVENTORY",
            tracking_mode="INDIVIDUAL",
            active=True,
        ).order_by("name", "id")
    )
    variants = list(
        CatalogVariant.objects.filter(organization_id=organization_id, active=True)
        .select_related("item")
        .order_by("item__name", "internal_id", "id")
    )
    item_choices, items_ambiguous = safe_choice_options(
        ItemChoice(str(row.pk), row) for row in items
    )
    selectable_item_ids = {key for key, _label in item_choices}
    selectable_variants = [
        row
        for row in variants
        if row.item.kind == "INVENTORY"
        and row.item.tracking_mode == "INDIVIDUAL"
        and str(row.item_id) in selectable_item_ids
    ]
    variant_choices, variants_ambiguous = safe_choice_options(
        ItemChoice(str(row.pk), row.item, variant=row) for row in selectable_variants
    )
    variants_by_id = {str(row.pk): row for row in selectable_variants}
    return {
        "enabled": True,
        "items": [{"id": key, "name": label} for key, label in item_choices],
        "variants": [
            {"id": key, "item_id": str(variants_by_id[key].item_id), "name": label}
            for key, label in variant_choices
        ],
        "ambiguous": items_ambiguous or variants_ambiguous,
        "homes": homes,
        "conditions": [
            {"id": str(row.pk), "name": row.name} for row in active_conditions(organization_id)
        ],
    }


def equipment_place_options(user):
    """Places an equipment manager may record without exposing hidden storage locations."""
    organization_id = str(user.organization_id)
    if not module_is_subscribed(EQUIPMENT_MAINTENANCE):
        return {"storage": [], "vehicles": [], "named": []}
    storage = []
    placed = PropertyAsset.objects.filter(organization_id=organization_id)
    if has_module(agency_modules(organization_id), INVENTORY):
        access = property_assets.Access(user)
        visible_location_ids = access.locations("property")
        storage = [
            {"id": str(row.pk), "name": row.name}
            for row in StorageLocation.objects.filter(
                organization_id=organization_id,
                state="ACTIVE",
                pk__in=visible_location_ids,
            )
            .exclude(kind="IN_TRANSIT")
            .order_by("name", "id")[:PLACE_CHOICE_LIMIT]
        ]
        # As in _place_visible: a name used only by assets hidden from this user is not offered.
        placed = placed.filter(
            Q(item__isnull=True)
            | Q(home_location__isnull=True)
            | Q(home_location_id__in=visible_location_ids)
        )
    vehicles = [
        {"id": str(row.pk), "label": row.display_name}
        for row in (_vehicle_records(organization_id, active_only=True) or [])[:500]
    ]
    return {
        "storage": storage,
        "vehicles": vehicles,
        "named": property_assets.named_places(placed, PLACE_CHOICE_LIMIT),
    }


def _equipment_actor(actor):
    if not module_is_subscribed(EQUIPMENT_MAINTENANCE):
        raise CommandRefused("MODULE_UNAVAILABLE")
    from cya.maintenance.access import has_group

    if not has_group(actor.user, EQUIPMENT_MAINTENANCE, "manage_equipment"):
        raise CommandDenied(actor)


def _text(field, value, maximum, *, required=False):
    if not isinstance(value, str) or len(value) > maximum or CONTROL.search(value):
        raise CommandRefused(f"INVALID_ASSET_{field.upper()}")
    value = " ".join(value.split())
    if required and not value:
        raise CommandRefused(f"INVALID_ASSET_{field.upper()}")
    return value


def _equipment_values(values, *, create):
    if not isinstance(values, dict):
        raise CommandRefused("INVALID_ASSET")
    allowed = {"asset_tag", "name", "category", "serial_number", "make", "model_name"}
    if set(values) - allowed or (create and not {"asset_tag", "name"} <= set(values)):
        raise CommandRefused("INVALID_ASSET")
    result = {}
    for field, maximum in (
        ("asset_tag", 64),
        ("name", 200),
        ("category", 100),
        ("serial_number", 100),
        ("make", 100),
        ("model_name", 100),
    ):
        if field in values:
            result[field] = _text(
                field, values[field], maximum, required=field in {"asset_tag", "name"}
            )
    if create:
        for field in allowed - result.keys():
            result[field] = ""
    return result


def _confirm_duplicate(value):
    if not isinstance(value, bool):
        raise CommandRefused("INVALID_CONFIRMATION")
    return value


def _duplicate_confirmation(organization_id, values, *, exclude_id, confirm):
    if (
        duplicate_serial_in_model(
            organization_id,
            serial_number=values.get("serial_number", ""),
            make=values.get("make", ""),
            model_name=values.get("model_name", ""),
            exclude_id=exclude_id,
        )
        and not confirm
    ):
        raise CommandRefused("DUPLICATE_SERIAL_CONFIRMATION_REQUIRED")


def create_equipment_asset(*, values, confirm_duplicate=False, **context):
    """Create one equipment-only row under Equipment's manage-equipment grant (EQA-2)."""
    organization_id = str(context["organization_id"])
    asset_id = str(new_id())
    confirm_duplicate = _confirm_duplicate(confirm_duplicate)
    cleaned = _equipment_values(values, create=True)

    def build(actor):
        _equipment_actor(actor)

        def apply(receipt, current):
            from cya.accounts.models import Organization

            Organization.objects.select_for_update().get(pk=organization_id)
            _equipment_actor(current)
            if PropertyAsset.objects.filter(
                organization_id=organization_id, asset_tag=cleaned["asset_tag"]
            ).exists():
                raise CommandRefused("ASSET_TAG_EXISTS")
            _duplicate_confirmation(
                organization_id, cleaned, exclude_id=None, confirm=confirm_duplicate
            )
            row = PropertyAsset.objects.create(
                id=asset_id,
                organization_id=organization_id,
                status="IN_SERVICE",
                place_kind="UNKNOWN",
                **cleaned,
            )
            property_assets.record_event(receipt, current, row, "CREATED")

        return property_assets._plan(asset_id, apply, {"equipment_asset_created": True})

    build.cya_module = EQUIPMENT_MAINTENANCE
    return property_assets._run(
        context,
        "EQUIPMENT_ASSET_CREATE",
        {"values": cleaned, "confirm_duplicate": confirm_duplicate},
        build,
    )


def update_equipment_asset(*, asset_id, revision, values, confirm_duplicate=False, **context):
    """Edit shared identity only while Inventory is absent or the row is equipment-only."""
    canonical_id(asset_id)
    organization_id = str(context["organization_id"])
    confirm_duplicate = _confirm_duplicate(confirm_duplicate)
    cleaned = _equipment_values(values, create=False)

    def build(actor):
        _equipment_actor(actor)
        expected = property_assets._revision(revision)
        row = PropertyAsset.objects.filter(organization_id=organization_id, pk=asset_id).first()
        if row is None:
            raise CommandRefused("ASSET_NOT_FOUND")
        inventory_on = has_module(agency_modules(organization_id), INVENTORY)
        if inventory_on and row.item_id is not None:
            raise CommandRefused("ASSET_IN_INVENTORY")

        def apply(receipt, current):
            from cya.accounts.models import Organization

            Organization.objects.select_for_update().get(pk=organization_id)
            _equipment_actor(current)
            row = (
                PropertyAsset.objects.select_for_update()
                .filter(organization_id=organization_id, pk=asset_id)
                .first()
            )
            if row is None:
                raise CommandRefused("ASSET_NOT_FOUND")
            if has_module(agency_modules(organization_id), INVENTORY) and row.item_id is not None:
                raise CommandRefused("ASSET_IN_INVENTORY")
            property_assets._stale(row, expected)
            if row.status in property_assets.CLOSED_STATUSES and has_module(
                agency_modules(organization_id), INVENTORY
            ):
                raise CommandRefused("ASSET_CLOSED")
            changed = [field for field, value in cleaned.items() if getattr(row, field) != value]
            if not changed:
                raise CommandRefused("NO_CHANGE")
            if set(changed) & {"serial_number", "make", "model_name"}:
                candidate = {
                    field: cleaned.get(field, getattr(row, field))
                    for field in ("serial_number", "make", "model_name")
                }
                _duplicate_confirmation(
                    organization_id,
                    candidate,
                    exclude_id=row.pk,
                    confirm=confirm_duplicate,
                )
            if (
                "asset_tag" in changed
                and PropertyAsset.objects.filter(
                    organization_id=organization_id, asset_tag=cleaned["asset_tag"]
                )
                .exclude(pk=row.pk)
                .exists()
            ):
                raise CommandRefused("ASSET_TAG_EXISTS")
            for field in changed:
                setattr(row, field, cleaned[field])
            property_assets._save(receipt, current, row, changed, "UPDATED")

        return property_assets._plan(asset_id, apply, {"equipment_asset_updated": True})

    build.cya_module = EQUIPMENT_MAINTENANCE
    return property_assets._run(
        context,
        "EQUIPMENT_ASSET_UPDATE",
        {
            "asset_id": str(asset_id),
            "revision": revision,
            "values": cleaned,
            "confirm_duplicate": confirm_duplicate,
        },
        build,
    )


def move_equipment_asset(
    *,
    asset_id,
    revision,
    place_kind,
    location_id=None,
    vehicle_id=None,
    place_name=None,
    note="",
    **context,
):
    """Move an equipment-managed record to one EQA-3 place, keeping its single event stream."""
    canonical_id(asset_id)
    if location_id is not None:
        canonical_id(location_id)
    if vehicle_id is not None:
        canonical_id(vehicle_id)
    if not isinstance(place_kind, str):
        raise CommandRefused("INVALID_PLACE")
    if place_name is not None and (not isinstance(place_name, str) or len(place_name) > 200):
        raise CommandRefused("INVALID_PLACE")
    if not isinstance(note, str) or len(note) > 2000 or CONTROL.search(note):
        raise CommandRefused("INVALID_REASON")
    note = " ".join(note.split())
    organization_id = str(context["organization_id"])

    def build(actor):
        _equipment_actor(actor)
        expected = property_assets._revision(revision)
        row = PropertyAsset.objects.filter(organization_id=organization_id, pk=asset_id).first()
        if row is None:
            raise CommandRefused("ASSET_NOT_FOUND")
        if has_module(agency_modules(organization_id), INVENTORY) and row.item_id is not None:
            raise CommandRefused("ASSET_IN_INVENTORY")

        def apply(receipt, current):
            from cya.accounts.models import Organization

            Organization.objects.select_for_update().get(pk=organization_id)
            _equipment_actor(current)
            row = (
                PropertyAsset.objects.select_for_update()
                .filter(organization_id=organization_id, pk=asset_id)
                .first()
            )
            if row is None:
                raise CommandRefused("ASSET_NOT_FOUND")
            if has_module(agency_modules(organization_id), INVENTORY) and row.item_id is not None:
                raise CommandRefused("ASSET_IN_INVENTORY")
            property_assets._stale(row, expected)
            if row.status in property_assets.CLOSED_STATUSES and has_module(
                agency_modules(organization_id), INVENTORY
            ):
                raise CommandRefused("ASSET_CLOSED")
            if place_kind == "STORAGE":
                if not has_module(agency_modules(organization_id), INVENTORY):
                    raise CommandRefused("STORAGE_PLACE_REQUIRES_INVENTORY")

                location = (
                    StorageLocation.objects.filter(
                        organization_id=organization_id,
                        pk=location_id,
                        state="ACTIVE",
                    )
                    .exclude(kind="IN_TRANSIT")
                    .first()
                )
                access = property_assets.Access(current.user)
                if location is None or not access.allows("property", location.pk):
                    raise CommandRefused("LOCATION_INVALID")
            place = property_assets._typed_place(
                organization_id,
                place_kind=place_kind,
                location_id=location_id,
                vehicle_id=vehicle_id,
                place_name=place_name,
            )
            if all(getattr(row, key) == value for key, value in place.items()):
                raise CommandRefused("NO_CHANGE")
            for field, value in place.items():
                setattr(row, field, value)
            property_assets._save(
                receipt,
                current,
                row,
                ["location", "place_kind", "place_vehicle_id", "place_name"],
                "MOVED",
                note,
            )

        return property_assets._plan(asset_id, apply, {"equipment_asset_moved": True})

    build.cya_module = EQUIPMENT_MAINTENANCE
    return property_assets._run(
        context,
        "EQUIPMENT_ASSET_MOVE",
        {
            "asset_id": str(asset_id),
            "revision": revision,
            "place_kind": place_kind,
            "location_id": location_id,
            "vehicle_id": vehicle_id,
            "place_name": place_name,
            "note": note,
        },
        build,
    )


SERVICE_STATUSES = ("IN_SERVICE", "OUT_OF_SERVICE")


def set_equipment_asset_status(*, asset_id, revision, status, reason, **context):
    """Mark the asset out of service or back in service (EQC-12), with *manage checks* (MAZ-6).

    The status is the one that Inventory keeps (EQC-14). While the agency has Inventory, that of an
    asset in Inventory is changed only there, with its property permission. The asset is locked before
    the time of the change is taken, so a check made meanwhile is wholly before or after it.
    """
    canonical_id(asset_id)
    organization_id = str(context["organization_id"])
    if status not in SERVICE_STATUSES:
        raise CommandRefused("STATUS_NOT_AVAILABLE")
    if not isinstance(reason, str) or len(reason) > 2000 or CONTROL.search(reason):
        raise CommandRefused("INVALID_REASON")
    reason = " ".join(reason.split())
    if not reason:
        raise CommandRefused("REASON_REQUIRED")

    def build(actor):
        from cya.accounts.models import Organization
        from cya.maintenance.check_policy import check_access

        if not module_is_subscribed(EQUIPMENT_MAINTENANCE):
            raise CommandRefused("MODULE_UNAVAILABLE")
        expected = property_assets._revision(revision)
        Organization.objects.select_for_update().get(pk=organization_id)
        if not check_access(actor.user).may("set_equipment_service_status"):
            raise CommandDenied(actor)
        row = (
            PropertyAsset.objects.select_for_update()
            .filter(organization_id=organization_id, pk=asset_id)
            .first()
        )
        if row is None:
            raise CommandRefused("ASSET_NOT_FOUND")
        if has_module(agency_modules(organization_id), INVENTORY) and row.item_id is not None:
            raise CommandRefused("ASSET_IN_INVENTORY")
        property_assets._stale(row, expected)
        if row.status in property_assets.CLOSED_STATUSES:
            raise CommandRefused("ASSET_CLOSED")
        if row.status not in SERVICE_STATUSES:
            raise CommandRefused("ASSET_PERMANENTLY_ISSUED")
        if row.status == status:
            raise CommandRefused("NO_CHANGE")

        def apply(receipt, current):
            row.status = status
            property_assets._save(receipt, current, row, ["status"], "STATUS_CHANGED", reason)
            event_id = PropertyAssetEvent.objects.values_list("pk", flat=True).get(command=receipt)
            registered_hooks("ASSET_PROBLEMS")["status_changed"](
                receipt, asset_id, status, event_id
            )

        return property_assets._plan(
            asset_id, apply, {"status": status, "reason": reason}, {"status": status}
        )

    build.cya_module = EQUIPMENT_MAINTENANCE
    return property_assets._run(
        context,
        "EQUIPMENT_ASSET_STATUS",
        {"asset_id": str(asset_id), "revision": revision, "status": status, "reason": reason},
        build,
    )


def retire_equipment_asset(*, asset_id, revision, reason, **context):
    return _change_equipment_status(
        asset_id=asset_id, revision=revision, status="RETIRED", reason=reason, **context
    )


def restore_equipment_asset(*, asset_id, revision, reason="", **context):
    return _change_equipment_status(
        asset_id=asset_id, revision=revision, status=None, reason=reason, **context
    )


def _change_equipment_status(*, asset_id, revision, status, reason, **context):
    canonical_id(asset_id)
    organization_id = str(context["organization_id"])
    if not isinstance(reason, str) or len(reason) > 2000 or CONTROL.search(reason):
        raise CommandRefused("INVALID_REASON")
    reason = " ".join(reason.split())
    if status == "RETIRED" and not reason:
        raise CommandRefused("REASON_REQUIRED")
    command_type = "EQUIPMENT_ASSET_RETIRE" if status else "EQUIPMENT_ASSET_RESTORE"

    def build(actor):
        _equipment_actor(actor)
        expected = property_assets._revision(revision)
        if not PropertyAsset.objects.filter(organization_id=organization_id, pk=asset_id).exists():
            raise CommandRefused("ASSET_NOT_FOUND")

        def apply(receipt, current):
            from cya.accounts.models import Organization

            Organization.objects.select_for_update().get(pk=organization_id)
            _equipment_actor(current)
            row = (
                PropertyAsset.objects.select_for_update()
                .filter(organization_id=organization_id, pk=asset_id)
                .first()
            )
            if row is None:
                raise CommandRefused("ASSET_NOT_FOUND")
            if has_module(agency_modules(organization_id), INVENTORY) and row.item_id is not None:
                raise CommandRefused("ASSET_IN_INVENTORY")
            property_assets._stale(row, expected)
            if status == "RETIRED":
                if row.status not in {"IN_SERVICE", "OUT_OF_SERVICE"}:
                    raise CommandRefused("ASSET_CLOSED")
                row.status = "RETIRED"
            else:
                if row.status != "RETIRED":
                    raise CommandRefused("ASSET_NOT_RETIRED")
                previous = (
                    PropertyAssetEvent.objects.filter(asset=row)
                    .exclude(status__in=property_assets.CLOSED_STATUSES)
                    .order_by("-sequence")
                    .first()
                )
                if previous is None:
                    raise CommandRefused("ASSET_RESTORE_UNAVAILABLE")
                row.status = previous.status
            property_assets._save(receipt, current, row, ["status"], "STATUS_CHANGED", reason)

        return property_assets._plan(
            asset_id,
            apply,
            {"status": status or "RESTORED", "reason": reason},
            {"status": status or "RESTORED"},
        )

    build.cya_module = EQUIPMENT_MAINTENANCE
    return property_assets._run(
        context,
        command_type,
        {"asset_id": str(asset_id), "revision": revision, "reason": reason},
        build,
    )
