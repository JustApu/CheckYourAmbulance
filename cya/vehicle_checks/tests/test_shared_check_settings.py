from unittest import mock

from cya.authorization.policy import POLICY, ROW_PARTS, permitted
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.deficiencies import acknowledgement, age, configuration
from cya.inspections import resume_limit
from cya.routing.modules import (
    CHECK_SETTINGS,
    EQUIPMENT_MAINTENANCE,
    SHARED_ACTIONS,
    SHARED_ROUTES,
    VEHICLE_CHECKS,
    has_module,
    test_agency_modules,
)
from cya.testing.agency_case import AgencyCase
from cya.vehicle_checks import facade


class SharedCheckSettingsTests(AgencyCase):
    def setUp(self):
        super().setUp()
        facade.seed_organization(self.org.pk, self.now)

    def test_equipment_only_agency_can_change_each_shared_problem_setting(self):
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
            mock.patch("cya.routing.modules._equipment_checks_open", return_value=True),
        ):
            category = configuration.configure_category(
                category_id=None,
                label="Asset check",
                supply_related=False,
                vehicle_related=False,
                active=True,
                **self.context(),
            )
            severity = configuration.configure_severity(
                code="EQUIPMENT_TEST",
                label="Equipment",
                description="Equipment check setting test",
                rank=5,
                active=True,
                **self.context(),
            )
            acknowledgement_rule = acknowledgement.set_acknowledgement_maximum(
                maximum_days=4,
                **self.context(),
            )
            age_rule = age.set_age_rule(
                age_thresholds_days=[3, 7],
                long_running_age_days=30,
                long_running_extensions=4,
                **self.context(),
            )
            resume_rule = resume_limit.set_resume_limit(hours=8, **self.context())

        self.assertEqual(category.body["revision"], 1)
        self.assertEqual(severity.body["revision"], 1)
        self.assertEqual(acknowledgement_rule.body["revision"], 1)
        self.assertEqual(age_rule.body["revision"], 1)
        self.assertEqual(resume_rule.body["revision"], 1)

    def test_shared_problem_settings_are_refused_when_both_modules_are_off(self):
        with test_agency_modules(set()):
            calls = (
                lambda: configuration.configure_category(
                    category_id=None,
                    label="Asset check",
                    supply_related=False,
                    vehicle_related=False,
                    active=True,
                    **self.context(),
                ),
                lambda: configuration.configure_severity(
                    code="EQUIPMENT_TEST",
                    label="Equipment",
                    description="Equipment check setting test",
                    rank=5,
                    active=True,
                    **self.context(),
                ),
                lambda: acknowledgement.set_acknowledgement_maximum(
                    maximum_days=4,
                    **self.context(),
                ),
                lambda: age.set_age_rule(
                    age_thresholds_days=[3, 7],
                    long_running_age_days=30,
                    long_running_extensions=4,
                    **self.context(),
                ),
                lambda: resume_limit.set_resume_limit(hours=8, **self.context()),
            )
            for call in calls:
                with self.subTest(call=call), self.assertRaises(CommandDenied):
                    call()

    def test_equipment_only_closed_gate_denies_settings_actions_and_audits_command(self):
        actions = (
            "configure_deficiency_categories_severities",
            "configure_problem_limits",
            "set_inspection_resume_limit",
        )
        with test_agency_modules({EQUIPMENT_MAINTENANCE}):
            for action in actions:
                with self.subTest(action=action):
                    self.assertFalse(permitted(action, str(self.admin.pk), ("ADMINISTRATOR",)))

            before = AuditEvent.objects.filter(
                organization_id=self.org.pk,
                actor_user_id=self.admin.pk,
                action=resume_limit.LIMIT_COMMAND,
                outcome="DENIED",
            ).count()
            with self.assertRaises(CommandDenied):
                resume_limit.set_resume_limit(hours=8, **self.context())
            self.assertEqual(
                AuditEvent.objects.filter(
                    organization_id=self.org.pk,
                    actor_user_id=self.admin.pk,
                    action=resume_limit.LIMIT_COMMAND,
                    outcome="DENIED",
                ).count(),
                before + 1,
            )

    def test_shared_mark_uses_the_vehicle_module_or_the_open_equipment_gate(self):
        with mock.patch("cya.routing.modules._equipment_checks_open", return_value=False):
            self.assertTrue(has_module({VEHICLE_CHECKS}, CHECK_SETTINGS))
            self.assertTrue(has_module({VEHICLE_CHECKS, EQUIPMENT_MAINTENANCE}, CHECK_SETTINGS))
            self.assertFalse(has_module({EQUIPMENT_MAINTENANCE}, CHECK_SETTINGS))
            self.assertFalse(has_module(set(), CHECK_SETTINGS))
        with mock.patch("cya.routing.modules._equipment_checks_open", return_value=True):
            self.assertTrue(has_module({EQUIPMENT_MAINTENANCE}, CHECK_SETTINGS))

    def test_existing_settings_pages_and_actions_use_the_shared_mark(self):
        routes = (
            "deficiency-configuration",
            "inspection-session-settings",
            "api-deficiency-configuration",
            "api-deficiency-category-configuration",
            "api-deficiency-severity-configuration",
            "api-deficiency-severity-reorder",
            "api-deficiency-acknowledgement-maximum",
            "api-deficiency-age-rule",
        )
        for route in routes:
            with self.subTest(route=route):
                self.assertEqual(SHARED_ROUTES[route], CHECK_SETTINGS)
        for action in (
            "configure_deficiency_categories_severities",
            "configure_problem_limits",
            "set_inspection_resume_limit",
        ):
            with self.subTest(action=action):
                self.assertEqual(SHARED_ACTIONS[action], CHECK_SETTINGS)
        self.assertIn("configure_deficiency_categories_severities", POLICY)
        self.assertEqual(
            ROW_PARTS["configure_problem_limits"], "configure_schedules_thresholds_notifications"
        )
