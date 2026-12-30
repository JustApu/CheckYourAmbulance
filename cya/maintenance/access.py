"""Who may do what in each maintenance module (SPEC 22.0.0 §11.2, MAZ-1 to MAZ-4)."""

from cya.accounts.models import User
from cya.authorization.persistence import current_custom_role_ids, current_role_codes
from cya.maintenance.check_gate import equipment_checks_open
from cya.maintenance.models import (
    EQUIPMENT_GROUPS,
    GRANT_GROUPS,
    GRANT_MODULES,
    GRANT_ROLES,
    MaintenanceGrant,
)
from cya.routing.modules import EQUIPMENT_MAINTENANCE, module_is_subscribed

# The groups for the checks and problems of assets (MAZ-6). They do not include view.
CHECK_GROUPS = frozenset({"check_equipment", "manage_checks"})


def module_groups(module):
    """The permission groups that a module has now.

    Some exist in Equipment maintenance only, and the two for equipment checks do not exist
    until equipment checks are open (§2.1d): no one has them, and no one can be given them.
    """
    if module not in GRANT_MODULES:
        raise ValueError("not a maintenance module")
    hidden = set() if module == EQUIPMENT_MAINTENANCE else set(EQUIPMENT_GROUPS)
    if not equipment_checks_open():
        hidden |= CHECK_GROUPS
    return tuple(group for group in GRANT_GROUPS if group not in hidden)


def with_included(groups):
    """The groups with those they include: manage checks has check equipment, all others view."""
    held = set(groups)
    if "manage_checks" in held:
        held.add("check_equipment")
    if held - CHECK_GROUPS:
        held.add("view")
    return frozenset(held)


def role_filter(role_id):
    """The column of a grant that names this role, built-in or custom."""
    return {"built_in_role": role_id} if role_id in GRANT_ROLES else {"custom_role_id": role_id}


def role_ids(user):
    """The user's current roles, read now: built-in codes and custom role ids."""
    if not user.active or not user.organization.active:
        return frozenset()
    return frozenset((*current_role_codes(user), *current_custom_role_ids(user)))


def current_grants(organization_id, module):
    """{group: role ids that have it now}, before what a group includes (with_included)."""
    latest = {}
    rows = (
        MaintenanceGrant.objects.filter(organization_id=organization_id, module=module)
        .order_by("revision")
        .values_list("built_in_role", "custom_role_id", "group", "effect")
    )
    for built_in, custom, group, effect in rows:
        latest[(built_in or str(custom), group)] = effect
    grants = {group: set() for group in module_groups(module)}
    for (role, group), effect in latest.items():
        if effect == "ALLOW" and group in grants:
            grants[group].add(role)
    return grants


def _groups(grants, roles):
    return with_included(group for group, holders in grants.items() if holders & roles)


def user_groups(user, module):
    """The groups the user has in the module now; none while the agency lacks the module."""
    if not module_is_subscribed(module):
        return frozenset()
    return _groups(current_grants(str(user.organization_id), module), role_ids(user))


def group_holders(organization_id, module, group):
    """The active users who have the group in the module now, by name."""
    if group not in module_groups(module) or not module_is_subscribed(module):
        return []
    grants = current_grants(organization_id, module)
    users = User.objects.filter(organization_id=organization_id, active=True)
    return [
        user
        for user in users.select_related("organization").order_by("display_name", "pk")
        if group in _groups(grants, role_ids(user))
    ]


def has_group(user, module, group):
    if group not in module_groups(module):
        raise ValueError(f"{module} has no group {group}")
    return group in user_groups(user, module)


def _has_full_holder(organization_id, module, grants, *, excluded=(), overrides=None, removed=()):
    # A group that another one includes never needs to be granted as well.
    needed = set(module_groups(module))
    excluded = {str(user_id) for user_id in excluded}
    overrides = {str(user_id): frozenset(roles) for user_id, roles in (overrides or {}).items()}
    removed = frozenset(str(role_id) for role_id in removed)
    users = User.objects.filter(organization_id=organization_id, active=True).select_related(
        "organization"
    )
    for user in users:
        user_id = str(user.pk)
        if user_id in excluded:
            continue
        roles = overrides[user_id] if user_id in overrides else role_ids(user)
        if _groups(grants, roles - removed) == needed:
            return True
    return False


def leaves_no_full_holder(
    organization_id,
    *,
    excluded_user_ids=(),
    role_overrides=None,
    removed_role_ids=(),
    grant_change=None,
):
    """Whether a change takes a module from someone who has every group to nobody (MAZ-3).

    ``grant_change`` is (module, role id, the groups it will have). The caller holds the
    organization lock, which every role, user and grant change takes. A module nobody holds in
    full now, for example one that was never subscribed, refuses nothing.
    """
    for module in GRANT_MODULES:
        grants = current_grants(organization_id, module)
        if not any(grants.values()) or not _has_full_holder(organization_id, module, grants):
            continue
        if grant_change is not None and grant_change[0] == module:
            _module, role_id, wanted = grant_change
            for group, holders in grants.items():
                holders.discard(role_id)
                if group in wanted:
                    holders.add(role_id)
        if not _has_full_holder(
            organization_id,
            module,
            grants,
            excluded=excluded_user_ids,
            overrides=role_overrides,
            removed=removed_role_ids,
        ):
            return True
    return False
