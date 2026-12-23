"""Public test-support surface for the schedules module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.schedules.tests.support directly.

For production code, use cya.schedules.facade for public APIs and cya.schedules.registry
for module discovery. The testing module is only for test code.
"""

from cya.schedules.tests.support import SchedulesCase

__all__ = ("SchedulesCase",)
