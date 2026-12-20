"""Facade for vehicle checks (issue #723).

This module provides a facade for the vehicle checks module, similar to how
cya.inventory.facade provides a facade for the inventory module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass


def AFTER_COMMAND(hook_name: str, **kwargs):
    """AFTER_COMMAND hook for vehicle checks.

    This is called by cya.core.audit_commands after a command completes
    successfully. The hook name is one of the vehicle checks command types,
    and kwargs contains the command-specific data.

    This allows vehicle checks to respond to commands without tight coupling
    to the audit_commands module.
    """
    pass


# Seeders are imported here from their implementation modules
# These will be added as the implementation progresses
