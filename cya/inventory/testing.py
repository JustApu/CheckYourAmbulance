"""Public test-support surface for the Inventory module (issue #759).

Another module's tests import Inventory code only from here, from the facade or from the
registry (docs/modules.md, "Public test-support surface"). Runtime code never imports this
module. Add a name only when another module's test needs it.
"""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("vehicle_checks")

from cya.inventory.commands import create_location, retire_location
from cya.inventory.incident_file_lifecycle import remove_expired_incident_copies
from cya.inventory.tests.test_restocking import RestockingCase

__all__ = (
    "RestockingCase",
    "create_location",
    "remove_expired_incident_copies",
    "retire_location",
)
