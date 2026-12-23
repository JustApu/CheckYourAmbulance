"""Public test-support surface for the notifications module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.notifications.tests.support directly.

For production code, use cya.notifications.facade for public APIs and cya.notifications.registry
for module discovery. The testing module is only for test code.
"""

from cya.notifications.tests.support import NotificationCase

__all__ = ("NotificationCase",)
