"""Public core integration points for Inventory."""

from cya.inventory import grants as inventory_grants
from cya.inventory.access import current_role_ids, effective_access
from cya.inventory.conditions import ensure_default_conditions as _ensure_default_conditions
from cya.inventory.disposition_reasons import (
    ensure_default_disposition_reasons as _ensure_default_disposition_reasons,
)
from cya.inventory.grants import removes_last_active_root_access_manager
from cya.inventory.models import INVENTORY_GRANT_PERMISSIONS, InventoryGrant
from cya.inventory.navigation import (
    administration_groups,
    offers_administration,
    workspace_navigation,
)
from cya.inventory.notices import still_visible
from cya.inventory.receipt_types import (
    ensure_default_receipt_types as _ensure_default_receipt_types,
)


def ensure_default_conditions(organization_id, _now):
    return _ensure_default_conditions(organization_id)


def ensure_default_disposition_reasons(organization_id, _now):
    return _ensure_default_disposition_reasons(organization_id)


def ensure_default_receipt_types(organization_id, _now):
    return _ensure_default_receipt_types(organization_id)


def inventory_access_grant_definition():
    """IAZ-7: the grant model and approved root permissions used by the core bootstrap."""
    return InventoryGrant, INVENTORY_GRANT_PERMISSIONS


__all__ = (
    "administration_groups",
    "offers_administration",
    "workspace_navigation",
    "effective_access",
    "current_role_ids",
    "removes_last_active_root_access_manager",
    "ensure_default_conditions",
    "ensure_default_disposition_reasons",
    "ensure_default_receipt_types",
    "inventory_access_grant_definition",
    "still_visible",
    "INVENTORY_GRANT_PERMISSIONS",
    "InventoryGrant",
    "inventory_grants",
    "set_inventory_grant",
)

set_inventory_grant = inventory_grants.set_inventory_grant


def service_vendors(organization_id):
    """Every service vendor's name and contact details (MVN-1), and nothing else of its record."""
    from cya.inventory import suppliers

    return suppliers.service_vendors(organization_id)


def hold_vendor(organization_id, supplier_id):
    """{active, service_vendor} of a supplier with its row held, or None. In a transaction."""
    from cya.inventory import suppliers

    return suppliers.hold_vendor(organization_id, supplier_id)


def vendor_names(organization_id, supplier_ids):
    """{id: name} of the suppliers that other modules' records name, active or not."""
    from cya.inventory import suppliers

    return suppliers.vendor_names(organization_id, supplier_ids)


def may_manage_suppliers(user):
    """Whether ``user`` may open the supplier directory and change it (CAT-8)."""
    return effective_access(user=user, permission="catalog").allowed


def visible_storage_locations(user):
    """{id: name} of the storage locations in use where ``user`` may view stock (IAZ-5)."""
    from cya.inventory import stock

    return stock.visible_location_names(user)


def links_offered(organization_id):
    """Whether the agency has both modules, so problem pages may link to stock (INT-1)."""
    from cya.inventory import withdrawals

    return withdrawals.links_offered(organization_id)


def restocking_panel(user, problem_id):
    """The INT-3 restocking panel for a problem, or None when there is nothing to show."""
    from cya.inventory import restocking

    return restocking.panel(user, problem_id)


def may_map_items(user):
    """Whether ``user`` may map inspection items to catalog items now."""
    from cya.inventory import item_catalog_map

    return item_catalog_map.may_map(user)


def asset_record_contexts(user, asset_ids):
    """The EQA-2 identity and EQA-3 place for requested assets, without Inventory fields."""
    from cya.inventory import shared_assets

    return shared_assets.asset_record_contexts(user, asset_ids)


def asset_subjects(organization_id, asset_ids=None, *, active_only=False, lock=False):
    """The agency's assets for maintenance, by tag; ``lock`` holds the rows, in id order."""
    from cya.inventory import shared_assets

    return shared_assets.asset_subjects(
        organization_id, asset_ids, active_only=active_only, lock=lock
    )


def asset_recorded_place(organization_id, asset_id):
    """The place in the asset's record now, for a check that stores it; None if it is unknown."""
    from cya.inventory import shared_assets

    return shared_assets.recorded_place(organization_id, asset_id)


def asset_record_options(user, *, active_only=True, limit=500, offset=0):
    """Bounded identity/place choices for Equipment maintenance."""
    from cya.inventory import shared_assets

    return shared_assets.asset_record_options(
        user, active_only=active_only, limit=limit, offset=offset
    )


def duplicate_asset_serial_in_model(
    organization_id, *, serial_number, make, model_name, exclude_id=None
):
    """EQA-2 duplicate confirmation predicate, scoped to the current agency."""
    from cya.inventory import shared_assets

    return shared_assets.duplicate_serial_in_model(
        organization_id,
        serial_number=serial_number,
        make=make,
        model_name=model_name,
        exclude_id=exclude_id,
    )


def asset_custody_contexts(user, asset_ids):
    """Custody names only where Inventory property access permits them (EQA-5)."""
    from cya.inventory import shared_assets

    return shared_assets.asset_custody_contexts(user, asset_ids)


def asset_place_history(user, asset_id):
    from cya.inventory import shared_assets

    return shared_assets.asset_place_history(user, asset_id)


def asset_recorded_places(user, places):
    """The names of places that records of assets have, for a report (RPT-12)."""
    from cya.inventory import shared_assets

    return shared_assets.recorded_places(user, places)


def asset_places_at(user, moments, budget):
    """Where each asset was at its moment, by name, for a report (RPT-12)."""
    from cya.inventory import shared_assets

    return shared_assets.places_at(user, moments, budget)


def asset_check_place_labels(user, asset_id, checks):
    from cya.inventory import shared_assets

    return shared_assets.asset_check_place_labels(user, asset_id, checks)


def inventory_add_options(user):
    from cya.inventory import shared_assets

    return shared_assets.inventory_add_options(user)


def equipment_place_options(user):
    from cya.inventory import shared_assets

    return shared_assets.equipment_place_options(user)


def create_equipment_asset(*, values, confirm_duplicate=False, **context):
    from cya.inventory import shared_assets

    return shared_assets.create_equipment_asset(
        values=values, confirm_duplicate=confirm_duplicate, **context
    )


def update_equipment_asset(*, asset_id, revision, values, confirm_duplicate=False, **context):
    from cya.inventory import shared_assets

    return shared_assets.update_equipment_asset(
        asset_id=asset_id,
        revision=revision,
        values=values,
        confirm_duplicate=confirm_duplicate,
        **context,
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
    from cya.inventory import shared_assets

    return shared_assets.move_equipment_asset(
        asset_id=asset_id,
        revision=revision,
        place_kind=place_kind,
        location_id=location_id,
        vehicle_id=vehicle_id,
        place_name=place_name,
        note=note,
        **context,
    )


def asset_status_histories(organization_id, starts):
    """When the status of assets changed; nothing about whom one is issued to (EQC-14)."""
    from cya.inventory import shared_assets

    return shared_assets.status_histories(organization_id, starts)


def asset_status_page(organization_id, asset_id, offset, limit):
    from cya.inventory import shared_assets

    return shared_assets.status_page(organization_id, asset_id, offset, limit)


def asset_status_until(organization_id, asset_id, statuses, before):
    from cya.inventory import shared_assets

    return shared_assets.status_until(organization_id, asset_id, statuses, before)


def set_equipment_asset_status(*, asset_id, revision, status, reason, **context):
    from cya.inventory import shared_assets

    return shared_assets.set_equipment_asset_status(
        asset_id=asset_id, revision=revision, status=status, reason=reason, **context
    )


def retire_equipment_asset(*, asset_id, revision, reason, **context):
    from cya.inventory import shared_assets

    return shared_assets.retire_equipment_asset(
        asset_id=asset_id, revision=revision, reason=reason, **context
    )


def restore_equipment_asset(*, asset_id, revision, reason="", **context):
    from cya.inventory import shared_assets

    return shared_assets.restore_equipment_asset(
        asset_id=asset_id, revision=revision, reason=reason, **context
    )


def add_shared_asset_to_inventory(
    *, asset_id, revision, item_id, home_location_id, variant_id=None, condition_id=None, **context
):
    """Add one shared asset to Inventory using Inventory's property permission (EQA-5)."""
    from cya.inventory.property import add_to_inventory

    return add_to_inventory(
        asset_id=asset_id,
        revision=revision,
        item_id=item_id,
        home_location_id=home_location_id,
        variant_id=variant_id,
        condition_id=condition_id,
        **context,
    )
