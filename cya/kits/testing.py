"""Public test-support surface for the kits module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.kits.tests directly.

For production code, use cya.kits.facade for public APIs and cya.kits.registry
for module discovery. The testing module is only for test code.
"""

from cya.kits.tests.support import KitCase
from cya.kits import item_alias_views

__all__ = ("KitCase", "item_alias_views")
