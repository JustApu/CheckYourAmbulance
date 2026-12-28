from datetime import UTC, date, datetime, time

from django.test import SimpleTestCase
from django.utils import timezone

from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_CHECKS,
    module_is_subscribed,
    test_agency_modules,
)
from cya.testing.agency_case import AgencyCase
from cya.testing.installed import requires_module
from cya.vehicle_checks import facade


class EquipmentCheckSubjectFacadeTests(SimpleTestCase):
    def test_equipment_only_subject_works_without_a_vehicle(self):
        asset_id = "04b27c27-e278-4871-93d7-8b880b21f993"

        with test_agency_modules({EQUIPMENT_MAINTENANCE}):
            self.assertTrue(module_is_subscribed(EQUIPMENT_MAINTENANCE))
            self.assertFalse(module_is_subscribed(VEHICLE_CHECKS))
            subject = facade.equipment_check_subject(asset_id)
            self.assertEqual(subject.kind, "asset")
            self.assertEqual(subject.id, asset_id)

    def test_station_local_publication_time_uses_the_shared_dst_rule(self):
        self.assertEqual(
            facade.resolve_equipment_local_time(
                date(2026, 3, 8), time(2, 30), "America/New_York"
            ),
            datetime(2026, 3, 8, 7, 0, tzinfo=UTC),
        )


@requires_module(VEHICLE_CHECKS)
class EquipmentOnlySharedCheckTests(AgencyCase):
    def setUp(self):
        super().setUp()
        from cya.accounts.models import Organization
        from cya.routing.registries import registered_objects

        self.vehicle_org = self.org
        self.equipment_org = Organization.objects.create(
            name="Equipment-only agency", station_zone="UTC"
        )
        seeders = registered_objects("ORGANIZATION_SEEDERS")
        for organization in (self.vehicle_org, self.equipment_org):
            for _module, seeder in seeders:
                seeder(organization.pk, self.now)

        with test_agency_modules({VEHICLE_CHECKS}):
            self.assertTrue(module_is_subscribed(VEHICLE_CHECKS))

        with test_agency_modules({EQUIPMENT_MAINTENANCE}):
            self.assertTrue(module_is_subscribed(EQUIPMENT_MAINTENANCE))
            self.assertFalse(module_is_subscribed(VEHICLE_CHECKS))

    def test_equipment_only_agency_has_the_shared_starting_settings(self):
        from cya.vehicle_checks.testing import (
            DEFAULT_RESUME_LIMIT_HOURS,
            DeficiencyAgeRule,
            DeficiencyCategory,
            DeficiencySeverity,
            acknowledgement_maximum,
            resume_limit_hours,
        )

        def settings_for(organization_id):
            categories = tuple(
                DeficiencyCategory.objects.filter(organization_id=organization_id)
                .order_by("label")
                .values_list("label", "supply_related", "vehicle_related", "active")
            )
            severities = tuple(
                DeficiencySeverity.objects.filter(organization_id=organization_id)
                .order_by("code", "revision")
                .values_list("code", "label", "description", "rank", "active")
            )
            age_rules = tuple(
                DeficiencyAgeRule.objects.filter(organization_id=organization_id)
                .order_by("revision")
                .values_list(
                    "age_thresholds_days", "long_running_age_days", "long_running_extensions"
                )
            )
            return {
                "categories": categories,
                "severities": severities,
                "acknowledgement": acknowledgement_maximum(organization_id),
                "age_rules": age_rules,
                "resume_limit": resume_limit_hours(organization_id),
            }

        self.assertEqual(settings_for(self.equipment_org.pk), settings_for(self.vehicle_org.pk))
        equipment_settings = settings_for(self.equipment_org.pk)
        self.assertEqual(
            [row[0] for row in equipment_settings["categories"]],
            ["Equipment", "Other", "Supplies / stock", "Vehicle"],
        )
        self.assertEqual(
            [row[0] for row in equipment_settings["severities"]],
            ["CRITICAL", "HIGH", "LOW", "MEDIUM"],
        )
        self.assertEqual(equipment_settings["acknowledgement"], {"maximum": None, "history": []})
        self.assertEqual(equipment_settings["age_rules"], ())
        self.assertEqual(equipment_settings["resume_limit"], DEFAULT_RESUME_LIMIT_HOURS)

    def test_shared_photo_jobs_run_for_equipment_only_without_vehicles(self):
        from cya.vehicle_checks.testing import (
            Vehicle,
            archive_pending_photos,
            cleanup_purged_server_copies,
            remove_expired_server_copies,
            restore_open_server_copies,
        )

        organization_id = str(self.equipment_org.pk)
        self.assertFalse(Vehicle.objects.filter(organization_id=organization_id).exists())
        with test_agency_modules({EQUIPMENT_MAINTENANCE}):
            self.assertTrue(module_is_subscribed(EQUIPMENT_MAINTENANCE))
            self.assertFalse(module_is_subscribed(VEHICLE_CHECKS))
            reports = (
                archive_pending_photos(organization_id),
                remove_expired_server_copies(organization_id, now=timezone.now()),
                cleanup_purged_server_copies(organization_id),
                restore_open_server_copies(organization_id),
            )

        for report in reports:
            with self.subTest(report=type(report).__name__):
                self.assertEqual(report.errors, 0)
        self.assertEqual(reports[0].archived, 0)
        self.assertEqual(reports[1].removed, 0)
        self.assertEqual(reports[2].removed, 0)
        self.assertEqual(reports[3].restored, 0)
