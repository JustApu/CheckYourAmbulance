"""Ambulance expiration warnings: what is expiring soon (SPEC 18.0.0 AEX-1 to AEX-3; issue #609).

AEX-1 warns from the most recently verified expirations: each current kit seal's and cabinet
seal's marked earliest expiration, and each item that recorded an expiration on the inspection
that made that seal. Ordinary check records carry no expiration date, so a vehicle item records
one only in a sealed scope. Only seals still counting are read (SEALED or AUDIT_PENDING): an open
seal has no verified expiration, and an expired one is SEAL-8's (and CAB-6's) to handle. A seal
marked "no expiration" is never warned.

An entry is "expiring within N days" for the smallest interval N with 0 <= days left <= N,
counted in the station's zone; the expiration day itself is 0 days left, because an item is
usable on its expiration date (OQ-46). The intervals are the Ambulance checks override, else the
agency default (EXW-4); with none, nothing is warned.

This module only reads (AEX-3, EXW-5): seal verification, substitution, obligations and
readiness never call it, so a warning cannot invalidate a seal or change readiness.
"""

from datetime import date
from zoneinfo import ZoneInfo

from django.utils import timezone

from cya.checklists.models import Item, Vehicle
from cya.core.expiry_warnings import VEHICLE_CHECKS, classify, effective_days
from cya.seals.models import SealEvent, SealInspection, SealInspectionItem
from cya.seals.readers import subjects_by_vehicle

COUNTING = frozenset({"SEALED", "AUDIT_PENDING"})
MAX_VEHICLES = 500


def _entry(vehicle, subject, expires_on, today, intervals, sealed_on, **extra):
    days_left = (expires_on - today).days
    interval = classify(days_left, intervals)
    if interval is None:
        return None
    return {
        "vehicle_id": str(vehicle.pk),
        "vehicle": vehicle.display_name,
        "subject_kind": subject["kind"],
        "subject_id": subject["id"],
        "subject": subject["label"],
        "seal_id": subject["seal_id"],
        "sealed_on": sealed_on,
        "expires_on": expires_on,
        "days_left": days_left,
        "interval": interval,
        **extra,
    }


def warnings(organization_id, *, at=None):
    """Every current Ambulance expiration warning of the organization, soonest first.

    A fixed number of queries whatever the fleet size (Home reads it on every load).
    """
    intervals = effective_days(organization_id, VEHICLE_CHECKS)
    if not intervals:
        return []
    at = at or timezone.now()
    vehicles = list(
        Vehicle.objects.select_related("organization")
        .filter(organization_id=organization_id, active=True)
        .order_by("display_name", "pk")[: MAX_VEHICLES + 1]
    )
    if len(vehicles) > MAX_VEHICLES:
        raise ValueError("expiration warnings exceed their supported size")
    if not vehicles:
        return []
    zone = ZoneInfo(vehicles[0].organization.station_zone)
    today = at.astimezone(zone).date()
    by_vehicle = subjects_by_vehicle(organization_id, vehicles, at=at)
    counting = {
        row["seal_id"]: (vehicle, row)
        for vehicle in vehicles
        for row in by_vehicle[str(vehicle.pk)]
        if row["state"] in COUNTING and row["seal_id"] and not row["no_expiration"]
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
        if row["expiration"]:
            entry = _entry(
                vehicle,
                row,
                date.fromisoformat(row["expiration"]),
                today,
                intervals,
                sealed_on[seal_id],
                what="seal",
                sealed_at=sealed_at[seal_id],
            )
            if entry:
                result.append(entry)
    inspections = dict(
        SealInspection.objects.filter(
            organization_id=organization_id, reseal_id__in=list(counting)
        ).values_list("pk", "reseal_id")
    )
    items = list(
        SealInspectionItem.objects.filter(
            organization_id=organization_id,
            inspection_id__in=list(inspections),
            expiration__isnull=False,
        )
        .order_by("expiration", "pk")
        .values("inspection_id", "item_id", "instance_key", "expiration")
    )
    labels = dict(
        Item.objects.filter(
            organization_id=organization_id, pk__in={row["item_id"] for row in items}
        ).values_list("pk", "label")
    )
    for item in items:
        seal_id = str(inspections[item["inspection_id"]])
        vehicle, row = counting[seal_id]
        entry = _entry(
            vehicle,
            row,
            item["expiration"],
            today,
            intervals,
            sealed_on[seal_id],
            what="item",
            sealed_at=sealed_at[seal_id],
            item_id=str(item["item_id"]),
            item=labels.get(item["item_id"], "Item"),
            instance_key=str(item["instance_key"]),
        )
        if entry:
            result.append(entry)
    return sorted(
        result,
        key=lambda e: (e["expires_on"], e["vehicle"].casefold(), e["subject"].casefold()),
    )
