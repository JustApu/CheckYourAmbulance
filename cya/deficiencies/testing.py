"""Public test-support surface for the deficiencies module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.deficiencies.tests directly.

For production code, use cya.deficiencies.facade for public APIs and cya.deficiencies.registry
for module discovery. The testing module is only for test code.
"""

from cya.deficiencies.tests.support import DeficiencyCase
from cya.deficiencies import models, closure
from cya.deficiencies.tests.support import DeficiencyCase

__all__ = ("DeficiencyCase", "models", "closure")
