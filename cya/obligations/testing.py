"""Public test-support surface for the obligations module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.obligations.tests directly.

For production code, use cya.obligations.facade for public APIs and cya.obligations.registry
for module discovery. The testing module is only for test code.
"""

from cya.obligations.tests.support import Clock, ObligationCase
from cya.obligations import models

__all__ = ("Clock", "ObligationCase", "models")
