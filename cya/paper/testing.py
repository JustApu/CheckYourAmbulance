"""Public test-support surface for the paper module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.paper.tests directly.

For production code, use cya.paper.facade for public APIs and cya.paper.registry
for module discovery. The testing module is only for test code.
"""

from cya.paper.tests.support import ENTRY, JUNE_2, PaperCase, PaperCheckCase

__all__ = ("ENTRY", "JUNE_2", "PaperCase", "PaperCheckCase")
