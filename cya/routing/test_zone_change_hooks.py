"""The zone change reaches the schedules module through the ZONE_CHANGE hook (issue #742).

A missing hook must raise and leave a raised fence up; it must never read as "no receipt", which
would lower a fence that has to stay up until the agency's transaction is known not to have
committed.
"""

from unittest import mock

from django.test import SimpleTestCase

from cya.routing import registries, schema, zone_changes
from cya.routing.test_zone_changes import ZoneCase
from cya.testing.agency import TEST_AGENCY_ID

HOOKS = (
    "ZoneChange",
    "plan_zone_change",
    "apply_zone_change",
    "receipt_exists",
    "current_revisions",
    "later_revisions",
)


class RegisteredTests(SimpleTestCase):
    def test_every_zone_change_function_is_registered_and_callable(self):
        hooks = registries.registered_hooks("ZONE_CHANGE")
        self.assertEqual(sorted(hooks), sorted(HOOKS))
        for name in HOOKS:
            with self.subTest(name=name):
                self.assertTrue(callable(hooks[name]))

    def test_the_helper_raises_for_a_hook_that_is_not_registered(self):
        with mock.patch.object(registries, "registered_hooks", return_value={}):
            for name in HOOKS:
                with self.subTest(name=name), self.assertRaises(KeyError):
                    schema.zone_change_hook(name)


class MissingHookTests(ZoneCase):
    def test_a_missing_hook_raises_and_leaves_the_raised_fence_up(self):
        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        raised = (True, "ZONE", str(change.operation_id))
        self.assertEqual(self.fence(), raised)
        with mock.patch.object(registries, "registered_hooks", return_value={}):
            with self.assertRaises(KeyError):
                self.apply(change)
        self.assertEqual(self.fence(), raised, "an unresolved hook never lowers the fence")
        self.assertEqual(self.zone(), "UTC")
        self.assertIsNone(self.end(change))
        # With the hooks back, the next run resumes the change and finishes it.
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assert_applied(change)

    def test_the_override_check_raises_for_a_missing_hook_instead_of_reading_no_receipt(self):
        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        with mock.patch.object(registries, "registered_hooks", return_value={}):
            with self.assertRaises(KeyError):
                schema._refuse_if_zone_committed(TEST_AGENCY_ID)
        self.assertEqual(self.fence(), (True, "ZONE", str(change.operation_id)))
