"""Printable outage checklists and kit reference (issue #9 Part A, SPEC §17.8 DEP-11).

The app is online-only, so crews record checks on paper during an outage. The outage sheet lists
the vehicle's current checklist rows, grouped the way the checklist screen groups them, with
blank space to record the result by hand. A kit gets one row, not its contents: the crew either
confirms the seal or checks the contents against the separate kit reference, which is printed
once per checklist revision and laminated (owner decisions on issue #9). Each sealed kit and
sealable compartment also prints a paper reseal section listing everything its seal covers, with
blanks for fresh counts and expiration dates and for the new seal's marking, used only when the
seal is broken and resealed during an outage (SPEC 8.5.0 SEAL-1, CAB-9). Both documents carry
only checklist definitions: no check results, crew names or other personal data.
"""

from dataclasses import dataclass, field

from django.utils.safestring import mark_safe

from cya.checklists.measurement import rules_text
from cya.checklists.models import (
    ChecklistItemDef,
    ChecklistTemplate,
    ChecklistVersion,
    Compartment,
)
from cya.checklists.overlay import effective_template_version
from cya.kits.sealable import kit_sealable

OUTCOME_LABELS = {
    "PASSED": "Pass",
    "FAILED": "Fail",
    "UNABLE_TO_INSPECT": "Unable",
    "NOT_APPLICABLE": "N/A",
}
# Kinds whose result is written as a number rather than only ticked (SPEC 4.4).
VALUE_KINDS = frozenset({"QUANTITY", "MEASUREMENT", "VEHICLE_READING"})
REFERENCE_ITEM_LIMIT = 5000  # kit item definitions read for one reference document
REFERENCE_TEMPLATE_LIMIT = 200  # checklist templates read for one reference document


@dataclass
class PrintRow:
    label: str
    instructions: str
    outcomes: tuple
    expected: str
    value_unit: str | None
    limits: str = ""  # a measurement's limits, step or choices (DEP-11)
    expiration: bool = False  # a blank for the expiration date (EXD-1)


@dataclass
class ResealRow:
    """One line of a paper reseal section: a fresh result, count and expiration date."""

    label: str
    expected: str
    outcomes: tuple
    value_unit: str | None  # a blank for a fresh count or value, with its unit; None for none
    expiration: bool  # a blank for a fresh expiration date (expiration-tracked items)
    limits: str = ""


@dataclass
class ResealSection:
    """What a seal covers, printed for a reseal during an outage (SPEC 8.5.0 SEAL-1, CAB-9).

    kit_versions names the kit-definition version each listed kit's contents come from, which
    a paper entry batch names (LATE-4).
    """

    heading: str
    rows: list = field(default_factory=list)
    kit_versions: list = field(default_factory=list)  # [(kit definition label, version id)]


@dataclass
class PrintSection:
    heading: str
    rows: list = field(default_factory=list)
    # A sealable compartment (SPEC 10.2 CAB-9) prints one seal-or-contents row, not its items.
    sealed: bool = False
    compartment_id: str | None = None  # a sealed section's compartment, as the rows name it
    reseal: ResealSection | None = None


@dataclass
class KitRow:
    label: str
    place: str
    # Designated sealed (SEAL-1): the row offers the seal; otherwise contents are checked.
    sealed: bool = False
    # Inside a sealable compartment, whose intact seal covers the kit (CAB-2).
    in_sealed_compartment: bool = False
    kit_id: str | None = None
    reseal: ResealSection | None = None


def _expected(kind, quantity, unit):
    if kind != "QUANTITY" or quantity is None:
        return ""
    return f"{quantity} {unit}" if unit else str(quantity)


def _value_unit(row):
    """The unit printed beside the blank value box, or None when no value is written."""
    if row.kind not in VALUE_KINDS:
        return None
    return row.unit or ""


def _print_row(row):
    return PrintRow(
        label=row.item_label,
        instructions=row.instructions,
        outcomes=tuple(OUTCOME_LABELS.get(code, code) for code in row.allowed_outcomes),
        expected=_expected(row.kind, row.expected_quantity, row.unit),
        value_unit=_value_unit(row),
        limits=rules_text(row.measurement_rules, row.unit),
        expiration=row.expiration_tracked and row.kind != "VEHICLE_READING",
    )


def _section_key(row):
    """Rows group by compartment, then vehicle system, else vehicle-wide.

    A checklist item with no position prints in its own "Not placed" section (SPEC 5.0.0 CHK-9,
    DEP-11), which is never a sealed section: a cabinet seal never covers it (CAB-2).
    """
    if getattr(row, "not_placed", False):
        return ("not-placed", None), "Not placed"
    if row.compartment_label:
        return ("compartment", row.compartment_id), row.compartment_label
    if row.system_label:
        return ("system", row.system_id), row.system_label
    return ("vehicle", None), "Vehicle-wide"


def outage_sheet(rows, sealable_compartments=frozenset(), sealed_kits=frozenset()):
    """(sections, kits): the vehicle's own rows by place in checklist order, and one row per kit
    instance in order of first appearance. A kit's contents are on the kit reference instead.

    sealable_compartments holds the compartment ids (as rows name them) designated sealable at
    the sheet's instant; sealed_kits the kit ids designated sealed then. A sealable compartment
    becomes one sealed section with no item rows, including one that holds only kits.
    """
    found, kits = {}, {}
    for row in rows:
        sealed_place = bool(row.compartment_id) and str(row.compartment_id) in sealable_compartments
        if sealed_place and ("compartment", row.compartment_id) not in found:
            found[("compartment", row.compartment_id)] = PrintSection(
                heading=row.compartment_label, sealed=True, compartment_id=str(row.compartment_id)
            )
        if row.kit_id:
            if row.kit_id not in kits:
                kits[row.kit_id] = KitRow(
                    label=row.kit_label,
                    place=row.compartment_label or "",
                    sealed=str(row.kit_id) in sealed_kits,
                    in_sealed_compartment=sealed_place,
                    kit_id=str(row.kit_id),
                )
            continue
        key, heading = _section_key(row)
        if key not in found:
            found[key] = PrintSection(heading=heading)
        if not found[key].sealed:
            found[key].rows.append(_print_row(row))
    return list(found.values()), list(kits.values())


def sealable_designations(organization_id, checklist):
    """(sealable compartment ids, sealed kit ids) for a vehicle checklist, at its instant.

    A row's compartment id is the slot revision in force at that instant (vehicle_slots), so
    its sealable flag is the designation then (CAB-1). Kit designations come from the
    append-only kit_seal_designation history (SEAL-1).
    """
    compartment_ids = {str(r.compartment_id) for r in checklist.rows if r.compartment_id}
    sealable = {
        str(pk)
        for pk in Compartment.objects.filter(
            organization_id=organization_id, pk__in=compartment_ids, sealable=True
        ).values_list("pk", flat=True)
    }
    kit_ids = {str(r.kit_id) for r in checklist.rows if r.kit_id}
    sealed = set(kit_sealable(organization_id, kit_ids, checklist.as_of))
    return frozenset(sealable), frozenset(sealed)


RESEAL_OUTCOMES = ("PASSED", "FAILED")  # a full inspection passes or fails each item (SEAL-6)


def add_reseal_sections(organization_id, vehicle_id, as_of, sections, kits):
    """Attach a paper reseal section to each sealed compartment section and sealed kit row.

    The section lists what the seal covers at as_of, exactly as a reseal resolves it
    (cya.seals.scope): for a kit, every item of its kit-definition version in force; for a
    cabinet, every covered loose item, each covered kit's presence, each applicable kit-list
    line and each covered kit's items (SPEC 8.5.0 SEAL-1, CAB-9, CAB-2). A scope that cannot be
    resolved raises (a ValueError), so the sheet is never printed with a partial section.
    """
    slots = {
        str(pk): str(slot)
        for pk, slot in Compartment.objects.filter(
            organization_id=organization_id,
            pk__in=[s.compartment_id for s in sections if s.sealed and s.compartment_id],
        ).values_list("pk", "stable_slot_id")
    }
    for section in sections:
        if section.sealed and section.compartment_id in slots:
            section.reseal = _reseal_section(
                organization_id,
                vehicle_id,
                as_of,
                f"Paper reseal: {section.heading}",
                slot_id=slots[section.compartment_id],
            )
    for kit in kits:
        if kit.sealed and kit.kit_id:
            kit.reseal = _reseal_section(
                organization_id, vehicle_id, as_of, f"Paper reseal: {kit.label}", kit_id=kit.kit_id
            )


def _reseal_section(organization_id, vehicle_id, as_of, heading, *, kit_id=None, slot_id=None):
    from cya.checklists.models import Item, KitInstance
    from cya.kits.models import KitDefinition, KitDefinitionItem
    from cya.seals.scope import resolve_kit_lines, resolve_kit_presence, resolve_scope

    scope, assignments = resolve_scope(
        organization_id, vehicle_id, as_of, kit_id=kit_id, slot_id=slot_id
    )
    presence = resolve_kit_presence(organization_id, vehicle_id, assignments, as_of)
    lines = (
        resolve_kit_lines(organization_id, vehicle_id, slot_id, as_of, assignments)
        if slot_id is not None
        else ()
    )
    labels = dict(
        Item.objects.filter(
            organization_id=organization_id,
            pk__in={i.item_id for i in scope} | {p.item_id for p in presence},
        ).values_list("pk", "label")
    )
    labels = {str(k): v for k, v in labels.items()}
    kit_labels = {
        str(pk): label
        for pk, label in KitInstance.objects.filter(
            organization_id=organization_id, pk__in=list(assignments)
        ).values_list("pk", "label")
    }
    kit_items = {
        str(row.pk): row
        for row in KitDefinitionItem.objects.filter(
            organization_id=organization_id,
            pk__in=[i.definition_id for i in scope if i.source == "KIT_DEFINITION"],
        ).select_related("version__definition")
    }
    orders = {key: row.display_order for key, row in kit_items.items()}
    orders.update(
        (str(pk), order)
        for pk, order in ChecklistItemDef.objects.filter(
            organization_id=organization_id,
            pk__in=[i.definition_id for i in scope if i.source != "KIT_DEFINITION"],
        ).values_list("pk", "display_order")
    )
    kit_versions = sorted(
        {(row.version.definition.label, str(row.version_id)) for row in kit_items.values()}
    )
    definition_labels = {
        str(pk): label
        for pk, label in KitDefinition.objects.filter(
            organization_id=organization_id, pk__in={line.definition_id for line in lines}
        ).values_list("pk", "label")
    }

    def item_row(item, prefix):
        return ResealRow(
            label=prefix + labels.get(item.item_id, ""),
            expected=_expected(item.kind, item.expected_quantity, item.unit),
            outcomes=tuple(
                OUTCOME_LABELS[code] for code in RESEAL_OUTCOMES if code in item.allowed_outcomes
            ),
            value_unit=(item.unit or "") if item.kind in ("QUANTITY", "MEASUREMENT") else None,
            expiration=item.expiration_tracked,
            limits=rules_text(item.measurement_rules, item.unit),
        )

    def ordered(items):
        return sorted(
            items, key=lambda i: (orders.get(i.definition_id, 0), labels.get(i.item_id, ""))
        )

    rows = [item_row(i, "") for i in ordered(i for i in scope if i.kit_id is None)]
    for line in lines:
        rows.append(
            ResealRow(
                label=f"Kit count: {definition_labels.get(line.definition_id, '')}",
                expected=str(line.required_count),
                outcomes=(),
                value_unit="",
                expiration=False,
            )
        )
    present = {p.kit_id: p for p in presence}
    for covered in sorted(assignments, key=lambda k: (kit_labels.get(k, ""), k)):
        prefix = f"{kit_labels.get(covered, '')}: " if slot_id is not None else ""
        if covered in present:
            rows.append(
                ResealRow(
                    label=f"{kit_labels.get(covered, '')}: kit present",
                    expected="",
                    outcomes=("Present", "Missing"),
                    value_unit=None,
                    expiration=False,
                )
            )
        rows.extend(item_row(i, prefix) for i in ordered(i for i in scope if i.kit_id == covered))
    return ResealSection(heading=heading, rows=rows, kit_versions=kit_versions)


def versions(organization_id, rows):
    """'Template label, revision N' for each checklist version the rows come from, in order."""
    ids = list(dict.fromkeys(row.checklist_version_id for row in rows if row.checklist_version_id))
    found = {
        str(version.pk): version
        for version in ChecklistVersion.objects.filter(
            organization_id=organization_id, pk__in=ids
        ).select_related("template")
    }
    result = []
    for version_id in ids:
        version = found.get(version_id)
        if version is None:
            raise ValueError(f"checklist version {version_id} is not in this organization")
        result.append(
            {
                "label": f"{version.template.label}, revision {version.revision}",
                "id": version_id,
            }
        )
    return result


def _placed_kit_types(organization_id, version, as_of):
    """[(kit definition label, [PrintRow], kit definition version id)] for placed kits.

    Each placed definition prints the contents of its version in force at as_of (KDEF-7), and
    that version's identifier, which a paper entry names (SPEC 8.0.0 DEP-11, LATE-4).
    """
    from cya.kits.models import ChecklistKitPlacement, KitDefinitionItem
    from cya.kits.placements import definition_version_at

    placements = ChecklistKitPlacement.objects.filter(checklist_version=version).select_related(
        "definition"
    )
    kinds = {}
    for placement in placements.order_by("definition__label", "definition_id"):
        definition = placement.definition
        if (definition.label, definition.pk) in kinds:
            continue
        version_id = definition_version_at(organization_id, definition.pk, as_of)
        if version_id is None:
            continue
        contents = (
            KitDefinitionItem.objects.filter(version_id=version_id)
            .select_related("item")
            .order_by("display_order", "pk")[: REFERENCE_ITEM_LIMIT + 1]
        )
        rows = [
            PrintRow(
                label=content.item.label,
                instructions=content.instructions,
                outcomes=(),
                expected=_expected(content.kind, content.expected_quantity, content.unit),
                value_unit=None,
                limits=rules_text(content.measurement_rules, content.unit),
                expiration=content.expiration_tracked,
            )
            for content in contents
        ]
        if len(rows) > REFERENCE_ITEM_LIMIT:
            raise ValueError(f"kit definition {definition.key} lists too many items to print")
        kinds[(definition.label, definition.pk)] = (rows, str(version_id))
    return [(name, rows, version_id) for (name, _pk), (rows, version_id) in kinds.items()]


def _kit_types(version):
    """[(kit type name, [PrintRow], None)] for one template version, in display order.

    These legacy kit rows belong to the checklist version itself, so they have no separate kit
    definition version identifier.

    A definition's kit names the kit type it describes (SPEC 4.2, OQ-53); every instance of that
    type should match this list. Vehicle overrides are not applied: this is the agency standard.
    """
    definitions = list(
        ChecklistItemDef.objects.filter(checklist_version=version, kit__isnull=False)
        .select_related("item", "kit")
        .order_by("kit__label", "kit_id", "display_order", "pk")[: REFERENCE_ITEM_LIMIT + 1]
    )
    if len(definitions) > REFERENCE_ITEM_LIMIT:
        raise ValueError(f"checklist version {version.pk} lists too many kit items to print")
    kits = {}
    for definition in definitions:
        name = definition.kit.label
        kits.setdefault((name, definition.kit_id), []).append(
            PrintRow(
                label=definition.item.label,
                instructions=definition.instructions,
                outcomes=(),
                expected=_expected(definition.kind, definition.expected_quantity, definition.unit),
                value_unit=None,
                limits=rules_text(definition.measurement_rules, definition.unit),
                expiration=definition.expiration_tracked,
            )
        )
    return [(name, rows, None) for (name, _kit_id), rows in kits.items()]


def kit_reference(organization_id, as_of):
    """Kit types per active checklist template, from each template's version in force at as_of.

    Templates without a version in force, or whose version names no kit, are left out.
    """
    result = []
    templates = list(
        ChecklistTemplate.objects.filter(organization_id=organization_id, active=True).order_by(
            "label", "pk"
        )[: REFERENCE_TEMPLATE_LIMIT + 1]
    )
    if len(templates) > REFERENCE_TEMPLATE_LIMIT:
        raise ValueError("too many active checklist templates to print one kit reference")
    for template in templates:
        version = effective_template_version(organization_id, template.pk, as_of)
        if version is None:
            continue
        kit_types = _kit_types(version) + _placed_kit_types(organization_id, version, as_of)
        if kit_types:
            result.append(
                {
                    "label": f"{template.label}, revision {version.revision}",
                    "id": str(version.pk),
                    "kit_types": kit_types,
                }
            )
    return result


# Characters printed as themselves in a CSS string; anything else is a CSS hex escape, so names
# cannot end the string, the declaration or the <style> element.
CSS_PLAIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ,.-:()")


def css_string(text):
    """text as a quoted CSS string literal, safe to place inside a <style> element."""
    escaped = "".join(c if c in CSS_PLAIN else f"\\{ord(c):06x}" for c in text)
    return mark_safe(f'"{escaped}"')


def reference_page_header(templates):
    """The kit reference's running page header: every revision and version ID it prints.

    A printed page of the reference carries this in its top margin (CSS @page), so a page that
    comes loose still names the checklist revisions it was printed from.
    """
    parts = [f"{t['label']} ({t['id']})" for t in templates]
    return css_string("Kit reference: " + "; ".join(parts) if parts else "Kit reference")
