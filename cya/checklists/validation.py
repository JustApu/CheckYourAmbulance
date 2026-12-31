"""Server-side validation of checklist definition specs (SPEC 4.4, CHK-5).

A spec is a plain dict from a trusted handler. Unknown fields, wrong types and
inconsistent kind/quantity/unit combinations are rejected, never coerced or
truncated. validate_definition() also confirms every referenced row exists in
the organization; the database repeats the structural rules in CHECK
constraints and organization-pair foreign keys.
"""

from cya.authorization.backend import canonical_id
from cya.checklists import measurement
from cya.checklists.models import (
    KINDS,
    OUTCOMES,
    Compartment,
    Item,
    KitInstance,
    VehicleSystem,
)

FIELDS = frozenset(
    {
        "item_id",
        "display_order",
        "kind",
        "instructions",
        "expected_quantity",
        "unit",
        "allowed_outcomes",
        "expiration_tracked",
        "measurement_rules",
        "compartment_id",
        "system_id",
        "kit_id",
    }
)
REQUIRED = frozenset({"item_id", "display_order", "kind", "allowed_outcomes"})
MAX_ITEMS = 500
MAX_INSTRUCTIONS = 4000
MAX_UNIT = 40


class ChecklistValidationError(ValueError):
    """A command was rejected before any write; the message names the problem."""


def is_count(value):
    return type(value) is int and value >= 0


def reference(spec, field, model, organization_id):
    value = spec.get(field)
    if value is None:
        return None
    try:
        canonical_id(value)
    except ValueError:
        raise ChecklistValidationError(f"{field} must be a canonical UUID") from None
    if not model.objects.filter(organization_id=organization_id, pk=value).exists():
        raise ChecklistValidationError(f"{field} {value} does not exist in the organization")
    return value


def _require_kit_in_compartment(kit_id, compartment_id):
    """A kit reference must be an active kit placed in the definition's compartment slot.

    The kit is a template reference: resolution maps it to each vehicle's own kit in that
    slot (overlay.vehicle_kits), so a kit in some other compartment is never acceptable.
    """
    kit = KitInstance.objects.select_related("compartment").get(pk=kit_id)
    if not kit.active:
        raise ChecklistValidationError(f"kit {kit_id} is inactive")
    if kit.compartment is None:
        raise ChecklistValidationError(f"kit {kit_id} is not placed in a compartment")
    wanted = Compartment.objects.get(pk=compartment_id)
    if kit.compartment.stable_slot_id != wanted.stable_slot_id:
        raise ChecklistValidationError(
            f"kit {kit_id} is not in the compartment slot of compartment {compartment_id}"
        )


def _outcomes(spec):
    outcomes = spec["allowed_outcomes"]
    if (
        not isinstance(outcomes, list)
        or not 1 <= len(outcomes) <= len(OUTCOMES)
        or len(set(outcomes)) != len(outcomes)
        or any(o not in OUTCOMES for o in outcomes)
        or "PASSED" not in outcomes
    ):
        raise ChecklistValidationError(
            f"allowed_outcomes must be distinct values from {list(OUTCOMES)} including PASSED"
        )
    return list(outcomes)


def _quantity_and_unit(spec):
    kind = spec["kind"]
    quantity, unit = spec.get("expected_quantity"), spec.get("unit")
    if kind == "QUANTITY":
        if not is_count(quantity):
            raise ChecklistValidationError("QUANTITY items need a nonnegative integer quantity")
    elif quantity is not None:
        raise ChecklistValidationError(f"{kind} items must not carry an expected quantity")
    if kind in ("MEASUREMENT", "VEHICLE_READING"):
        if not isinstance(unit, str) or not unit.strip() or len(unit) > MAX_UNIT:
            raise ChecklistValidationError(f"{kind} items need a unit of 1-{MAX_UNIT} characters")
    elif unit is not None:
        raise ChecklistValidationError(f"{kind} items must not carry a unit")
    return quantity, unit


def _existing_item(spec, organization_id):
    item_id = reference(spec, "item_id", Item, organization_id)
    if item_id is None:
        raise ChecklistValidationError("item_id is required")
    if not Item.objects.get(pk=item_id).active:
        raise ChecklistValidationError(f"item {item_id} is inactive")
    # Imported late: the kits app depends on checklists.
    from cya.kits.models import KitDefinition

    if KitDefinition.objects.filter(presence_item_id=item_id).exists():
        # SPEC 2.0.0 KDEF-12: a presence item is used only for kit presence checks.
        raise ChecklistValidationError(f"item {item_id} is a kit presence item")
    return item_id


def _require_own_vehicle(vehicle_id, compartment, system):
    """A vehicle checklist places items only on its own vehicle (SPEC 5.0.0 CHK-8, CFG-9).

    A kit_id needs no check of its own: it is a reference naming its compartment's slot
    (_require_kit_in_compartment), and resolution finds the vehicle's own kits in that slot.
    """
    for model, row_id in ((Compartment, compartment), (VehicleSystem, system)):
        if (
            row_id is not None
            and not model.objects.filter(pk=row_id, vehicle_id=vehicle_id).exists()
        ):
            raise ChecklistValidationError(
                f"position {row_id} is not on this checklist's vehicle {vehicle_id}"
            )


def validate_definition(organization_id, spec, new_item_ids=frozenset(), vehicle_id=None):
    """Return model keyword arguments for one definition, or raise.

    new_item_ids are items the same command creates (save_template_draft's new items). They
    are not in the database yet; the command has already checked them. vehicle_id is the owner
    of a vehicle checklist (SPEC 5.0.0): its items are placed on that vehicle or not placed at
    all (CHK-9). Without it (a legacy template or override) a placement is required.
    """
    if not isinstance(spec, dict):
        raise ChecklistValidationError("a definition must be an object")
    unknown = set(spec) - FIELDS
    missing = REQUIRED - set(spec)
    if unknown or missing:
        raise ChecklistValidationError(
            f"definition fields rejected: unknown={sorted(unknown)} missing={sorted(missing)}"
        )
    if spec["kind"] not in KINDS:
        raise ChecklistValidationError(f"kind must be one of {list(KINDS)}")
    if not is_count(spec["display_order"]):
        raise ChecklistValidationError("display_order must be a nonnegative integer")
    instructions = spec.get("instructions", "")
    if not isinstance(instructions, str) or len(instructions) > MAX_INSTRUCTIONS:
        raise ChecklistValidationError(f"instructions must be text of at most {MAX_INSTRUCTIONS}")
    quantity, unit = _quantity_and_unit(spec)
    expiration_tracked = spec.get("expiration_tracked", False)
    if type(expiration_tracked) is not bool:
        raise ChecklistValidationError("expiration_tracked must be true or false")
    outcomes = _outcomes(spec)
    try:
        rules = measurement.clean(
            spec.get("measurement_rules"), kind=spec["kind"], allowed_outcomes=outcomes
        )
    except measurement.MeasurementRuleError as error:
        raise ChecklistValidationError(str(error)) from None
    if isinstance(spec["item_id"], str) and spec["item_id"] in new_item_ids:
        item_id = spec["item_id"]
    else:
        item_id = _existing_item(spec, organization_id)
    compartment = reference(spec, "compartment_id", Compartment, organization_id)
    system = reference(spec, "system_id", VehicleSystem, organization_id)
    kit = reference(spec, "kit_id", KitInstance, organization_id)
    unplaced = compartment is None and system is None and kit is None
    if (
        (compartment is not None and system is not None)
        or (kit is not None and compartment is None)
        or (unplaced and vehicle_id is None)
    ):
        raise ChecklistValidationError(
            "give exactly one of compartment_id or system_id; a kit_id needs a compartment_id"
        )
    if vehicle_id is not None:
        _require_own_vehicle(vehicle_id, compartment, system)
    if kit is not None:
        _require_kit_in_compartment(kit, compartment)
    # SPEC 4.8 CFG-2: a draft cannot place an item in a retired position. The referenced row
    # names a slot on its own vehicle; publishing checks every vehicle the version applies to.
    from cya.kits.positions import refuse_retired

    for kind, model, row_id in (
        ("COMPARTMENT", Compartment, compartment),
        ("SYSTEM", VehicleSystem, system),
    ):
        if row_id is not None:
            vehicle_id = model.objects.filter(pk=row_id).values_list("vehicle_id", flat=True).get()
            refuse_retired(kind, vehicle_id, [row_id], ChecklistValidationError, "the definition")
    return {
        "item_id": item_id,
        "display_order": spec["display_order"],
        "kind": spec["kind"],
        "instructions": instructions,
        "expected_quantity": quantity,
        "unit": unit,
        "allowed_outcomes": outcomes,
        "expiration_tracked": expiration_tracked,
        "measurement_rules": rules,
        "compartment_id": compartment,
        "system_id": system,
        "kit_id": kit,
        "bulk_eligible": False,
    }


def validate_definitions(organization_id, specs, new_item_ids=frozenset(), vehicle_id=None):
    """Validate a full item set: bounded, nonempty, one definition per item."""
    if not isinstance(specs, list) or not 1 <= len(specs) <= MAX_ITEMS:
        raise ChecklistValidationError(f"provide 1-{MAX_ITEMS} item definitions")
    validated = [
        validate_definition(organization_id, spec, new_item_ids, vehicle_id) for spec in specs
    ]
    item_ids = [definition["item_id"] for definition in validated]
    if len(set(item_ids)) != len(item_ids):
        raise ChecklistValidationError("an item may appear only once in a version")
    return validated
