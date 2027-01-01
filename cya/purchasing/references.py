"""Records of other modules that Purchasing may name (SPEC 20.0.0 PAL-1, PAL-4, PUR-1).

Each is asked for only while the agency has a module that uses it, through that module's public
hooks, and only what the user may see there is returned. Without the module there is nothing to
choose, and an allocation names the thing in text.
"""

from cya.authorization.persistence import current_role_codes
from cya.maintenance import access as maintenance_access
from cya.maintenance.assets import asset_contexts, custody_contexts
from cya.maintenance.vehicles import vehicles
from cya.routing.modules import (
    ASSET_RECORDS,
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    VEHICLE_RECORDS,
    module_is_subscribed,
)

VEHICLE, ASSET, STORAGE_LOCATION = KINDS = ("vehicle", "asset", "storage_location")


def storage_available():
    return module_is_subscribed(INVENTORY)


def storage_locations(user):
    """{id: name} of the locations in use where the user may view stock (IAZ-5)."""
    if not storage_available():
        return {}
    from cya.inventory.facade import visible_storage_locations

    return visible_storage_locations(user)


def _vehicles(user, ids):
    # Every built-in role sees the vehicles of Vehicle checks (§3.3). In a maintenance module, view
    # shows them; the groups for checking equipment do not bring view (MAZ-1).
    if not module_is_subscribed(VEHICLE_RECORDS) or not (
        (module_is_subscribed(VEHICLE_CHECKS) and current_role_codes(user))
        or "view" in maintenance_access.user_groups(user, VEHICLE_MAINTENANCE)
        or "view" in maintenance_access.user_groups(user, EQUIPMENT_MAINTENANCE)
    ):
        return {}
    rows = vehicles(str(user.organization_id), ids, active_only=True)
    return {str(row.pk): row.display_name for row in rows}


def _assets(user, ids):
    if not module_is_subscribed(ASSET_RECORDS):
        return {}
    if not maintenance_access.user_groups(user, EQUIPMENT_MAINTENANCE):
        # Inventory shows an asset to those with property at its home location (IAZ-5).
        ids = list(custody_contexts(user, ids))
    return {
        asset_id: f"{asset.asset_tag} — {asset.name}" if asset.name else asset.asset_tag
        for asset_id, asset in asset_contexts(user, ids).items()
        if asset.active
    }


def find(user, kind, ids):
    """{id: its name now} for those of ``ids`` that the user may see and choose."""
    ids = sorted({str(value) for value in ids})
    if not ids:
        return {}
    if kind == VEHICLE:
        return _vehicles(user, ids)
    if kind == ASSET:
        return _assets(user, ids)
    if kind == STORAGE_LOCATION:
        found = storage_locations(user)
        return {value: found[value] for value in ids if value in found}
    raise ValueError(f"not a record Purchasing may name: {kind}")
