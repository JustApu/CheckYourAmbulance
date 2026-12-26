"""Public test-support surface for the checklists module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.checklists.tests directly.

For production code, use cya.checklists.facade for public APIs and cya.checklists.registry
for module discovery. The testing module is only for test code.
"""

from cya.checklists.tests.support import (
    ALL_OUTCOMES,
    ChecklistCase,
    InventoryAuditCleanup,
    ids,
)
from cya.checklists import models

__all__ = (
    "ALL_OUTCOMES",
    "ChecklistCase",
    "InventoryAuditCleanup",
    "ids",
    "models",
)
