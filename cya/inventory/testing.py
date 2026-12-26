"""Public test-support surface for the inventory module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.inventory.tests directly.

For production code, use cya.inventory.facade for public APIs and cya.inventory.registry
for module discovery. The testing module is only for test code.
"""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("vehicle_checks")

from cya.inventory.incident_file_lifecycle import (
    remove_expired_incident_copies,
    restore_incident_copies,
)
from cya.inventory.tests.test_restocking import RestockingCase

__all__ = ("RestockingCase", "remove_expired_incident_copies", "restore_incident_copies")
