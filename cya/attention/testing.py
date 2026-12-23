"""Public test-support surface for the attention module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.attention.tests.support directly.

For production code, use cya.attention.facade for public APIs and cya.attention.registry
for module discovery. The testing module is only for test code.
"""

from cya.attention.tests.support import AttentionCase

__all__ = ("AttentionCase",)
