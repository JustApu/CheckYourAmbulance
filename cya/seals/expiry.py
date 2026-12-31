"""Vehicle expiration warnings: what is expiring soon or has expired (SPEC 10.15 AEX-1 to AEX-3).

AEX-1 warns from the date in use (cya.seals.dates_in_use, EXD-6) of each item that a vehicle's
checklists require with a date, loose or in a kit, and from each current kit seal's and cabinet
seal's marked earliest expiration. Only seals still counting are read (SEALED or AUDIT_PENDING):
an open seal has no verified expiration, and an expired one is SEAL-8's (and CAB-6's) to handle.
A seal marked "no expiration" is never warned.

An entry is "expiring within N days" for the smallest interval N with 0 <= days left <= N,
counted in the station's zone; the expiration day itself is 0 days left, because an item is
usable on its expiration date (OQ-46). The intervals are the Vehicle checks override, else the
agency default (EXW-4); with none, nothing is warned in advance. From the day after its date an
item is *Expired* (AEX-3), whatever the intervals.

This module only reads (AEX-3, EXW-5): seal verification, substitution, obligations and
readiness never call it, so a warning cannot invalidate a seal or change readiness.

Home reads this on every load. The dates come from a fixed number of queries whatever the fleet
size, for every item that any definition tracks. Then only a vehicle with a date to show has its
checklists resolved, to leave out what it is no longer required to carry.
"""

from collections import defaultdict
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Exists, OuterRef
from django.utils import timezone

from cya.checklists.item_requirements import has_cutover
from cya.checklists.models import (
    ChecklistItemDef,
    Item,
    KitInstance,
    Vehicle,
    VehicleItemRequirementVersion,
)
from cya.core.expiry_warnings import VEHICLE_CHECKS, classify, effective_days
from cya.kits.models import KitDefinitionItem, KitInstanceDefinition
from cya.seals.dates_in_use import DateKey, dates_in_use
from cya.seals.models import SealEvent, SealInspection, SealInspectionItem
from cya.seals.readers import subjects_by_vehicle

COUNTING = frozenset({"SEALED", "AUDIT_PENDING"})
MAX_VEHICLES = 500
# Physical stocks of dated items on those vehicles. Nothing else limits how many kits a vehicle
# has, and every stock's date is needed to know which is soonest.
MAX_STOCKS = 100_000


def _entry(vehicle, expires_on, today, intervals, **extra):
    """One warning, or None when the date is neither near nor, for an item, over."""
    days_left = (expires_on - today).days
    interval = classify(days_left, intervals) if intervals else None
    expired = extra["what"] == "item" and days_left < 0
    if interval is None and not expired:
        return None
    return {
        "vehicle_id": str(vehicle.pk),
        "vehicle": vehicle.display_name,
        "expires_on": expires_on,
        "days_left": days_left,
        "interval": interval,
        "expired": expired,
        **extra,
    }


def _of_seal(row, sealed_on):
    return {
        "subject_kind": row["kind"],
        "subject_id": row["id"],
        "subject": row["label"],
        "seal_id": row["seal_id"],
        "sealed_on": sealed_on,
    }


def _within_bound(found, times=1):
    """found, unless it is more than one pass may hold; a cut list would hide warnings."""
    if len(found) > times * MAX_STOCKS:
        raise ValueError("expiration warnings exceed their supported size")
    return found


def _bounded(rows, times=1):
    """The rows of a queryset, read no further than one past the bound (times: rows per stock)."""
    return _within_bound(list(rows[: times * MAX_STOCKS + 1]), times)


def _tracked_keys(organization_id, vehicle_ids, at):
    """Every stock on these vehicles that some definition tracks: at least what is required."""
    later = VehicleItemRequirementVersion.objects.filter(
        requirement_id=OuterRef("requirement_id"),
        effective_at__gt=OuterRef("effective_at"),
        effective_at__lte=at,
    )
    keys = {
        DateKey(str(vehicle_id), str(item_id), None, str(requirement_id))
        for vehicle_id, item_id, requirement_id in _bounded(
            VehicleItemRequirementVersion.objects.filter(
                ~Exists(later),
                organization_id=organization_id,
                vehicle_id__in=vehicle_ids,
                effective_at__lte=at,
                expiration_tracked=True,
            ).values_list("vehicle_id", "item_id", "requirement_id")
        )
    }
    listed = ChecklistItemDef.objects.filter(
        organization_id=organization_id, expiration_tracked=True
    )
    if not has_cutover(organization_id):
        for item_id in _bounded(
            listed.filter(kit__isnull=True).values_list("item_id", flat=True).distinct()
        ):
            keys |= {DateKey(vehicle_id, str(item_id)) for vehicle_id in vehicle_ids}
            _within_bound(keys)
    kits = dict(
        _bounded(
            KitInstance.objects.filter(
                organization_id=organization_id, vehicle_id__in=vehicle_ids, active=True
            ).values_list("pk", "vehicle_id")
        )
    )
    if not kits:
        return keys
    # A checklist from before kit definitions names a kit's items itself. Each of these items, and
    # each item of a definition in use, is a stock of at least one kit: the bound holds for them.
    in_any_kit = {
        str(item_id)
        for item_id in _bounded(
            listed.filter(kit__isnull=False).values_list("item_id", flat=True).distinct()
        )
    }
    definitions = dict(
        KitInstanceDefinition.objects.filter(
            organization_id=organization_id, kit_id__in=list(kits)
        ).values_list("kit_id", "definition_id")
    )
    of_definition = defaultdict(set)
    for definition_id, item_id in _bounded(
        KitDefinitionItem.objects.filter(
            organization_id=organization_id,
            version__definition_id__in=set(definitions.values()),
            expiration_tracked=True,
        )
        .values_list("version__definition_id", "item_id")
        .distinct()
    ):
        of_definition[str(definition_id)].add(str(item_id))
    for kit_id, vehicle_id in kits.items():
        for item_id in of_definition[str(definitions.get(kit_id))] | in_any_kit:
            keys.add(DateKey(str(vehicle_id), item_id, str(kit_id), None))
        _within_bound(keys)
    return keys


def _required(organization_id, vehicle_id, at):
    """{DateKey: place} the vehicle's checklists require, or None when they cannot be read.

    A checklist that cannot be resolved must not hide a warning, so its items stay warned.
    """
    from cya.attention.checklist import ChecklistQueryError, tracked_stock

    try:
        return tracked_stock(organization_id, vehicle_id, at)
    except ChecklistQueryError:
        return None


def warnings(organization_id, *, at=None):
    """Every current expiration warning of the organization, soonest (and so expired) first."""
    organization_id = str(organization_id)
    intervals = effective_days(organization_id, VEHICLE_CHECKS)
    at = at or timezone.now()
    vehicles = {
        str(vehicle.pk): vehicle
        for vehicle in Vehicle.objects.select_related("organization")
        .filter(organization_id=organization_id, active=True)
        .order_by("display_name", "pk")[: MAX_VEHICLES + 1]
    }
    if len(vehicles) > MAX_VEHICLES:
        raise ValueError("expiration warnings exceed their supported size")
    if not vehicles:
        return []
    zone = ZoneInfo(next(iter(vehicles.values())).organization.station_zone)
    today = at.astimezone(zone).date()
    by_vehicle = subjects_by_vehicle(organization_id, list(vehicles.values()), at=at)
    counting = {
        row["seal_id"]: (vehicle, row)
        for vehicle_id, vehicle in vehicles.items()
        for row in by_vehicle[vehicle_id]
        if row["state"] in COUNTING and row["seal_id"]
    }
    sealed_at = {
        str(pk): recorded_at
        for pk, recorded_at in SealEvent.objects.filter(
            organization_id=organization_id, pk__in=list(counting)
        ).values_list("pk", "recorded_at")
    }
    sealed_on = {pk: instant.astimezone(zone).date() for pk, instant in sealed_at.items()}
    result = []
    for seal_id, (vehicle, row) in counting.items():
        if row["expiration"] and not row["no_expiration"]:
            result.append(
                _entry(
                    vehicle,
                    date.fromisoformat(row["expiration"]),
                    today,
                    intervals,
                    what="seal",
                    since=sealed_at[seal_id],
                    **_of_seal(row, sealed_on[seal_id]),
                )
            )
    sealed = _sealed_keys(organization_id, counting)
    stocks = _within_bound(_tracked_keys(organization_id, list(vehicles), at) | set(sealed))
    dates = dates_in_use(organization_id, stocks, at=at)
    horizon = today + timedelta(days=max(intervals, default=-1))
    near = {
        key: found
        for key, found in dates.items()
        if found.expires_on <= horizon or found.expires_on < today
    }
    # A seal from before the item requirements names a loose item without one: show it once.
    named = {(key.vehicle_id, key.item_id) for key in near if key.requirement_id}
    near = {
        key: found
        for key, found in near.items()
        if key.kit_id or key.requirement_id or (key.vehicle_id, key.item_id) not in named
    }
    labels = _labels(organization_id, near)
    required = {}
    for key, found in near.items():
        seal_id = sealed.get(key)
        under_seal = seal_id is not None and found.source_id == seal_id
        if under_seal:
            vehicle, row = counting[seal_id]
            subject = _of_seal(row, sealed_on[seal_id])
        else:
            if key.vehicle_id not in required:
                required[key.vehicle_id] = _required(organization_id, key.vehicle_id, at)
            places = required[key.vehicle_id]
            if places is not None and key not in places:
                continue
            vehicle = vehicles[key.vehicle_id]
            subject = {
                "subject_kind": "kit" if key.kit_id else "place",
                "subject_id": key.kit_id,
                "subject": (places or {}).get(key),
                "seal_id": None,
                "sealed_on": None,
            }
        result.append(
            _entry(
                vehicle,
                found.expires_on,
                today,
                intervals,
                what="item",
                since=found.read_at,
                item_id=key.item_id,
                item=labels.get(key.item_id, "Item"),
                kit_id=key.kit_id,
                item_requirement_id=key.requirement_id,
                **subject,
            )
        )
    return sorted(
        (entry for entry in result if entry),
        key=lambda e: (e["expires_on"], e["vehicle"].casefold(), (e["subject"] or "").casefold()),
    )


def _sealed_keys(organization_id, counting):
    """{DateKey: seal id} for the items inspected when each counting seal was made."""
    vehicle_of = {seal_id: str(vehicle.pk) for seal_id, (vehicle, _row) in counting.items()}
    inspections = {
        pk: str(reseal_id)
        for pk, reseal_id in SealInspection.objects.filter(
            organization_id=organization_id, reseal_id__in=list(counting)
        ).values_list("pk", "reseal_id")
    }
    # An item in a sealed kit in a sealed cabinet has a row for each of the two seals.
    rows = _bounded(
        SealInspectionItem.objects.filter(
            organization_id=organization_id,
            inspection_id__in=list(inspections),
            expiration__isnull=False,
        )
        .order_by("recorded_at", "pk")
        .values_list(
            "inspection_id", "item_id", "kit_id", "item_requirement_version__requirement_id"
        ),
        times=2,
    )
    return {
        DateKey(
            vehicle_of[inspections[inspection_id]],
            str(item_id),
            str(kit_id) if kit_id else None,
            str(requirement_id) if requirement_id else None,
        ): inspections[inspection_id]
        for inspection_id, item_id, kit_id, requirement_id in rows
    }


def _labels(organization_id, keys):
    if not keys:
        return {}
    return {
        str(pk): label
        for pk, label in Item.objects.filter(
            organization_id=organization_id, pk__in={key.item_id for key in keys}
        ).values_list("pk", "label")
    }
