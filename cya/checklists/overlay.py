"""Effective checklist resolution: template version (+) override version as of instant T (SPEC CHK-6).

apply_overlay() is the pure ADD / REMOVE / REPLACE merge. resolve_checklist()
reads published rows, picks each side as of T, applies the overlay, maps
template slots to the vehicle's own slot rows and applies temporary stocking
deviations (SPEC 4.5). Both fail closed: an inconsistent overlay, an override
bound to a template version other than the governing one, or a slot the vehicle
lacks raises instead of silently dropping or inventing a requirement. Nothing
here writes; unpublished (draft) versions are never resolved.

Content that is frozen once published (a version's definitions and override entries, its kit
placements, item requirement map rows and requirement version rows) is read through
published_cache; what is in force at T is always selected from the database (issue #278).
"""

from dataclasses import dataclass, field
from datetime import datetime

from cya.checklists import published_cache
from cya.checklists.models import (
    ChecklistItemDef,
    ChecklistPublication,
    Compartment,
    KitInstance,
    StockingDeviation,
    Vehicle,
    VehicleOverrideItem,
    VehicleSystem,
)


class ResolutionError(ValueError):
    """The effective checklist cannot be determined; the caller must not guess."""


class OverlayError(ResolutionError):
    """An override entry does not fit the template version it overlays."""


class NoEffectiveVersionError(ResolutionError):
    """No published template version is effective at the instant."""


class StaleOverrideError(ResolutionError):
    """The effective override overlays a template version other than the governing one."""


class MissingSlotError(ResolutionError):
    """A definition names a slot the vehicle has no effective row for."""


@dataclass(frozen=True)
class Requirement:
    """One item requirement as defined; placement ids are the definition's own references."""

    item_id: str
    definition_id: str
    source: str  # "TEMPLATE" or "OVERRIDE"
    display_order: int
    kind: str
    instructions: str
    expected_quantity: int | None
    unit: str | None
    allowed_outcomes: tuple[str, ...]
    compartment_id: str | None
    system_id: str | None
    kit_id: str | None
    expiration_tracked: bool = False
    # Limits, step and choices of a measurement (cya.checklists.measurement); None without any.
    measurement_rules: dict | None = field(default=None, hash=False)
    # SPEC 6.0.0 CHK-11: the vehicle item requirement a row outside a kit inspects, and its
    # version in force at the resolution instant, whose place and requirements replace the
    # row's own (CHK-5). None before the organization's item-requirement cutover.
    item_requirement_id: str | None = None
    item_requirement_version_id: str | None = None
    # Assignment run pinned by a physical kit-presence requirement.
    kit_event_id: str | None = None


@dataclass(frozen=True)
class OverrideEntry:
    item_id: str
    action: str
    definition: Requirement | None


@dataclass(frozen=True)
class ResolvedItem:
    """A requirement resolved for one vehicle at one instant."""

    requirement: Requirement
    compartment_id: str | None  # the vehicle's own effective compartment row
    compartment_label: str | None
    system_id: str | None
    system_label: str | None
    effective_quantity: int | None  # alternate during a valid deviation, else expected
    deviation_id: str | None
    # The vehicle's own active kits in the item's kit slot as (id, label): zero, one or several.
    # Never the template's kit instance; the check records which one was present (SPEC 4.2).
    kits: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ResolvedKitLine:
    """One line of the vehicle's kit list in force: exactly required_count in a slot (KDEF-9)."""

    requirement_id: str
    compartment_id: str  # the vehicle's own effective compartment row in the line's slot
    compartment_label: str
    required_count: int
    display_order: int


@dataclass(frozen=True)
class ResolvedPlacement:
    """A kit definition the checklist inspects, resolved for one vehicle (SPEC 4.6 KDEF-4).

    lines come from the vehicle's kit list in force at as_of (KDEF-9); kits are the vehicle's
    instances of the definition at as_of, in any compartment, from the assignment history.
    Obligations do not read placements yet; a later part of issue #129 adds that.
    """

    placement_id: str
    definition_id: str
    definition_key: str
    definition_label: str
    display_order: int
    lines: tuple[ResolvedKitLine, ...] = ()
    # (kit id, label, compartment row id or "" when the slot has no effective row), by label.
    kits: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class ResolvedChecklist:
    vehicle_id: str
    as_of: datetime
    template_version_id: str
    override_version_id: str | None
    items: tuple[ResolvedItem, ...]
    placements: tuple[ResolvedPlacement, ...] = ()


def apply_overlay(template_items, entries):
    """Return the template requirements with ADD / REMOVE / REPLACE entries applied."""
    resolved = {requirement.item_id: requirement for requirement in template_items}
    seen = set()
    for entry in entries:
        if entry.item_id in seen:
            raise OverlayError(f"item {entry.item_id} has more than one override entry")
        seen.add(entry.item_id)
        if entry.action == "REMOVE":
            if entry.definition is not None:
                raise OverlayError(f"REMOVE of item {entry.item_id} must not carry a definition")
            if resolved.pop(entry.item_id, None) is None:
                raise OverlayError(f"REMOVE of item {entry.item_id} that the template lacks")
        elif entry.action in ("ADD", "REPLACE"):
            definition = entry.definition
            if definition is None or definition.item_id != entry.item_id:
                raise OverlayError(f"{entry.action} of item {entry.item_id} needs its definition")
            if (entry.action == "ADD") == (entry.item_id in resolved):
                raise OverlayError(
                    f"{entry.action} of item {entry.item_id} conflicts with the template"
                )
            resolved[entry.item_id] = definition
        else:
            raise OverlayError(f"unknown override action {entry.action!r}")
    return sorted(resolved.values(), key=lambda r: (r.display_order, r.item_id))


def requirement_from_fields(fields, source, definition_id=""):
    """Build a Requirement from validated definition fields (see validation.py)."""
    return Requirement(
        item_id=fields["item_id"],
        definition_id=definition_id,
        source=source,
        display_order=fields["display_order"],
        kind=fields["kind"],
        instructions=fields["instructions"],
        expected_quantity=fields["expected_quantity"],
        unit=fields["unit"],
        allowed_outcomes=tuple(fields["allowed_outcomes"]),
        compartment_id=fields["compartment_id"],
        system_id=fields["system_id"],
        kit_id=fields["kit_id"],
        expiration_tracked=fields.get("expiration_tracked", False),
        measurement_rules=fields.get("measurement_rules"),
    )


def requirement_from_definition(definition, source):
    return requirement_from_fields(
        {
            "item_id": definition.item_id,
            "display_order": definition.display_order,
            "kind": definition.kind,
            "instructions": definition.instructions,
            "expected_quantity": definition.expected_quantity,
            "unit": definition.unit,
            "allowed_outcomes": definition.allowed_outcomes,
            "compartment_id": definition.compartment_id,
            "system_id": definition.system_id,
            "kit_id": definition.kit_id,
            "expiration_tracked": definition.expiration_tracked,
            "measurement_rules": definition.measurement_rules,
        },
        source,
        definition.pk,
    )


def _latest_publication(queryset, as_of, revision_field, recorded_before=None):
    queryset = queryset.filter(effective_at__lte=as_of)
    if recorded_before is not None:
        queryset = queryset.filter(recorded_at__lt=recorded_before)
    return (
        queryset.order_by("-effective_at", f"-{revision_field}")
        .select_related("checklist_version", "override_version")
        .first()
    )


def effective_template_version(organization_id, template_id, as_of):
    """The template version effective at as_of, without any vehicle override, or None."""
    publication = _latest_publication(
        ChecklistPublication.objects.filter(
            organization_id=organization_id, checklist_version__template_id=template_id
        ),
        as_of,
        "checklist_version__revision",
    )
    return publication.checklist_version if publication else None


def governing_versions(
    organization_id, vehicle_id, template_id, as_of, recorded_before=None, template_version_id=None
):
    """Return (template version, override version or None) effective at as_of.

    With recorded_before, only publications recorded strictly before that instant count: what
    would have governed as the records stood then (used to judge a change against a window).

    With template_version_id, that version is used instead of the latest one, provided it was
    in force by as_of: the version printed on an outage paper form governs a paper entry even
    if a later version has replaced it since (SPEC 8.0.0 LATE-4). Its override is the latest one
    in force that overlays that same version, or none.
    """
    publications = ChecklistPublication.objects.filter(organization_id=organization_id)
    if template_version_id is None:
        chosen = publications.filter(checklist_version__template_id=template_id)
        overrides = {"override_version__template_version__template_id": template_id}
    else:
        chosen = publications.filter(
            checklist_version__template_id=template_id, checklist_version_id=template_version_id
        )
        overrides = {"override_version__template_version_id": template_version_id}
    template_publication = _latest_publication(
        chosen, as_of, "checklist_version__revision", recorded_before
    )
    if template_publication is None:
        raise NoEffectiveVersionError(f"template {template_id} has no version effective at {as_of}")
    override_publication = _latest_publication(
        publications.filter(override_version__vehicle_id=vehicle_id, **overrides),
        as_of,
        "override_version__revision",
        recorded_before,
    )
    version = template_publication.checklist_version
    override = override_publication.override_version if override_publication else None
    if override is not None and override.template_version_id != version.pk:
        raise StaleOverrideError(
            f"override {override.pk} overlays template version {override.template_version_id}, "
            f"but {version.pk} governs at {as_of}; publish a matching override version"
        )
    return version, override


def stale_override_vehicle_ids(organization_id, template_id, as_of):
    """Vehicles whose effective override overlays a different template version than governs.

    Resolution fails closed for these vehicles (StaleOverrideError). Operators run this after
    publishing a template version with a future effective instant, then publish matching
    override versions before that instant.
    """
    stale = []
    for vehicle_id in Vehicle.objects.filter(
        organization_id=organization_id, active=True
    ).values_list("pk", flat=True):
        try:
            governing_versions(organization_id, vehicle_id, template_id, as_of)
        except StaleOverrideError:
            stale.append(vehicle_id)
    return sorted(stale)


def _requirements(version, override):
    template_items = [
        requirement_from_definition(definition, "TEMPLATE")
        for definition in ChecklistItemDef.objects.filter(checklist_version=version)
    ]
    entries = []
    if override is not None:
        defs = {
            definition.pk: definition
            for definition in ChecklistItemDef.objects.filter(override_version=override)
        }
        for entry in VehicleOverrideItem.objects.filter(override_version=override):
            definition = defs.get(entry.definition_id)
            entries.append(
                OverrideEntry(
                    entry.item_id,
                    entry.action,
                    requirement_from_definition(definition, "OVERRIDE") if definition else None,
                )
            )
    return apply_overlay(template_items, entries)


def _published_requirements(version, override):
    """_requirements of a published version and override, cached per pair (issue #278).

    Only for versions that governing_versions chose, which are published and so frozen.
    """
    key = (str(version.pk), str(override.pk) if override is not None else "")
    cached = published_cache.lookup(published_cache.version_requirements, key)
    if cached is None:
        cached = tuple(_requirements(version, override))
        published_cache.remember_for_resolution(
            published_cache.version_requirements, [(key, cached)]
        )
    return list(cached)


@dataclass(frozen=True)
class RequirementVersionContent:
    """The fields of a vehicle item requirement version a resolution uses (append-only row)."""

    version_id: str
    requirement_id: str
    kind: str
    instructions: str
    expected_quantity: int | None
    unit: str | None
    allowed_outcomes: tuple[str, ...]
    compartment_id: str | None
    system_id: str | None
    expiration_tracked: bool
    measurement_rules: dict | None = field(default=None, hash=False)


def _requirement_owners(definition_ids):
    """Item definition id -> its item requirement id, for rows mapped to one (CHK-11).

    Map rows are append-only and one per definition, so a row once read is cached. A definition
    with no map row yet (before its organization's cutover) is read again every time.
    """
    from cya.checklists.models import ItemRequirementMap

    owner, missing = {}, []
    for definition_id in definition_ids:
        cached = published_cache.lookup(published_cache.item_requirement_map, definition_id)
        if cached is None:
            missing.append(definition_id)
        elif cached:
            owner[definition_id] = cached
    if missing:
        found = [
            (str(definition_id), str(requirement_id) if requirement_id else "")
            for definition_id, requirement_id in ItemRequirementMap.objects.filter(
                item_def_id__in=missing
            ).values_list("item_def_id", "requirement_id")
        ]
        published_cache.remember_for_resolution(published_cache.item_requirement_map, found)
        owner.update(
            (definition_id, requirement) for definition_id, requirement in found if requirement
        )
    return owner


def _requirement_version_contents(version_ids):
    """Requirement version id -> RequirementVersionContent (append-only rows, cached)."""
    from cya.checklists.models import VehicleItemRequirementVersion

    contents, missing = {}, []
    for version_id in version_ids:
        cached = published_cache.lookup(published_cache.requirement_versions, version_id)
        if cached is None:
            missing.append(version_id)
        else:
            contents[version_id] = cached
    if missing:
        found = []
        for row in VehicleItemRequirementVersion.objects.filter(pk__in=missing).values_list(
            "pk",
            "requirement_id",
            "kind",
            "instructions",
            "expected_quantity",
            "unit",
            "allowed_outcomes",
            "compartment_id",
            "system_id",
            "expiration_tracked",
            "measurement_rules",
        ):
            content = RequirementVersionContent(
                version_id=str(row[0]),
                requirement_id=str(row[1]),
                kind=row[2],
                instructions=row[3],
                expected_quantity=row[4],
                unit=row[5],
                allowed_outcomes=tuple(row[6]),
                compartment_id=str(row[7]) if row[7] else None,
                system_id=str(row[8]) if row[8] else None,
                expiration_tracked=row[9],
                measurement_rules=row[10],
            )
            found.append((content.version_id, content))
        published_cache.remember_for_resolution(published_cache.requirement_versions, found)
        contents.update(found)
    return contents


def _with_item_requirements(requirements, as_of, recorded_before=None):
    """Each row outside a kit with the vehicle item requirement version in force at as_of.

    SPEC 6.0.0 CHK-5, CHK-11: a row's requirement is in its item_requirement_map row; its place and requirements are the requirement
    version's in force at as_of, so changing a requirement changes it for every checklist from
    its effective instant (AC-42 (4)). Rows of no requirement are returned unchanged.
    """
    from dataclasses import replace

    from cya.checklists.models import VehicleItemRequirementVersion

    ids = [str(r.definition_id) for r in requirements if r.definition_id and not r.kit_id]
    if not ids:
        return requirements
    owner = _requirement_owners(ids)
    if not owner:
        return requirements
    # Which version is in force at as_of is never cached: only ids are read here, in the same
    # order as before, and each chosen version's content comes from the append-only row cache.
    versions = VehicleItemRequirementVersion.objects.filter(
        requirement_id__in=set(owner.values()), effective_at__lte=as_of
    )
    if recorded_before is not None:
        versions = versions.filter(recorded_at__lt=recorded_before)
    current = {}
    for requirement_id, version_id in versions.order_by("effective_at").values_list(
        "requirement_id", "pk"
    ):
        current[str(requirement_id)] = str(version_id)
    contents = _requirement_version_contents(set(current.values()))
    result = []
    for requirement in requirements:
        version_id = current.get(owner.get(str(requirement.definition_id)))
        if version_id is None:
            result.append(requirement)
            continue
        version = contents[version_id]
        result.append(
            replace(
                requirement,
                kind=version.kind,
                instructions=version.instructions,
                expected_quantity=version.expected_quantity,
                unit=version.unit,
                allowed_outcomes=version.allowed_outcomes,
                compartment_id=version.compartment_id,
                system_id=version.system_id,
                expiration_tracked=version.expiration_tracked,
                measurement_rules=version.measurement_rules,
                item_requirement_id=version.requirement_id,
                item_requirement_version_id=version.version_id,
            )
        )
    return result


def resolved_requirements(version, override):
    """The template version's requirements with the override applied (CHK-6 before 5.0.0).

    Used by the SPEC 5.0.0 migration to materialize each vehicle's effective checklist.
    """
    return _requirements(version, override)


def vehicle_slots(kind, vehicle_id, reference_ids, as_of):
    """Map a referenced slot row id to the vehicle's own latest effective row of that slot.

    kind is "compartment" or "system". A reference the vehicle has no effective row for maps
    to None; callers decide whether that is an error.
    """
    model = {"compartment": Compartment, "system": VehicleSystem}[kind]
    if not reference_ids:
        return {}
    slot_of = dict(model.objects.filter(pk__in=reference_ids).values_list("pk", "stable_slot_id"))
    rows = model.objects.filter(
        vehicle_id=vehicle_id, stable_slot_id__in=set(slot_of.values()), effective_at__lte=as_of
    ).order_by("stable_slot_id", "-revision")
    latest = {}
    for row in rows:
        latest.setdefault(row.stable_slot_id, row)
    return {ref: latest.get(slot) for ref, slot in slot_of.items()}


def vehicle_kits(vehicle_id, reference_ids):
    """Map a referenced kit id to the vehicle's own active kits in the same compartment slot.

    A kit is a physical object bound to one vehicle (SPEC 4.2), so a definition's kit is a
    template reference naming a slot, never an instance to propagate. Vehicles carry a
    variable number of a kit (none, one or several): the result is every active kit the
    vehicle keeps in that slot, possibly empty, ordered by label. Which one was present is
    recorded on each check.
    """
    if not reference_ids:
        return {}
    own = {}
    for kit in KitInstance.objects.filter(
        vehicle_id=vehicle_id, active=True, compartment__isnull=False
    ).select_related("compartment"):
        own.setdefault(kit.compartment.stable_slot_id, []).append((kit.label, kit.pk))
    result = {}
    from cya.kits.history import slot_of_reference_kit  # imported late: kits depends on checklists

    for ref in KitInstance.objects.filter(pk__in=reference_ids):
        slot = slot_of_reference_kit(ref.pk)  # the slot it was first placed in, even if it moved
        found = sorted(own.get(slot, [])) if slot else []
        result[ref.pk] = tuple((pk, label) for label, pk in found)
    return result


def _active_deviations(organization_id, vehicle_id, item_ids, as_of):
    """Tail revision recorded by as_of per item, kept only while its window is open."""
    tails = {}
    for deviation in StockingDeviation.objects.filter(
        organization_id=organization_id,
        vehicle_id=vehicle_id,
        item_id__in=item_ids,
        recorded_at__lte=as_of,
    ).order_by("item_id", "-revision"):
        tails.setdefault(deviation.item_id, deviation)
    return {
        item_id: deviation
        for item_id, deviation in tails.items()
        if deviation.valid_from <= as_of < deviation.valid_until
    }


def _resolved_placements(organization_id, vehicle_id, template_version_id, as_of, recorded_before):
    """The kit definitions the version inspects, as this vehicle resolves them (KDEF-4, KDEF-9).

    Kits come from the kit assignment history (with the same recorded_before cutoff), never the
    current kit rows, so a later move or deactivation does not change a past resolution.
    """
    # Imported late: the kits app depends on checklists.
    from cya.kits.history import kits_on_vehicle
    from cya.kits.kit_lists import kit_list_effective_at
    from cya.kits.models import (
        ChecklistKitPlacement,
        KitDefinition,
        KitInstanceDefinition,
        VehicleKitRequirement,
    )

    # A published version's placements are frozen with it (kits migration 0007): cached per
    # version as (placement id, definition id, display order).
    key = str(template_version_id)
    placements = published_cache.lookup(published_cache.version_placements, key)
    if placements is None:
        placements = tuple(
            (str(pk), str(definition_id), display_order)
            for pk, definition_id, display_order in ChecklistKitPlacement.objects.filter(
                checklist_version_id=template_version_id
            )
            .order_by("display_order", "id")
            .values_list("pk", "definition_id", "display_order")
        )
        published_cache.remember_for_resolution(
            published_cache.version_placements, [(key, placements)]
        )
    if not placements:
        return ()
    definitions = {
        str(d.pk): d
        for d in KitDefinition.objects.filter(
            pk__in={definition for _, definition, _ in placements}
        )
    }
    kit_list = kit_list_effective_at(organization_id, vehicle_id, as_of, recorded_before)
    lines = (
        list(VehicleKitRequirement.objects.filter(version=kit_list).order_by("display_order", "id"))
        if kit_list
        else []
    )
    on_vehicle = kits_on_vehicle(organization_id, vehicle_id, as_of, recorded_before)
    kit_definitions = {
        str(kit): str(definition)
        for kit, definition in KitInstanceDefinition.objects.filter(
            kit_id__in=on_vehicle
        ).values_list("kit_id", "definition_id")
    }
    labels = {
        str(pk): label
        for pk, label in KitInstance.objects.filter(pk__in=on_vehicle).values_list("pk", "label")
    }
    by_slot = {}  # stable slot id -> the vehicle's own effective compartment row
    slot_rows = vehicle_slots(
        "compartment", vehicle_id, {str(line.compartment_id) for line in lines}, as_of
    )
    for row in Compartment.objects.filter(
        vehicle_id=vehicle_id, stable_slot_id__in=set(on_vehicle.values()), effective_at__lte=as_of
    ).order_by("stable_slot_id", "-revision"):
        by_slot.setdefault(str(row.stable_slot_id), row)
    resolved = []
    for placement_id, definition_id, display_order in placements:
        definition = definitions[definition_id]
        own_lines = []
        for line in lines:
            if str(line.definition_id) != str(definition.pk):
                continue
            row = slot_rows.get(str(line.compartment_id))
            if row is None:
                raise MissingSlotError(
                    f"vehicle {vehicle_id} has no effective slot for kit list line {line.pk} at {as_of}"
                )
            own_lines.append(
                ResolvedKitLine(
                    requirement_id=str(line.pk),
                    compartment_id=str(row.pk),
                    compartment_label=row.label,
                    required_count=line.required_count,
                    display_order=line.display_order,
                )
            )
        kits = sorted(
            (labels[kit_id], kit_id, str(by_slot[slot].pk) if slot in by_slot else "")
            for kit_id, slot in on_vehicle.items()
            if kit_definitions.get(kit_id) == str(definition.pk)
        )
        resolved.append(
            ResolvedPlacement(
                placement_id=placement_id,
                definition_id=str(definition.pk),
                definition_key=definition.key,
                definition_label=definition.label,
                display_order=display_order,
                lines=tuple(own_lines),
                kits=tuple((kit_id, label, row) for label, kit_id, row in kits),
            )
        )
    return tuple(resolved)


def resolve_checklist(
    *,
    organization_id,
    vehicle_id,
    template_id,
    as_of,
    recorded_before=None,
    template_version_id=None,
):
    """Effective checklist for one vehicle at as_of (a timezone-aware instant).

    recorded_before (optional, timezone-aware) ignores publications recorded at or after it.
    template_version_id (optional) resolves that printed version instead of the latest one
    (governing_versions; SPEC 8.0.0 LATE-4).
    """
    if not isinstance(as_of, datetime) or as_of.tzinfo is None:
        raise ValueError("as_of must be a timezone-aware datetime")
    if not Vehicle.objects.filter(organization_id=organization_id, pk=vehicle_id).exists():
        raise ResolutionError(f"vehicle {vehicle_id} is not in organization {organization_id}")
    version, override = governing_versions(
        organization_id, vehicle_id, template_id, as_of, recorded_before, template_version_id
    )
    requirements = _with_item_requirements(
        _published_requirements(version, override), as_of, recorded_before
    )
    compartments = vehicle_slots(
        "compartment",
        vehicle_id,
        {r.compartment_id for r in requirements if r.compartment_id},
        as_of,
    )
    systems = vehicle_slots(
        "system", vehicle_id, {r.system_id for r in requirements if r.system_id}, as_of
    )
    kits = vehicle_kits(vehicle_id, {r.kit_id for r in requirements if r.kit_id})
    deviations = _active_deviations(
        organization_id,
        vehicle_id,
        [r.item_id for r in requirements if r.kind == "QUANTITY"],
        as_of,
    )
    items = []
    for requirement in requirements:
        compartment = compartments.get(requirement.compartment_id)
        system = systems.get(requirement.system_id)
        if (requirement.compartment_id and compartment is None) or (
            requirement.system_id and system is None
        ):
            raise MissingSlotError(
                f"vehicle {vehicle_id} has no effective slot for item {requirement.item_id} "
                f"at {as_of}"
            )
        deviation = deviations.get(requirement.item_id)
        items.append(
            ResolvedItem(
                requirement=requirement,
                compartment_id=compartment.pk if compartment else None,
                compartment_label=compartment.label if compartment else None,
                system_id=system.pk if system else None,
                system_label=system.label if system else None,
                effective_quantity=(
                    deviation.alternate_quantity if deviation else requirement.expected_quantity
                ),
                deviation_id=deviation.pk if deviation else None,
                kits=kits.get(requirement.kit_id, ()),
            )
        )
    return ResolvedChecklist(
        vehicle_id=vehicle_id,
        as_of=as_of,
        template_version_id=version.pk,
        override_version_id=override.pk if override else None,
        items=tuple(items),
        placements=_resolved_placements(
            organization_id, vehicle_id, version.pk, as_of, recorded_before
        ),
    )


__all__ = [
    "MissingSlotError",
    "NoEffectiveVersionError",
    "OverlayError",
    "OverrideEntry",
    "Requirement",
    "ResolutionError",
    "ResolvedChecklist",
    "ResolvedItem",
    "ResolvedPlacement",
    "StaleOverrideError",
    "apply_overlay",
    "governing_versions",
    "requirement_from_definition",
    "requirement_from_fields",
    "resolve_checklist",
    "resolved_requirements",
    "stale_override_vehicle_ids",
    "vehicle_slots",
]
