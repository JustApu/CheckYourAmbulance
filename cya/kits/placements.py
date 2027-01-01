"""Kit definitions a checklist version inspects (SPEC 4.6 KDEF-4, issue #129 part 4a).

A placement names a kit definition only. Assignment history determines which physical instances
a vehicle is expected to carry; the placement selects which definition the checklist inspects. validate_placements checks the
placements a template draft carries; check_publishable checks them again when the version is
published; placements_of reads a version's rows. Obligations do not use placements yet (KDEF-8:
slot-placed kit items keep working until a later part of issue #129).
"""

from cya.authorization.backend import canonical_id
from cya.checklists.validation import ChecklistValidationError, is_count
from cya.kits.models import ChecklistKitPlacement, KitDefinition, KitDefinitionPublication

FIELDS = frozenset({"definition_id", "display_order"})


def _reference(value, model, organization_id, where):
    try:
        canonical_id(value)
    except (TypeError, ValueError):
        raise ChecklistValidationError(f"{where} must be a canonical UUID") from None
    row = model.objects.filter(organization_id=organization_id, pk=value).first()
    if row is None:
        raise ChecklistValidationError(f"{where} {value} does not exist in the organization")
    return row


def validate_placements(organization_id, placements):
    """Model fields for each placement of a template draft, or raise naming its position."""
    if not isinstance(placements, list):
        raise ChecklistValidationError("placements must be a list")
    validated, seen = [], set()
    for index, spec in enumerate(placements):
        where = f"placements[{index}]"
        if not isinstance(spec, dict) or set(spec) != FIELDS:
            raise ChecklistValidationError(f"{where} needs exactly {sorted(FIELDS)}")
        if not is_count(spec["display_order"]):
            raise ChecklistValidationError(f"{where} display_order must be a nonnegative integer")
        definition = _reference(
            spec["definition_id"], KitDefinition, organization_id, f"{where} definition_id"
        )
        if not definition.active:
            raise ChecklistValidationError(f"{where} kit definition {definition.key!r} is inactive")
        if definition.pk in seen:
            raise ChecklistValidationError(f"{where} places kit {definition.key!r} twice")
        seen.add(definition.pk)
        validated.append(
            {"definition_id": str(definition.pk), "display_order": spec["display_order"]}
        )
    return validated


def placements_of(checklist_version_id):
    return list(
        ChecklistKitPlacement.objects.filter(checklist_version_id=checklist_version_id).order_by(
            "display_order", "id"
        )
    )


def check_publishable(placements):
    """Every placed definition must be active and have a published version (KDEF-2, KDEF-4).

    Locks the placed definitions in id order until the publishing command commits, so a
    concurrent set_kit_definition_active (which locks the same row) cannot deactivate one
    between this check and the publication.
    """
    locked = {
        str(d.pk): d
        for d in KitDefinition.objects.select_for_update()
        .filter(pk__in={p.definition_id for p in placements})
        .order_by("pk")
    }
    for placement in placements:
        definition = locked[str(placement.definition_id)]
        if not definition.active:
            raise ChecklistValidationError(f"placed kit definition {definition.key!r} is inactive")
        if not KitDefinitionPublication.objects.filter(version__definition=definition).exists():
            raise ChecklistValidationError(
                f"placed kit definition {definition.key!r} has no published version"
            )


KIT_DEFINITION_SOURCE = "KIT_DEFINITION"


def definition_version_at(organization_id, definition_id, at, recorded_before=None):
    """The version id of a kit definition in force at `at`, as the records stood, or None."""
    publications = KitDefinitionPublication.objects.filter(
        organization_id=organization_id, version__definition_id=definition_id, effective_at__lte=at
    )
    if recorded_before is not None:
        publications = publications.filter(recorded_at__lt=recorded_before)
    latest = publications.order_by("-effective_at").values_list("version_id", flat=True).first()
    return str(latest) if latest else None


def placed_contents(organization_id, resolved, item_id, at, recorded_before=None, printed=None):
    """The item as content of each kit of each definition the checklist places (KDEF-4, KDEF-7).

    For each placement whose definition, in the version in force at `at`, lists the item: one
    ResolvedItem per instance of that definition on the vehicle (resolved.placements kits, from
    the assignment history), located in that instance's own compartment and with kits holding
    only that instance; or one item with no compartment and no kits when none is present (a
    check then reports that the kit is not on the vehicle). Its requirement's definition_id is
    the kit_definition_item id, its source KIT_DEFINITION, and its kit_id the placement id (so
    the item counts as inside a kit).

    printed, when given, maps a kit definition id to the kit-definition version printed on the
    kit reference a paper entry used (SPEC 8.0.0 LATE-4); that version is used in place of the
    one in force, and a placement with no printed version contributes nothing.
    """
    listed = _listed_contents(
        organization_id, resolved, at, recorded_before, printed, item_id=item_id
    )
    return _contents_of_item(resolved, listed, str(item_id), _kit_compartments(resolved))


def _kit_compartments(resolved):
    """{compartment id: row} of every compartment a placed kit is in."""
    # Imported late: overlay is imported by the checklists app, which the kits app depends on.
    from cya.checklists.models import Compartment

    return {
        str(row.pk): row
        for row in Compartment.objects.filter(
            pk__in={c for p in resolved.placements for _k, _l, c in p.kits if c}
        )
    }


def _listed_contents(organization_id, resolved, at, recorded_before, printed, item_id=None):
    """{placement id: {item id: content entry}} in display order, for each placement with a
    version in force (or printed); only that item's entries when item_id is given."""
    from cya.kits.models import KitDefinitionItem

    versions = {}
    for placement in resolved.placements:
        version_id = (
            definition_version_at(organization_id, placement.definition_id, at, recorded_before)
            if printed is None
            else printed.get(str(placement.definition_id))
        )
        if version_id is not None:
            versions[placement.placement_id] = str(version_id)
    if not versions:
        return {}
    entries = KitDefinitionItem.objects.filter(version_id__in=set(versions.values()))
    if item_id is not None:
        entries = entries.filter(item_id=item_id)
    by_version = {}
    for content in entries.order_by("display_order", "id"):
        by_version.setdefault(str(content.version_id), {})[str(content.item_id)] = content
    return {
        placement_id: by_version.get(version_id, {})
        for placement_id, version_id in versions.items()
    }


def _contents_of_item(resolved, listed, item_id, rows):
    """placed_contents for one item, from contents and compartments already read."""
    from cya.checklists.overlay import Requirement, ResolvedItem

    found = []
    for placement in resolved.placements:
        content = listed.get(placement.placement_id, {}).get(item_id)
        if content is None:
            continue
        located = [
            (rows.get(compartment), ((kit_id, label),))
            for kit_id, label, compartment in placement.kits
        ] or [(None, ())]
        for row, kits in located:
            requirement = Requirement(
                item_id=str(content.item_id),
                definition_id=str(content.pk),
                source=KIT_DEFINITION_SOURCE,
                display_order=content.display_order,
                kind=content.kind,
                instructions=content.instructions,
                expected_quantity=content.expected_quantity,
                unit=content.unit,
                allowed_outcomes=tuple(content.allowed_outcomes),
                compartment_id=str(row.pk) if row else None,
                system_id=None,
                kit_id=placement.placement_id,
                expiration_tracked=content.expiration_tracked,
                measurement_rules=content.measurement_rules,
            )
            found.append(
                ResolvedItem(
                    requirement=requirement,
                    compartment_id=str(row.pk) if row else None,
                    compartment_label=row.label if row else None,
                    system_id=None,
                    system_label=None,
                    effective_quantity=content.expected_quantity,
                    deviation_id=None,
                    kits=kits,
                )
            )
    return found


def placed_content_item_ids(placements):
    """Items checks of the placed definitions need locks for: every item any published version
    lists, and each definition's presence item (KDEF-12)."""
    from cya.kits.models import KitDefinitionItem

    definition_ids = [p.definition_id for p in placements]
    contents = (
        KitDefinitionItem.objects.filter(
            version__definition_id__in=definition_ids,
            version__in=KitDefinitionPublication.objects.values("version_id"),
        )
        .values_list("item_id", flat=True)
        .distinct()
    )
    presence = KitDefinition.objects.filter(pk__in=definition_ids).values_list(
        "presence_item_id", flat=True
    )
    return list({*contents, *presence})


def placed_items(organization_id, resolved, at, recorded_before=None, printed=None):
    """Every content entry of every placed kit present on the vehicle, one ResolvedItem per kit.

    printed is as for placed_contents: the kit-definition versions printed on the kit reference
    a paper entry used (SPEC 8.0.0 LATE-4); a placement with no printed version lists nothing.

    Contents and compartments are read once for all entries: asking placed_contents per entry
    repeated its queries for every placement, so a checklist read grew with entries times kits
    (issue #883).
    """
    if not resolved.placements:
        return []
    listed = _listed_contents(organization_id, resolved, at, recorded_before, printed)
    rows = _kit_compartments(resolved)
    items = []
    for placement in resolved.placements:
        for item_id in listed.get(placement.placement_id, {}):
            items.extend(_contents_of_item(resolved, listed, item_id, rows))
    unique = {}
    for item in items:
        if item.kits:  # a placement with no instance present has nothing to inspect
            unique[(item.requirement.definition_id, item.requirement.kit_id, item.kits[0][0])] = (
                item
            )
    return list(unique.values())


def is_kit_content(definition_id):
    """True when the id names a placed kit definition's content entry, not a checklist item."""
    from cya.kits.models import KitDefinitionItem

    return KitDefinitionItem.objects.filter(pk=definition_id).exists()


def content_columns(definition_id):
    """A scope row's content source columns from one content id.

    The id names a checklist item definition, a placed kit definition's content entry, or (for
    a legacy kit presence check, KDEF-12) a kit list line. A physical presence row instead names
    its kit instance; exactly one source column is set.
    """
    from cya.kits.models import VehicleKitRequirement

    columns = {"definition_id": None, "kit_definition_item_id": None, "kit_requirement_id": None}
    if definition_id is None:
        return columns
    if is_kit_content(definition_id):
        return columns | {"kit_definition_item_id": str(definition_id)}
    if VehicleKitRequirement.objects.filter(pk=definition_id).exists():
        return columns | {"kit_requirement_id": str(definition_id)}
    return columns | {"definition_id": str(definition_id)}
