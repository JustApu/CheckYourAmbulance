"""Public test-support surface for the conditions module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.conditions.tests directly (except for specific fixtures documented here).

For production code, use cya.conditions.facade for public APIs and cya.conditions.registry
for module discovery. The testing module is only for test code.
"""

# Conditions module doesn't have a support.py file, so no public fixtures yet
__all__ = ()
