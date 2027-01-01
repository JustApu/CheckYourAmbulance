"""Who may do what in Purchasing (SPEC 20.0.0 §11a.2, PAZ-1 to PAZ-8)."""

from cya.authorization.persistence import current_role_codes
from cya.authorization.policy import Role
from cya.routing.modules import PURCHASING, module_is_subscribed

GROUPS = (
    "view",
    "request",
    "manage_orders",
    "submit",
    "approve",
    "receive",
    "see_amounts",
    "manage_suppliers",
    "resolve_discrepancies",
    "manage_settings",
)


def user_groups(user):
    """The permission groups the user has now; none while the agency lacks the module.

    These are the starting grants of PAZ-8: the Administrator role has every group for the whole
    agency, and no other role has any. Issue #623 records grants an agency can change, and scopes
    them; until then no agency can subscribe (cya.routing.provisioning.SUBSCRIBABLE_MODULES).
    """
    if not user.active or not user.organization.active or not module_is_subscribed(PURCHASING):
        return frozenset()
    administrator = Role.ADMINISTRATOR.value in current_role_codes(user)
    return frozenset(GROUPS) if administrator else frozenset()


def has_group(user, group):
    if group not in GROUPS:
        raise ValueError(f"Purchasing has no group {group}")
    return group in user_groups(user)
