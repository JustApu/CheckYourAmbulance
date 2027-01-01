"""Bounded, organization-scoped seal status and fresh-inspection views."""

from collections import defaultdict
from zoneinfo import ZoneInfo

from django.db.models import Q
from django.utils import timezone

from cya.checklists.models import Compartment, Item, KitInstance, Vehicle
from cya.kits.models import KitDefinition
from cya.kits.sealable import LOOKUP_LIMIT, kit_sealable
from cya.seals.commands import MAX_EVENTS, _event_state
from cya.seals.models import SealEvent
from cya.seals.reliance import compartment_designation_starts, kit_designation_starts, relied_on
from cya.seals.scope import MAX_SCOPE, resolve_kit_lines, resolve_kit_presence, resolve_scope

DESIGNATION_VEHICLES = 50  # vehicles per compartment-designation read (its revision bound)


def _bounded(query, limit):
    rows = list(query[: limit + 1])
    if len(rows) > limit:
        raise ValueError("seal view exceeds its supported size")
    return rows


def _vehicle(organization_id, vehicle_id):
    vehicle = (
        Vehicle.objects.select_related("organization")
        .filter(organization_id=organization_id, pk=vehicle_id, active=True)
        .first()
    )
    if vehicle is None:
        raise LookupError("vehicle unavailable")
    return vehicle


def _audit_source(stream):
    """PROGRAM when the pending audit was selected by an audit program (SPEC 18.0.0 KAUD-3), else
    MANUAL (SEAL-7)."""
    request = next((e for e in reversed(stream) if e.event_type == "AUDIT_REQUEST"), None)
    return "PROGRAM" if request is not None and request.audit_selection_id else "MANUAL"


def subjects(organization_id, vehicle_id, *, at=None):
    """List current sealable compartments and physical kits, with their current event tips."""
    vehicle = _vehicle(organization_id, vehicle_id)
    return subjects_by_vehicle(organization_id, [vehicle], at=at)[str(vehicle.pk)]


def subjects_by_vehicle(organization_id, vehicles, *, at=None):
    """{vehicle id: subjects()} for several vehicles of one organization in a fixed number of
    queries (issue #609: Home reads every vehicle's seals, so its cost must not grow per vehicle).
    Each vehicle's list is exactly what subjects() returns for it."""
    at = at or timezone.now()
    vehicles = {str(v.pk): v for v in vehicles}
    if not vehicles:
        return {}
    compartments = _bounded(
        Compartment.objects.filter(
            organization_id=organization_id, vehicle_id__in=list(vehicles), effective_at__lte=at
        ).order_by("vehicle_id", "stable_slot_id", "-effective_at", "-revision"),
        MAX_SCOPE * len(vehicles),
    )
    latest = {}
    for row in compartments:
        latest.setdefault((str(row.vehicle_id), str(row.stable_slot_id)), row)
    latest = {key: row for key, row in latest.items() if row.sealable and not row.retired}
    kits = _bounded(
        KitInstance.objects.filter(
            organization_id=organization_id, vehicle_id__in=list(vehicles), active=True
        )
        .select_related("compartment")
        .order_by("pk"),
        MAX_SCOPE * len(vehicles),
    )
    sealed_kits = {}
    kit_ids = [str(kit.pk) for kit in kits]
    for first in range(0, len(kit_ids), LOOKUP_LIMIT):
        sealed_kits.update(kit_sealable(organization_id, kit_ids[first : first + LOOKUP_LIMIT], at))
    kits = [kit for kit in kits if str(kit.pk) in sealed_kits]
    events = _bounded(
        SealEvent.objects.filter(organization_id=organization_id, recorded_at__lte=at)
        .filter(
            Q(kit_id__in=[kit.pk for kit in kits])
            | Q(
                vehicle_id__in=list(vehicles),
                kit__isnull=True,
                compartment_slot_id__in={slot for _v, slot in latest},
            )
        )
        .order_by("sequence", "pk"),
        MAX_EVENTS * len(vehicles),
    )
    streams = defaultdict(list)
    for event in events:
        key = (
            ("kit", str(event.kit_id))
            if event.kit_id
            else ("slot", str(event.vehicle_id), str(event.compartment_slot_id))
        )
        streams[key].append(event)
    # SEAL-10, CAB-7 (issue #608 review): a seal applied before the current designation began is
    # not relied on; the page asks for a break and a fresh full inspection. Read for every vehicle
    # at once, in chunks within each lookup's bound (issue #609 reads Home's vehicles together).
    starts = {}
    relied_kits = [str(kit.pk) for kit in kits]
    for first in range(0, len(relied_kits), LOOKUP_LIMIT):
        starts.update(
            (("kit", k), v)
            for k, v in kit_designation_starts(
                organization_id, relied_kits[first : first + LOOKUP_LIMIT], at
            ).items()
        )
    vehicle_ids = sorted(vehicles)
    slot_ids = {slot for _v, slot in latest}
    for first in range(0, len(vehicle_ids), DESIGNATION_VEHICLES):
        starts.update(
            (("slot", owner, slot), start)
            for (owner, slot), start in compartment_designation_starts(
                organization_id,
                vehicle_ids[first : first + DESIGNATION_VEHICLES],
                at,
                slot_ids=slot_ids,
            ).items()
        )

    # Checklist rows name a cabinet by the revision their checklist was published with, so each
    # cabinet carries every revision id it has had (issue #882).
    revisions = defaultdict(list)
    for row in compartments:
        revisions[(str(row.vehicle_id), str(row.stable_slot_id))].append(str(row.pk))

    def state(key, kind, subject_id, label, today, slot_id=None):
        stream = streams[key]
        seal, pending = _event_state(stream, as_of=at)
        status = (
            "OPEN"
            if seal is None
            else "AUDIT_PENDING"
            if pending
            else "RESEAL_REQUIRED"
            if not relied_on(seal, starts.get(key))
            else (
                "EXPIRED" if seal.expiration is not None and seal.expiration < today else "SEALED"
            )
        )
        return {
            "kind": kind,
            "id": subject_id,
            "label": label,
            "state": status,
            "tip_id": str(stream[-1].pk) if stream else None,
            "seal_id": str(seal.pk) if seal else None,
            "expiration": seal.expiration.isoformat() if seal and seal.expiration else None,
            "no_expiration": bool(seal and seal.no_expiration),
            "audit_pending": pending,
            "audit_source": _audit_source(stream) if pending else None,
            "slot_id": slot_id,
        }

    result = {}
    for vehicle_id, vehicle in vehicles.items():
        today = at.astimezone(ZoneInfo(vehicle.organization.station_zone)).date()
        rows = [
            state(("slot", vehicle_id, slot), "slot", slot, row.label, today)
            | {"compartment_ids": revisions[(vehicle_id, slot)]}
            for (owner, slot), row in latest.items()
            if owner == vehicle_id
        ]
        rows.extend(
            state(
                ("kit", str(kit.pk)),
                "kit",
                str(kit.pk),
                kit.label,
                today,
                str(kit.compartment.stable_slot_id) if kit.compartment_id else None,
            )
            for kit in kits
            if str(kit.vehicle_id) == vehicle_id
        )
        result[vehicle_id] = sorted(
            rows, key=lambda row: (row["kind"], row["label"].casefold(), row["id"])
        )
    return result


def inspection_scope(organization_id, vehicle_id, kind, subject_id, *, at=None):
    """Show the current configured requirements, never prior certified observations."""
    _vehicle(organization_id, vehicle_id)
    at = at or timezone.now()
    match = next(
        (
            row
            for row in subjects(organization_id, vehicle_id, at=at)
            if row["kind"] == kind and row["id"] == subject_id
        ),
        None,
    )
    if match is None:
        raise LookupError("seal subject unavailable")
    items, assignments = resolve_scope(
        organization_id,
        vehicle_id,
        at,
        kit_id=subject_id if kind == "kit" else None,
        slot_id=subject_id if kind == "slot" else None,
    )
    labels = dict(
        Item.objects.filter(
            organization_id=organization_id, pk__in={r.item_id for r in items}
        ).values_list("pk", "label")
    )
    kit_labels = dict(
        KitInstance.objects.filter(organization_id=organization_id, pk__in=assignments).values_list(
            "pk", "label"
        )
    )
    if len(labels) != len({r.item_id for r in items}) or len(kit_labels) != len(assignments):
        raise ValueError("seal scope labels are unavailable")
    kit_presence = resolve_kit_presence(organization_id, vehicle_id, assignments, at)
    presence_labels = dict(
        Item.objects.filter(
            organization_id=organization_id, pk__in={row.item_id for row in kit_presence}
        ).values_list("pk", "label")
    )
    if len(presence_labels) != len({row.item_id for row in kit_presence}):
        raise ValueError("kit presence labels are unavailable")
    lines = (
        resolve_kit_lines(organization_id, vehicle_id, subject_id, at, assignments)
        if kind == "slot"
        else ()
    )
    definitions = {
        str(row.pk): row
        for row in KitDefinition.objects.filter(
            organization_id=organization_id, pk__in={line.definition_id for line in lines}
        )
    }
    if len(definitions) != len({line.definition_id for line in lines}):
        raise ValueError("seal kit definitions are unavailable")
    checklist_versions = {}
    if lines:
        from cya.attention.checklist import vehicle_checklist

        for row in vehicle_checklist(organization_id, vehicle_id, as_of=at).rows:
            if row.kit_requirement_id and row.checklist_version_id:
                checklist_versions.setdefault(
                    str(row.kit_requirement_id), str(row.checklist_version_id)
                )
    return {
        "subject": match,
        "items": [
            {
                "item_id": item.item_id,
                "kit_id": item.kit_id,
                "label": labels[item.item_id],
                "kit_label": kit_labels.get(item.kit_id),
                "kind": item.kind,
                "expected_quantity": item.expected_quantity,
                "unit": item.unit,
                "expiration_tracked": item.expiration_tracked,
                "allowed_outcomes": list(item.allowed_outcomes),
                "measurement_rules": item.measurement_rules,
            }
            for item in items
        ],
        "kit_presence": [
            {
                "kit_id": row.kit_id,
                "assignment_event_id": row.assignment_event_id,
                "item_id": row.item_id,
                "checklist_version_id": row.checklist_version_id,
                "kit_label": kit_labels[row.kit_id],
                "label": presence_labels[row.item_id],
            }
            for row in kit_presence
        ],
        "kit_lines": [
            {
                "line_id": line.line_id,
                "label": definitions[line.definition_id].label,
                "item_id": str(definitions[line.definition_id].presence_item_id),
                "required_count": line.required_count,
                "checklist_version_id": checklist_versions.get(line.line_id),
            }
            for line in lines
        ],
    }
