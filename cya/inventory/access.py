"""Inventory role grants and location inheritance (SPEC 10.5 IAZ-1 to IAZ-6; issue #579).

The evaluator is deliberately independent of Django and persistence. Callers must supply the
user's current role IDs, the target's full path from its immediate parent to the agency root,
and current grant entries loaded inside the request's authorization boundary. A grant for one
role is resolved at the most specific location on that path; an allow from any role wins.

Manage stock includes view stock (IAZ-1, IAZ-4; issue #686). Within one role, view stock
follows the role's manage-stock decision where the role has no view-stock entry on the path;
where the role's view-stock decision is a deny, the role has neither view stock nor manage
stock there. Every caller gets this through `resolve_access`, so no module decides it again.
"""

from dataclasses import dataclass

from django.db.models import F, Q, Window
from django.db.models.functions import RowNumber

LOCATION_PERMISSIONS = frozenset(
    {
        "view_stock",
        "withdraw",
        "manage_stock",
        "adjust",
        "manage_storage",
        "manage_access",
        "financial_view",
        "financial_manage",
        "property",
        "backdate_beyond_window",
    }
)
ROOT_ONLY_PERMISSIONS = frozenset({"catalog", "directory", "inventory_settings"})
INVENTORY_PERMISSIONS = LOCATION_PERMISSIONS | ROOT_ONLY_PERMISSIONS
# IAZ-1, IAZ-4 (issue #686): the two permissions decided together, within each role.
STOCK_PERMISSIONS = ("view_stock", "manage_stock")


def granting_permissions(permissions):
    """The permissions whose entries can allow any of ``permissions`` (manage stock gives view).

    For shortcuts that look for allowing entries before resolving, such as "anywhere" checks.
    """
    granting = set(permissions)
    if "view_stock" in granting:
        granting.add("manage_stock")
    return granting


@dataclass(frozen=True)
class GrantEntry:
    role_id: str
    permission: str
    location_id: str | None
    effect: str
    entry_id: str


@dataclass(frozen=True)
class RoleDecision:
    """One role's decision and the entry that produced it.

    ``via`` names the other stock permission when that produced the decision: "manage_stock"
    when view stock is allowed through manage stock, "view_stock" when manage stock is denied
    because view stock is denied (IAZ-4, IAZ-6).
    """

    role_id: str
    effect: str
    location_id: str | None
    entry_id: str
    via: str | None = None


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    role_decisions: tuple[RoleDecision, ...]
    allowing_roles: tuple[str, ...]


def resolve_access(*, role_ids, permission, location_path, entries):
    """Resolve one permission for a role set and a target path.

    `location_path` is ordered from the target location toward its parents, ending at the
    agency root (`None`). For an agency-wide permission, pass `(None,)`. View stock and manage
    stock read both permissions' entries (module docstring), so pass every current entry of the
    role set, not only the requested permission's. `entries` contains at most one current
    ALLOW or DENY for each (role, permission, location) tuple. Duplicate or malformed evidence
    fails closed with ValueError; callers must not convert that into allow.
    """
    if not isinstance(permission, str) or permission not in INVENTORY_PERMISSIONS:
        raise ValueError("unknown Inventory permission")
    try:
        roles = frozenset(role_ids)
    except (TypeError, ValueError):
        raise ValueError("role IDs must be an iterable of non-empty strings") from None
    if any(not isinstance(role_id, str) or not role_id for role_id in roles):
        raise ValueError("role IDs must be non-empty strings")
    try:
        path = tuple(location_path)
    except TypeError:
        raise ValueError("location path must be an iterable of location IDs") from None
    if (
        not path
        or path[-1] is not None
        or any(not isinstance(value, str) or not value for value in path[:-1])
        or len(path) != len(set(path))
    ):
        raise ValueError("location path must end at the agency root")
    if permission in ROOT_ONLY_PERMISSIONS and path != (None,):
        raise ValueError("agency-wide permissions require the agency-root path")

    considered = STOCK_PERMISSIONS if permission in STOCK_PERMISSIONS else (permission,)
    by_role_location = {}
    for entry in entries:
        if (
            not isinstance(entry, GrantEntry)
            or not isinstance(entry.role_id, str)
            or not entry.role_id
            or not isinstance(entry.permission, str)
            or entry.permission not in INVENTORY_PERMISSIONS
            or not isinstance(entry.entry_id, str)
            or not entry.entry_id
            or (
                entry.location_id is not None
                and (not isinstance(entry.location_id, str) or not entry.location_id)
            )
            or not isinstance(entry.effect, str)
            or entry.effect not in {"ALLOW", "DENY"}
            or (entry.permission in ROOT_ONLY_PERMISSIONS and entry.location_id is not None)
        ):
            raise ValueError("malformed inventory grant evidence")
        if entry.role_id not in roles or entry.permission not in considered:
            continue
        if entry.location_id not in path:
            continue
        key = (entry.role_id, entry.permission, entry.location_id)
        if key in by_role_location:
            raise ValueError("multiple current grants for one role and location")
        by_role_location[key] = entry

    def nearest(role_id, wanted):
        """IAZ-4 (1): the role's entry on the location itself, else on its nearest ancestor."""
        for location_id in path:
            entry = by_role_location.get((role_id, wanted, location_id))
            if entry is not None:
                return RoleDecision(role_id, entry.effect, entry.location_id, entry.entry_id)
        return None

    role_decisions = []
    for role_id in sorted(roles):
        decision = nearest(role_id, permission)
        if permission == "view_stock" and decision is None:
            # No view-stock entry on the path: view stock follows this role's manage stock.
            manage = nearest(role_id, "manage_stock")
            if manage is not None and manage.effect == "ALLOW":
                decision = RoleDecision(
                    role_id, "ALLOW", manage.location_id, manage.entry_id, via="manage_stock"
                )
        elif permission == "manage_stock" and decision is not None and decision.effect == "ALLOW":
            # This role's view-stock deny wins over its manage-stock allow.
            view = nearest(role_id, "view_stock")
            if view is not None and view.effect == "DENY":
                decision = RoleDecision(
                    role_id, "DENY", view.location_id, view.entry_id, via="view_stock"
                )
        if decision is not None:
            role_decisions.append(decision)

    allowing = tuple(sorted({item.role_id for item in role_decisions if item.effect == "ALLOW"}))
    return AccessDecision(bool(allowing), tuple(role_decisions), allowing)


def require_grant_change(
    *, actor_role_ids, target_role_id, permission, location_path, effect, entries
):
    """Refuse a grant edit outside the actor's manage-access scope.

    An ALLOW, or a NONE that would restore access by removing a DENY, may be issued only when
    the actor also holds that permission at the target path (SPEC 10.5 IAZ-4). Because view
    stock and manage stock are decided together, a change to either that gives the target role
    the other (removing a view-stock DENY under a manage-stock ALLOW restores manage stock) also
    needs the actor to hold that other permission there (issue #686).
    Persistence callers must run this against locked, current role and grant evidence.
    """
    if not isinstance(effect, str) or effect not in {"ALLOW", "DENY", "NONE"}:
        raise ValueError("grant effect must be ALLOW, DENY or NONE")
    if not isinstance(target_role_id, str) or not target_role_id:
        raise ValueError("target role ID must be a non-empty string")
    try:
        roles = tuple(actor_role_ids)
    except TypeError:
        raise ValueError("actor role IDs must be iterable") from None
    if not roles:
        raise PermissionError("manage access is required")
    manage = resolve_access(
        role_ids=roles,
        permission="manage_access",
        location_path=location_path,
        entries=entries,
    )
    if not manage.allowed:
        raise PermissionError("manage access is required at this location")
    changed_location = location_path[0]
    after_entries = tuple(
        entry
        for entry in entries
        if (entry.role_id, entry.permission, entry.location_id)
        != (target_role_id, permission, changed_location)
    ) + (
        (GrantEntry(target_role_id, permission, changed_location, effect, "proposed-change"),)
        if effect != "NONE"
        else ()
    )
    affected = STOCK_PERMISSIONS if permission in STOCK_PERMISSIONS else (permission,)
    required = {permission} if effect == "ALLOW" else set()
    for affected_permission in affected:
        before = resolve_access(
            role_ids={target_role_id},
            permission=affected_permission,
            location_path=location_path,
            entries=entries,
        )
        after = resolve_access(
            role_ids={target_role_id},
            permission=affected_permission,
            location_path=location_path,
            entries=after_entries,
        )
        if not before.allowed and after.allowed:
            required.add(affected_permission)

    for required_permission in sorted(required):
        permission_access = resolve_access(
            role_ids=roles,
            permission=required_permission,
            location_path=location_path,
            entries=entries,
        )
        if not permission_access.allowed:
            raise PermissionError("cannot grant a permission the actor does not hold")


def location_path(location_id, *, organization_id):
    """Return target-to-root IDs, refusing missing, cross-agency, or cyclic hierarchies."""
    from cya.inventory.models import StorageLocation

    if location_id is None:
        return (None,)
    path = []
    seen = set()
    current_id = location_id
    while current_id is not None:
        if current_id in seen:
            raise ValueError("invalid location hierarchy")
        seen.add(current_id)
        row = (
            StorageLocation.objects.filter(organization_id=organization_id, pk=current_id)
            .values("id", "parent_id")
            .first()
        )
        if row is None:
            raise ValueError("location is not in this organization")
        path.append(str(row["id"]))
        current_id = row["parent_id"]
    return (*path, None)


def current_role_ids(user):
    """Uncached Inventory role IDs: canonical built-ins plus current custom memberships."""
    from cya.authorization.persistence import current_custom_role_ids, current_role_codes

    if not user.active or not user.organization.active:
        return frozenset()
    return frozenset((*current_role_codes(user), *current_custom_role_ids(user)))


def current_entries(*, organization_id, role_ids):
    """Load latest revisions for the role set; a NONE revision removes that path entry."""
    from cya.inventory.models import InventoryGrant

    roles = frozenset(role_ids)
    builtins = roles.intersection(
        {"CREW", "SUPERVISOR", "SUPPLY_OFFICER", "VEHICLE_OFFICER", "ADMINISTRATOR"}
    )
    customs = roles.difference(builtins)
    query = Q()
    if builtins:
        query |= Q(built_in_role__in=builtins)
    if customs:
        query |= Q(custom_role_id__in=customs)
    if not builtins and not customs:
        return ()
    rows = (
        InventoryGrant.objects.filter(organization_id=organization_id)
        .filter(query)
        .annotate(
            _revision_rank=Window(
                expression=RowNumber(),
                partition_by=[
                    F("built_in_role"),
                    F("custom_role_id"),
                    F("permission"),
                    F("location_id"),
                ],
                order_by=F("revision").desc(),
            )
        )
        .filter(_revision_rank=1)
        .order_by("built_in_role", "custom_role_id", "permission", "location_id")
    )
    entries = []
    for row in rows:
        if row.effect == "NONE":
            continue
        role_id = row.built_in_role or str(row.custom_role_id)
        entries.append(
            GrantEntry(
                role_id,
                row.permission,
                str(row.location_id) if row.location_id else None,
                row.effect,
                str(row.pk),
            )
        )
    return tuple(entries)


def effective_access(*, user, permission, location_id=None):
    """Resolve a live decision from tenant-local role and grant records; never trust session roles."""
    if not user.active or not user.organization.active:
        return AccessDecision(False, (), ())
    roles = current_role_ids(user)
    entries = current_entries(organization_id=user.organization_id, role_ids=roles)
    path = location_path(location_id, organization_id=user.organization_id)
    return resolve_access(
        role_ids=roles, permission=permission, location_path=path, entries=entries
    )


def require_transfer_access(*, user, source_location_id, destination_location_id):
    """Require manage-stock permission at both transfer endpoints (SPEC IAZ-5, MOV-7/8)."""
    source = effective_access(user=user, permission="manage_stock", location_id=source_location_id)
    destination = effective_access(
        user=user, permission="manage_stock", location_id=destination_location_id
    )
    if not source.allowed or not destination.allowed:
        raise PermissionError("manage stock is required at both transfer endpoints")
    return source, destination


def explain_access(*, actor, subject, permission, location_id=None):
    """Explain one decision, only if actor has manage access at this path."""
    if actor.organization_id != subject.organization_id:
        raise PermissionError("manage access is required at this location")
    path = location_path(location_id, organization_id=subject.organization_id)
    actor_roles = current_role_ids(actor)
    entries = current_entries(organization_id=actor.organization_id, role_ids=actor_roles)
    if not resolve_access(
        role_ids=actor_roles,
        permission="manage_access",
        location_path=path,
        entries=entries,
    ).allowed:
        raise PermissionError("manage access is required at this location")
    result = effective_access(user=subject, permission=permission, location_id=location_id)
    return {
        "allowed": result.allowed,
        "roles": tuple(
            {
                "role_id": decision.role_id,
                "effect": decision.effect,
                "location_id": decision.location_id,
                "entry_id": decision.entry_id,
                # IAZ-6: "manage_stock" when view stock is allowed through manage stock;
                # "view_stock" when manage stock is denied because view stock is denied.
                "via": decision.via,
            }
            for decision in result.role_decisions
        ),
        "allowing_roles": result.allowing_roles,
    }
