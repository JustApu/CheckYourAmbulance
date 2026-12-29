"""Open equipment checks for a test (SPEC 22.0.0 §2.1d; cya.maintenance.check_gate)."""

import inspect
from unittest import mock

from cya.core.audit_commands import CommandRefused


def open_equipment_checks(is_open=True):
    """A context manager; every thread of the test sees the change."""
    return mock.patch("cya.maintenance.check_gate._OPEN", is_open)


def confirm(command, **values):
    """Run a setup command as its page does: with the effect on what is owed that it was shown.

    The effect is left out where nothing that is open changes, as for a caller that showed none.
    """
    if "preview" not in inspect.signature(command).parameters:
        return command(**values)
    try:
        effect = command(**values, preview=True)
    except CommandRefused:
        effect = None  # The command itself refuses, and records that.
    return command(**values, effect=effect.digest if effect and effect.changes else None)
