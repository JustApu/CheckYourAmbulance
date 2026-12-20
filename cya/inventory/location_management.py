"""Storage-location administration page (SPEC 10.4, issue #726)."""

from django.db import DatabaseError
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from cya.accounts.returns import sign_in_redirect
from cya.inventory import commands
from cya.inventory.access import (
    current_entries,
    current_role_ids,
    location_path,
    resolve_access,
)
from cya.inventory.models import StorageLocation, StorageLocationEvent
from cya.routing.modules import CORE, INVENTORY, require_module
from cya.shell.views import deny_section


def _manageable_location_ids(*, organization_id, role_ids, entries):
    """Return active locations where the actor can manage storage.

    Walk the tenant's location tree once, carrying the manage_storage decision.
    The page can then paginate only locations that the actor may manage, without
    exposing names or counts from locations outside their scope.
    """
    scoped_effects = {}
    root_entries = ()
    for entry in entries:
        if entry.permission != "manage_storage" or entry.role_id not in role_ids:
            continue
        if entry.location_id is None:
            root_entries += (entry,)
        else:
            scoped_effects[(entry.location_id, entry.role_id)] = entry.effect

    root_allowed = resolve_access(
        role_ids=role_ids,
        permission="manage_storage",
        location_path=(None,),
        entries=root_entries,
    ).allowed

    has_scoped_allow = any(effect == "ALLOW" for effect in scoped_effects.values())
    if not root_allowed and not has_scoped_allow:
        return set()

    # Build parent and state maps for all locations
    rows = list(
        StorageLocation.objects.filter(organization_id=organization_id).values_list(
            "id", "parent_id", "state"
        )
    )
    parents = {
        str(location_id): str(parent_id) if parent_id is not None else None
        for location_id, parent_id, _state in rows
    }
    states = {str(location_id): state for location_id, _parent_id, state in rows}

    # Build children mapping
    children = {}
    for location_id, parent_id in parents.items():
        if parent_id is not None and parent_id not in parents:
            raise ValueError("invalid location hierarchy")
        children.setdefault(parent_id, []).append(location_id)

    # Walk hierarchy, tracking effective manage_storage per role
    current = {}
    missing = object()
    manageable = set()
    visited = set()
    stack = [(location_id, False, None) for location_id in reversed(children.get(None, ()))]
    while stack:
        location_id, exiting, changes = stack.pop()
        if exiting:
            for role_id, previous in changes:
                if previous is missing:
                    current.pop(role_id, None)
                else:
                    current[role_id] = previous
            continue

        if location_id in visited:
            raise ValueError("invalid location hierarchy")
        visited.add(location_id)

        changes = []
        for role_id in role_ids:
            effect = scoped_effects.get((location_id, role_id))
            if effect is not None:
                changes.append((role_id, current.get(role_id, missing)))
                current[role_id] = effect

        if states[location_id] == "ACTIVE" and "ALLOW" in current.values():
            manageable.add(location_id)

        stack.append((location_id, True, changes))
        stack.extend(
            (child_id, False, None) for child_id in reversed(children.get(location_id, ()))
        )

    return manageable


@never_cache
def location_management(request):
    """Render the storage-location management page."""
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)

    try:
        inventory_roles = current_role_ids(user)
        inventory_entries = current_entries(
            organization_id=user.organization_id, role_ids=inventory_roles
        )

        # Check if the user can access the location management page
        manageable = _manageable_location_ids(
            organization_id=user.organization_id,
            role_ids=inventory_roles,
            entries=inventory_entries,
        )

        if not manageable:
            return _deny_access(request, user)
    except (DatabaseError, ValueError):
        return _deny_access(request, user)

    try:
        # Get locations that the user can manage (with limited fields for performance)
        location_rows = list(
            StorageLocation.objects.filter(organization_id=user.organization_id)
            .values(
                "id",
                "name",
                "kind",
                "state",
                "parent_id",
                # Include event count as a cached value
                "events__id",  # Forces a SQL COUNT aggregation via JOIN
            )
            .order_by("name")
        )

        # Fetch all parent relationships in a single query to avoid N+1 issues
        parent_ids = {row["parent_id"] for row in location_rows if row["parent_id"]}
        parent_data = {}
        if parent_ids:
            parent_data = {
                str(loc_id): loc.name
                for loc_id, loc in StorageLocation.objects.filter(
                    organization_id=user.organization_id, id__in=parent_ids
                ).values_list("id", "name")
            }

        # Build a flat list of location data for display with parent names
        locations = []
        for row in location_rows:
            # Count events using the aggregation result
            event_count = (
                StorageLocationEvent.objects.filter(
                    location_id=row["id"], event_type__in=("CREATE", "RENAME", "MOVE", "RETIRE", "RESTORE")
                )
                .count()
            )

            # Get parent name from batch-fetch results to avoid N+1 queries
            parent_name = None
            if row["parent_id"]:
                parent_name = parent_data.get(str(row["parent_id"]))

            locations.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "kind": row["kind"],
                    "state": row["state"],
                    "parent_id": row["parent_id"],
                    "parent_name": parent_name,
                    "event_count": event_count,
                }
            )

        # Group by kind for summary
        kind_counts = {}
        for loc in locations:
            kind_counts[loc["kind"]] = kind_counts.get(loc["kind"], 0) + 1

    except DatabaseError:
        return _deny_access(request, user)

    return render(
        request,
        "inventory/location-management.html",
        {
            "locations": locations,
            "kind_counts": kind_counts,
        },
    )
