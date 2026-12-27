"""Public integration hooks for the Purchasing module (docs/modules.md)."""

from cya.purchasing.access import user_groups


def offers_workspace(user):
    """Whether the user has any permission of the module, so its tab is shown (PAZ-1)."""
    return bool(user_groups(user))
