"""Public core integration points for Vehicle checks."""

from __future__ import annotations

# AFTER_COMMAND hooks for vehicle checks commands
# These will be implemented as the module features are implemented


def AFTER_COMMAND(hook_name: str, **kwargs):
    """AFTER_COMMAND hook for vehicle checks.

    This is called by cya.core.audit_commands after a command completes
    successfully. The hook name is one of the vehicle checks command types,
    and kwargs contains the command-specific data.

    This allows vehicle checks to respond to commands without tight coupling
    to the audit_commands module.
    """
    pass


__all__ = ("AFTER_COMMAND",)
