"""Public test-support surface for the Ambulance checks module (issue #759).

Another module's tests import Ambulance checks code only from here, from the facade or from the
registry (docs/modules.md, "Public test-support surface"). Runtime code never imports this
module. Add a name only when another module's test needs it.
"""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("vehicle_checks")

from cya.checklists.models import Item, Vehicle
from cya.checks.models import CheckObligationLink, CheckRecord
from cya.deficiencies.closure import close_administrator
from cya.deficiencies.models import (
    Deficiency,
    DeficiencyEvent,
    DeficiencyEvidence,
    DeficiencyProjection,
)
from cya.deficiencies.tests.support import DeficiencyCase
from cya.inspections.workflow_views import deficiency as deficiency_page
from cya.kits.item_alias_views import item_names
from cya.obligations.models import Obligation

__all__ = (
    "CheckObligationLink",
    "CheckRecord",
    "Deficiency",
    "DeficiencyCase",
    "DeficiencyEvent",
    "DeficiencyEvidence",
    "DeficiencyProjection",
    "Item",
    "Obligation",
    "Vehicle",
    "close_administrator",
    "deficiency_page",
    "item_names",
)
