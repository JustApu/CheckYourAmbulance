"""Public test-support surface for the seals module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.seals.tests.support directly.

For production code, use cya.seals.facade for public APIs and cya.seals.registry
for module discovery. The testing module is only for test code.
"""

from cya.seals.tests.support import SealsCase

__all__ = ("SealsCase",)
