"""Public test-support surface for the inventory module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.inventory.tests directly.

For production code, use cya.inventory.facade for public APIs and cya.inventory.registry
for module discovery. The testing module is only for test code.
"""

from cya.inventory.tests.test_restocking import BOTH_MODULES, GLOVES, GOWNS, LATER, RestockingCase

__all__ = ("BOTH_MODULES", "GLOVES", "GOWNS", "LATER", "RestockingCase")
