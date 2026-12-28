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
from cya.deficiencies.acknowledgement import acknowledgement_maximum
from cya.deficiencies.closure import close_administrator
from cya.deficiencies.models import (
    DeficiencyAgeRule,
    DeficiencyCategory,
    Deficiency,
    DeficiencyEvent,
    DeficiencyEvidence,
    DeficiencyProjection,
    DeficiencySeverity,
)
from cya.deficiencies.photo_lifecycle import (
    archive_pending_photos,
    cleanup_purged_server_copies,
    remove_expired_server_copies,
    restore_open_server_copies,
)
from cya.deficiencies.tests.support import DeficiencyCase
from cya.inspections.models import DEFAULT_RESUME_LIMIT_HOURS
from cya.inspections.resume_limit import resume_limit_hours
from cya.inspections.workflow_views import deficiency as deficiency_page
from cya.kits.item_alias_views import item_names
from cya.obligations.models import Obligation

__all__ = (
    "CheckObligationLink",
    "CheckRecord",
    "Deficiency",
    "DeficiencyAgeRule",
    "DeficiencyCategory",
    "DeficiencyCase",
    "DeficiencyEvent",
    "DeficiencyEvidence",
    "DeficiencyProjection",
    "DeficiencySeverity",
    "DEFAULT_RESUME_LIMIT_HOURS",
    "Item",
    "Obligation",
    "Vehicle",
    "acknowledgement_maximum",
    "archive_pending_photos",
    "close_administrator",
    "cleanup_purged_server_copies",
    "deficiency_page",
    "item_names",
    "remove_expired_server_copies",
    "restore_open_server_copies",
    "resume_limit_hours",
)
