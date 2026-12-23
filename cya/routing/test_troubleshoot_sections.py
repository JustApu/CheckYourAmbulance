"""The troubleshooting reads that modules supply (issue #740).

`configuration` is read through the TROUBLESHOOT_SECTIONS hook. Its reads run on a read-only agency
connection that is not one transaction, so the order of its queries is part of what it does.
"""

from django.db import connections
from django.test.utils import CaptureQueriesContext

from cya.accounts.models import Organization
from cya.checklists.models import ChecklistTemplate, ChecklistVersion
from cya.deficiencies.models import (
    DeficiencyAcknowledgementRule,
    DeficiencyAgeRule,
    DeficiencyCategory,
    DeficiencySeverity,
)
from cya.inspections.models import SessionResumeLimit
from cya.notifications.models import MailRelay, NotificationPolicy, NotificationRecipientRule
from cya.operations.models import VehicleAssignmentLimit
from cya.routing import troubleshoot_read as read
from cya.routing.registries import registered_hooks
from cya.routing.test_troubleshoot_scope import ScopeCase
from cya.schedules.models import ScheduleRule
from cya.testing.agency import TEST_AGENCY_ID

# The order in which the one function read these tables before it was split (a publication read
# follows the versions only when there are versions, so it is not listed).
CONFIGURATION_READS = (
    MailRelay,
    ChecklistVersion,
    Organization,
    NotificationPolicy,
    NotificationRecipientRule,
    DeficiencyCategory,
    DeficiencySeverity,
    DeficiencyAgeRule,
    DeficiencyAcknowledgementRule,
    ScheduleRule,
    ChecklistTemplate,
    SessionResumeLimit,
    VehicleAssignmentLimit,
)

KEYS = (
    "organization",
    "mail_relay",
    "notification_policy",
    "recipient_rules",
    "categories",
    "severities",
    "age_rule",
    "acknowledgement_rule",
    "schedule_rules",
    "templates",
    "versions",
    "resume_limit",
    "assignment_limit",
)


class TroubleshootSectionTests(ScopeCase):
    def test_the_sections_are_registered_and_resolve(self):
        hooks = registered_hooks("TROUBLESHOOT_SECTIONS")
        for name in ("configuration", "vehicle", "vehicle_ids_by_name"):
            with self.subTest(name=name):
                self.assertTrue(callable(hooks[name]))

    def test_configuration_keeps_its_keys_in_order(self):
        with read.agency_reader(TEST_AGENCY_ID):
            data = read.configuration(str(self.org.pk))
        self.assertEqual(tuple(data), KEYS)

    def test_configuration_runs_its_queries_in_the_original_order(self):
        with read.agency_reader(TEST_AGENCY_ID):
            with CaptureQueriesContext(connections["default"]) as captured:
                read.configuration(str(self.org.pk))
        sql = [query["sql"] for query in captured.captured_queries]
        positions = []
        for model in CONFIGURATION_READS:
            needle = f"FROM `{model._meta.db_table}`"
            found = [i for i, text in enumerate(sql) if needle in text]
            self.assertTrue(found, f"no query reads {model._meta.db_table}")
            positions.append(found[0])
        self.assertEqual(positions, sorted(positions), "configuration queries ran out of order")
