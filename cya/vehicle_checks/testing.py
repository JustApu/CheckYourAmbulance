"""Public test-support surface for the vehicle_checks module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.vehicle_checks.tests directly (except for specific fixtures documented here).

For production code, use cya.vehicle_checks.facade for public APIs and cya.vehicle_checks.registry
for module discovery. The testing module is only for test code.
"""

# Exports for cross-module test imports
from cya.vehicle_checks.tests.test_registry import RegistryCase

__all__ = ("RegistryCase",)
