"""Public test-support surface for the inspections module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.inspections.tests directly.

For production code, use cya.inspections.facade for public APIs and cya.inspections.registry
for module discovery. The testing module is only for test code.
"""

from datetime import timedelta

from cya.inspections.tests.test_crew_ui import CrewUiCase
from cya.inspections.tests.test_paper_entry_ui import PaperUiCase
from cya.inspections.tests.test_activity import ActivityCase
from cya.inspections.tests.test_session_deadline import DeadlineCase

# Re-export PaperCheckCase if it exists
try:
    from cya.inspections.tests.test_paper_history_ui import PaperHistoryCase
except ImportError:
    PaperHistoryCase = None

HOUR = timedelta(hours=1)

__all__ = ("CrewUiCase", "PaperUiCase", "ActivityCase", "DeadlineCase", "HOUR", "PageTests")

# Conditionally include PaperHistoryCase if available
if PaperHistoryCase is not None:
    __all__ = __all__ + ("PaperHistoryCase",)

# PageTests is defined in test_crew_ui.py alongside CrewUiCase
# We need to re-export it - let's add it dynamically
import sys

_module = sys.modules[__name__]
from cya.inspections.tests.test_crew_ui import PageTests

setattr(_module, "PageTests", PageTests)
__all__ = __all__ + ("PageTests",)
