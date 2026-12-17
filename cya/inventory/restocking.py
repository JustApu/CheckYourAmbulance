"""Restocking from a problem: the read-only panel and the linked withdrawal's plan (SPEC 10.16
INT-1, INT-3, INT-4, AC-55; LOT-4, MOV-2, MOV-4, MOV-5, CAT-3, CHK-11; issue #610).

**The panel.** On a problem (deficiency) about an inspection item with a current mapping to
consumable stock (``item_catalog_map.restocking_mappings``), while the agency has both modules, a user sees the
**usable** stock (LOT-4: not expired, held, quarantined or in transit) of the mapped catalog
items, only at active ordinary locations where they may draft a withdrawal: *withdraw* and
*view stock* there, the check ``withdrawals.may_draft`` makes (MOV-5, IAZ-1). A mapping of a
whole catalog item that has variants covers its active variants, each shown on its own row,
because stock is held as a variant (CAT-2). A whole-item mapping and a mapping of one of its
variants may both be current; the targets are de-duplicated by (item, variant), so no row or
stock group appears twice. The panel is shown on every problem status: a linked
withdrawal never changes the problem (INT-4).

**The suggestion (INT-3).** When the problem comes from a quantity check, the suggestion is the
target less the observed count, in the inspection item's own unit (CHK-11): the evidence check
of the problem's item and vehicle recorded last that holds a count, its item requirement
version's expected quantity and unit (else its item definition's or kit content entry's). There
is none without such evidence, for a target that is not a quantity, or when nothing is missing.

**The linked withdrawal (INT-3, MOV-4).** ``link_plan`` says what a linked draft starts with: the
destination AMBULANCE and the problem's vehicle, and either one line or none. One line is made
only when the mappings cover exactly one distinct concrete target after de-duplication and a
mapping names it (a variant, or an item without variants), when there is a suggestion and a location the user may draft at holds usable stock of it:
the line takes the suggestion in the base unit when the inspection unit is empty or the base
unit's name, else in the item's active packaging unit of that name; its groups are the FEFO/FIFO
suggestion there. Otherwise the draft has no lines, and the editor shows unsaved rows seeded
with each mapped target (a whole item with variants offers a choice of its variants), an empty
quantity and the suggestion beside them, without duplicates: a variant already offered by its
item's choice gets no row of its own. Nothing is substituted (CAT-3) and nothing posts by
itself (INT-4).

Nothing here writes, and nothing here reads beyond the problem, its evidence checks and stock.
"""

from collections import namedtuple

from cya.core.audit_commands import CommandRefused
from cya.deficiencies.models import DeficiencyEvidence
from cya.inventory import allocation, holds, item_catalog_map, stock, units, withdrawals
from cya.inventory.models import CatalogVariant, StockBalance, StorageLocation

Suggestion = namedtuple("Suggestion", "quantity unit target observed")
Target = namedtuple("Target", "item variant")
StockRow = namedtuple("StockRow", "location lot expiry quantity")
PanelTarget = namedtuple("PanelTarget", "item variant label base_unit rows total")
Panel = namedtuple("Panel", "targets suggestion suggestion_text may_start vehicle")
LinkPlan = namedtuple(
    "LinkPlan", "deficiency header lines described seeds suggestion suggestion_text"
)


# The suggestion ---------------------------------------------------------------------------------


def _content(check):
    """The requirement a check was recorded against: the item requirement version (CHK-11), else
    the item definition or kit content entry. A kit presence check has none here."""
    return check.item_requirement_version or check.item_def or check.kit_definition_item


def suggestion(deficiency):
    """INT-3: the target less the observed count, in the inspection item's unit, or None."""
    if deficiency.item_id is None:
        return None
    evidence = (
        DeficiencyEvidence.objects.filter(
            organization_id=deficiency.organization_id,
            deficiency_id=deficiency.pk,
            check_record__item_id=deficiency.item_id,
            check_record__vehicle_id=deficiency.vehicle_id,
            check_record__quantity__isnull=False,
        )
        .select_related(
            "check_record__item_requirement_version",
            "check_record__item_def",
            "check_record__kit_definition_item",
        )
        .order_by("-recorded_at", "-id")
        .first()
    )
    if evidence is None:
        return None
    check = evidence.check_record
    content = _content(check)
    if content is None or content.kind != "QUANTITY" or content.expected_quantity is None:
        return None
    missing = content.expected_quantity - check.quantity
    if missing <= 0:
        return None
    return Suggestion(
        missing, (content.unit or "").strip(), content.expected_quantity, check.quantity
    )


def suggestion_text(found):
    if found is None:
        return ""
    amount = f"{found.quantity} {found.unit}".strip()
    return f"Suggested: {amount} (target {found.target}, counted {found.observed})"


# Stock ----------------------------------------------------------------------------------------


def _targets(organization_id, mapping):
    """The concrete targets a mapping covers: its variant while active, the item's active
    variants, or the item itself when it has none (CAT-2)."""
    item = mapping.catalog_item
    if mapping.catalog_variant is not None:
        return [Target(item, mapping.catalog_variant)] if mapping.catalog_variant.active else []
    variants = list(
        CatalogVariant.objects.filter(organization_id=organization_id, item=item).order_by(
            "internal_id"
        )
    )
    if variants:
        return [Target(item, variant) for variant in variants if variant.active]
    return [Target(item, None)]


def _has_variants(organization_id, item):
    return CatalogVariant.objects.filter(organization_id=organization_id, item=item).exists()


def drafting_locations(access, organization_id):
    """Active ordinary locations where the user may draft a withdrawal: withdraw and view stock
    (MOV-5, IAZ-1), by name."""
    return [
        found
        for found in StorageLocation.objects.filter(
            organization_id=organization_id, state="ACTIVE", kind="ORDINARY"
        ).order_by("name", "id")
        if withdrawals.may_draft(access, {str(found.pk)})
    ]


def _usable(user, targets, locations):
    """{(item id, variant id or None): [usable groups]} at the given locations (LOT-4)."""
    found = {(str(t.item.pk), str(t.variant.pk) if t.variant else None): [] for t in targets}
    if not found or not locations:
        return found
    today = stock.agency_today(user.organization)
    rows = (
        StockBalance.objects.filter(
            organization_id=user.organization_id,
            quantity__gt=0,
            item_id__in={key[0] for key in found},
            location_id__in=[location.pk for location in locations],
        )
        .select_related("location")
        .order_by("location__name", "location_id", "expiry", "lot")
    )
    rows = list(rows)
    held = holds.held_quantities(rows) if rows else {}
    for row in rows:
        key = (str(row.item_id), str(row.variant_id) if row.variant_id else None)
        if key not in found:
            continue
        if stock.unusable_reasons(expiry=row.expiry, location_kind=row.location.kind, today=today):
            continue
        # Held stock is not usable (LOT-4, MOV-12, issue #595): a group shows only its unheld
        # part, and a fully held group is left out. These rows are read here, never saved.
        unheld = row.quantity - held.get(str(row.pk), 0)
        if unheld <= 0:
            continue
        row.quantity = unheld
        found[key].append(row)
    return found


def _label(target):
    if target.variant is None:
        return f"{target.item.name} ({target.item.internal_id})"
    return f"{target.item.name} — {target.variant.internal_id}"


def _key(target):
    return (str(target.item.pk), str(target.variant.pk) if target.variant else None)


def _value(target):
    """The editor's target value (withdrawal_views): item, or item/variant."""
    return str(target.item.pk) + (f"/{target.variant.pk}" if target.variant else "")


def _mappings(user, deficiency):
    """The current mappings of the problem's inspection item, or none when the panel and link
    are not offered (INT-1, INT-2)."""
    if deficiency.item_id is None or str(deficiency.organization_id) != str(user.organization_id):
        return []
    if not withdrawals.links_offered(user.organization_id):
        return []
    return item_catalog_map.restocking_mappings(user.organization_id, deficiency.item_id)


def _distinct_targets(organization_id, mappings):
    """The concrete targets the mappings cover, each once (issue #610 review): a whole-item
    mapping of an item with variants and a mapping of one of its variants may both be current,
    and that variant is then listed once, where it first appears."""
    targets, seen = [], set()
    for mapping in mappings:
        for target in _targets(organization_id, mapping):
            if _key(target) not in seen:
                seen.add(_key(target))
                targets.append(target)
    return targets


def _named(mappings):
    """The keys of the targets a mapping names itself: a variant, or an item without variants.
    A variant reached only through a whole-item mapping is not named, so it gets a choice."""
    return {
        (str(m.catalog_item.pk), str(m.catalog_variant.pk) if m.catalog_variant else None)
        for m in mappings
    }


def panel(user, deficiency):
    """The restocking panel for ``deficiency`` as ``user`` may see it, or None when it is not
    shown: one module missing, no inspection item, or no current mapping (INT-1, INT-3)."""
    mappings = _mappings(user, deficiency)
    if not mappings:
        return None
    access = withdrawals.Access(user)
    locations = drafting_locations(access, user.organization_id)
    targets = _distinct_targets(user.organization_id, mappings)
    usable = _usable(user, targets, locations)
    shown = []
    for target in targets:
        rows = [
            StockRow(row.location.name, row.lot, row.expiry, row.quantity)
            for row in usable[_key(target)]
        ]
        shown.append(
            PanelTarget(
                target.item,
                target.variant,
                _label(target),
                target.item.base_unit,
                rows,
                sum(row.quantity for row in rows),
            )
        )
    found = suggestion(deficiency)
    return Panel(
        targets=shown,
        suggestion=found,
        suggestion_text=suggestion_text(found),
        # The start link also needs the problem to be one the user may view (issue #610).
        may_start=bool(locations)
        and deficiency.vehicle.active
        and withdrawals.may_view_problems(user),
        vehicle=deficiency.vehicle,
    )


# The linked withdrawal ------------------------------------------------------------------------


def _best_location(user, target, locations):
    """The drafting location holding the most usable stock of the target, or None."""
    usable = _usable(user, [target], locations)[_key(target)]
    totals = {}
    for row in usable:
        totals[row.location_id] = totals.get(row.location_id, 0) + row.quantity
    if not totals:
        return None
    ranked = sorted(
        (location for location in locations if location.pk in totals),
        key=lambda location: (-totals[location.pk], location.name, str(location.pk)),
    )
    return ranked[0]


def _unit(target, unit):
    """How a quantity in the inspection unit is entered for the target, or False for no match:
    None for the base unit, else the active packaging unit's id (MOV-6 units, CAT-6)."""
    key = units.unit_key(unit) if unit else ""
    if not key or key == units.unit_key(target.item.base_unit):
        return None
    for row in units.available_units(target.item, target.variant):
        if row.unit_key == key:
            return str(row.pk)
    return False


def _line(user, target, location, quantity, unit_conversion_id):
    """A command line with the FEFO/FIFO groups for it at the location (MOV-2)."""
    entered = units.entered_quantity(
        item=target.item,
        variant=target.variant,
        quantity=quantity,
        unit_conversion_id=unit_conversion_id,
    )
    selection = allocation.suggest(
        user,
        operation="WITHDRAWAL",
        item_id=str(target.item.pk),
        variant_id=str(target.variant.pk) if target.variant else None,
        location_id=str(location.pk),
        quantity=entered["base_quantity"],
    )
    return {
        "item_id": str(target.item.pk),
        "variant_id": str(target.variant.pk) if target.variant else None,
        "unit_conversion_id": unit_conversion_id,
        "quantity": quantity,
        "location_id": str(location.pk),
        "picks": [
            {"balance_id": found.balance_id, "quantity": found.quantity}
            for found in selection.lines
        ],
    }


def _seeds(user, mappings, locations, text):
    """The unsaved editor rows for the mappings, without duplicates: one variant choice per item
    mapped whole with variants, and one row per other target unless that choice covers it."""
    org_id = user.organization_id
    chosen = {
        str(m.catalog_item.pk)
        for m in mappings
        if m.catalog_variant is None and _has_variants(org_id, m.catalog_item)
    }
    rows, seen = [], set()
    for mapping in mappings:
        item_id = str(mapping.catalog_item.pk)
        whole = mapping.catalog_variant is None and item_id in chosen
        if not whole and item_id in chosen:
            continue  # the item's variant choice already offers this variant
        key = (
            (item_id, None)
            if whole
            else _key(Target(mapping.catalog_item, mapping.catalog_variant))
        )
        if key in seen:
            continue
        seen.add(key)
        rows.append(_seed(user, mapping, locations, text))
    return rows


def _seed(user, mapping, locations, text):
    """An unsaved editor row for one mapping: its target (or a choice of the item's variants),
    the best location, an empty quantity and the suggestion beside it. Never a saved line."""
    item = mapping.catalog_item
    row = {
        "target": "",
        "quantity": "",
        "unit": "",
        "location": "",
        "basis": "",
        "picks": [],
        "override": False,
        "choices": None,
        "suggestion": text,
        "mapped": _label(Target(item, mapping.catalog_variant)),
    }
    if mapping.catalog_variant is None and _has_variants(user.organization_id, item):
        row["choices"] = [
            (_value(target), _label(target)) for target in _targets(user.organization_id, mapping)
        ]
        return row
    target = Target(item, mapping.catalog_variant)
    row["target"] = _value(target)
    location = _best_location(user, target, locations)
    if location is not None:
        row["location"] = str(location.pk)
    return row


def link_plan(user, deficiency):
    """What a draft linked to ``deficiency`` starts with, or None when no link is offered.

    The header is AMBULANCE to the problem's vehicle. ``lines`` holds at most one valid line;
    when it is empty, ``seeds`` are the unsaved editor rows to show instead (see the module
    docstring for when each applies).
    """
    mappings = _mappings(user, deficiency)
    if not mappings:
        return None
    header = {
        "destination": "AMBULANCE",
        "vehicle_id": str(deficiency.vehicle_id),
        "custom_destination_id": None,
        "destination_text": "",
        "notes": "",
    }
    found = suggestion(deficiency)
    text = suggestion_text(found)
    locations = drafting_locations(withdrawals.Access(user), user.organization_id)
    lines, described = [], []
    # One line only for exactly one distinct concrete target, counted after removing overlaps,
    # and only when a mapping names it (a variant reached only through a whole-item mapping is
    # chosen by the user).
    targets = _distinct_targets(user.organization_id, mappings)
    if len(targets) == 1 and found is not None and found.quantity <= units.MAX_ENTERED_QUANTITY:
        (target,) = targets
        if _key(target) in _named(mappings):
            location = _best_location(user, target, locations)
            unit = _unit(target, found.unit)
            if location is not None and unit is not False:
                try:
                    lines = [_line(user, target, location, found.quantity, unit)]
                except CommandRefused:
                    # The create would refuse it too: start with no lines rather than an
                    # invalid one.
                    lines = []
                else:
                    shown_unit = target.item.base_unit if unit is None else found.unit
                    described = [
                        f"{found.quantity} {shown_unit} of {_label(target)} from {location.name}"
                    ]
    seeds = [] if lines else _seeds(user, mappings, locations, text)
    return LinkPlan(deficiency, header, lines, described, seeds, found, text)


__all__ = [
    "LinkPlan",
    "Panel",
    "Suggestion",
    "drafting_locations",
    "link_plan",
    "panel",
    "suggestion",
    "suggestion_text",
]
