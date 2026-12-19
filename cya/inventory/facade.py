"""Public core integration points for Inventory."""

from cya.inventory import grants as inventory_grants
from cya.inventory.access import current_role_ids, effective_access
from cya.inventory.conditions import ensure_default_conditions as _ensure_default_conditions
from cya.inventory.disposition_reasons import (
    ensure_default_disposition_reasons as _ensure_default_disposition_reasons,
)
from cya.inventory.grants import removes_last_active_root_access_manager
from cya.inventory.models import INVENTORY_GRANT_PERMISSIONS, InventoryGrant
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
    "effective_access",
    "current_role_ids",
    "removes_last_active_root_access_manager",
    "ensure_default_conditions",
    "ensure_default_disposition_reasons",
    "ensure_default_receipt_types",
    "inventory_access_grant_definition",
    "INVENTORY_GRANT_PERMISSIONS",
    "InventoryGrant",
    "inventory_grants",
    "set_inventory_grant",
)

set_inventory_grant = inventory_grants.set_inventory_grant
