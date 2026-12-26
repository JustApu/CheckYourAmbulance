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


def incident_file_owner(organization_id, incident_file_id):
    """``(lock, expected content hash)`` for an incident file's owner, or None when its row is gone.

    ``lock`` takes the incident's row lock, which orders a purge with that incident's other file
    writers (PHO-10). The lock is taken only when the caller calls it, under its own transaction.
    """
    from cya.inventory.models import PropertyIncident, PropertyIncidentFile

    file_row = (
        PropertyIncidentFile.objects.select_related("stored_file")
        .filter(organization_id=organization_id, pk=incident_file_id)
        .first()
    )
    if file_row is None:
        return None

    def lock_incident():
        return (
            PropertyIncident.objects.select_for_update()
            .filter(organization_id=organization_id, pk=file_row.incident_id)
            .first()
        )

    return lock_incident, file_row.stored_file.content_hash


def replay_restore_purge(organization_id, payload, source_operation_id, recorded_at):
    """Apply one routing purge marker for an incident file to the fenced agency database."""
    from cya.inventory import incident_file_purge

    return incident_file_purge.replay_restore_purge(
        organization_id, payload, source_operation_id, recorded_at
    )
