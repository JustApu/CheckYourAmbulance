"""Help for tests of equipment checks (SPEC 22.0.0 §11.12)."""

import inspect
from unittest import mock

from cya.core.audit_commands import CommandRefused
from cya.maintenance.access import CHECK_GROUPS
from cya.maintenance.bootstrap import starting_grants


def before_equipment_checks():
    """The starting grants of an agency that subscribed before equipment checks (MAZ-2)."""

    def older(module):
        return tuple(pair for pair in starting_grants(module) if pair[1] not in CHECK_GROUPS)

    return mock.patch("cya.maintenance.bootstrap.starting_grants", older)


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
