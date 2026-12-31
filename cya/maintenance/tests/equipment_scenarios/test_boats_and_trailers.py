"""A boat and a trailer are equipment, never vehicles (SPEC AC-71(7), VEH-1, issue #845)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")
require_module_for_tests("vehicle_checks")

from django.urls import reverse

from cya.checks.commands import CheckError, record_check
from cya.checks.models import CheckRecord
from cya.deficiencies.models import Deficiency
from cya.inspections.commands import SessionError, open_or_join_session
from cya.maintenance.tests.equipment_scenarios.base import EquipmentScenario, condition
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_CHECKS, VEHICLE_MAINTENANCE

HIN = "ABC12345D404"  # 12 characters, as on a boat
TRAILER_VIN = "1UYVS25348U123456"


class BoatAndTrailerTests(EquipmentScenario):
    def setUp(self):
        super().setUp()
        self.enterContext(self.using(VEHICLE_CHECKS, VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE))
        self.template_version = self.published_version()
        self.numbers = {
            self.new_asset("BOAT-1", "Rescue boat 1", serial_number=HIN): HIN,
            self.new_asset("TRAILER-1", "Hazmat trailer", serial_number=TRAILER_VIN): TRAILER_VIN,
        }

    def test_their_number_is_the_serial_number(self):
        for asset_id, number in self.numbers.items():
            with self.subTest(number=number):
                self.assertContains(self.page("equipment-asset", asset_id), number)

    def test_no_page_of_a_vehicle_offers_them(self):
        client = self.browser(self.admin)
        for name in ("status", "inspection", "fleet-readiness", "vehicle-admin-list"):
            page = client.get(reverse(name))
            with self.subTest(page=name):
                self.assertEqual(page.status_code, 200)
                self.assertContains(page, self.vehicles[0].display_name)
                for words in ("Rescue boat 1", "Hazmat trailer", *self.numbers):
                    self.assertNotContains(page, words)
        for asset_id in self.numbers:
            self.assertEqual(
                client.get(reverse("status-vehicle", args=[asset_id])).status_code, 404
            )

    def test_an_inspection_or_a_check_of_a_vehicle_cannot_name_them(self):
        for asset_id in self.numbers:
            with self.subTest(asset_id=asset_id):
                with self.assertRaises(SessionError):
                    open_or_join_session(
                        vehicle_id=asset_id,
                        template_id=str(self.template.pk),
                        **self.context(self.crew),
                    )
                with self.assertRaises(CheckError):
                    record_check(
                        vehicle_id=asset_id,
                        item_id=str(self.suction.pk),
                        checklist_version_id=self.template_version,
                        outcome="PASSED",
                        **self.context(self.crew),
                    )
        self.assertFalse(CheckRecord.all_subjects.exists())

    def test_they_are_checked_as_equipment(self):
        for asset_id in self.numbers:
            with self.subTest(asset_id=asset_id):
                pin = self.publish_items(asset_id, [condition("Hull or frame")])["Hull or frame"]
                page = self.page("equipment-asset-check", asset_id, user=self.crew)
                self.assertContains(page, "Hull or frame")
                for words in ("Odometer", "Engine hours", "Seal"):
                    self.assertNotContains(page, words)
                made = self.fails(pin)
                self.assertEqual(
                    CheckRecord.all_subjects.get(pk=made["check_id"]).outcome, "FAILED"
                )
                self.assertTrue(Deficiency.all_subjects.filter(asset_id=asset_id).exists())
