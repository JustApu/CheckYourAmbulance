"""Public test-support surface for the odometer module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.odometer.tests.support directly.

For production code, use cya.odometer.facade for public APIs and cya.odometer.registry
for module discovery. The testing module is only for test code.
"""

from cya.odometer.tests.support import OdometerCase

__all__ = ("OdometerCase",)
