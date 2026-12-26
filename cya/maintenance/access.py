"""Who may do what in each maintenance module (SPEC 19.0.0 §11.2, MAZ-1 to MAZ-4)."""

from cya.accounts.models import User
from cya.authorization.persistence import current_custom_role_ids, current_role_codes
from cya.maintenance.models import GRANT_GROUPS, GRANT_MODULES, MaintenanceGrant
from cya.routing.modules import EQUIPMENT_MAINTENANCE, module_is_subscribed


def module_groups(module):
    """The permission groups of a module; managing equipment exists in Equipment maintenance only."""
    if module not in GRANT_MODULES:
        raise ValueError("not a maintenance module")
    return tuple(
        group
        for group in GRANT_GROUPS
        if group != "manage_equipment" or module == EQUIPMENT_MAINTENANCE
    )


def role_ids(user):
    """The user's current roles, read now: built-in codes and custom role ids."""
    if not user.active or not user.organization.active:
        return frozenset()
    return frozenset((*current_role_codes(user), *current_custom_role_ids(user)))


def current_grants(organization_id, module):
    """{group: role ids that have it now}, before "every group includes view"."""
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
        if effect == "ALLOW":
            grants[group].add(role)
    return grants


def _groups(grants, roles):
    held = {group for group, holders in grants.items() if holders & roles}
    return frozenset(held | {"view"} if held else held)


def user_groups(user, module):
    """The groups the user has in the module now; none while the agency lacks the module."""
    if not module_is_subscribed(module):
        return frozenset()
    return _groups(current_grants(str(user.organization_id), module), role_ids(user))


def has_group(user, module, group):
    if group not in module_groups(module):
        raise ValueError(f"{module} has no group {group}")
    return group in user_groups(user, module)


def _has_full_holder(organization_id, module, grants, *, excluded=(), overrides=None, removed=()):
    # `view` comes with any other group, so a role never needs it granted as well.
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

    ``grant_change`` is (module, role id, the groups it will have). The caller holds the organization lock,
    which every role, user and grant change takes. A module nobody holds in full now, for example
    one that was never subscribed, refuses nothing.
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
