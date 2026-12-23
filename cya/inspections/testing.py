"""Public test-support surface for the inspections module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.inspections.tests directly (except for specific fixtures documented here).

For production code, use cya.inspections.facade for public APIs and cya.inspections.registry
for module discovery. The testing module is only for test code.
"""

from cya.inspections.tests.test_activity import HOUR, ActivityCase
from cya.inspections.tests.test_crew_ui import CrewUiCase, PageTests
from cya.inspections.tests.test_paper_entry_ui import PaperUiCase
from cya.inspections.tests.test_session_deadline import DeadlineCase

__all__ = (
    "CrewUiCase",
    "PageTests",
    "PaperUiCase",
    "HOUR",
    "ActivityCase",
    "DeadlineCase",
)
