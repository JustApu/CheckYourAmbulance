"""Equipment report pages and audited exports (SPEC 19.0.0 MRP-1, issue #812)."""

from datetime import UTC, datetime
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse

from cya.core.models import AuditEvent
from cya.maintenance import assets, work
from cya.maintenance.subjects import ASSET_SCOPE
from cya.maintenance.tests.test_work_pages import WorkPageCase
from cya.maintenance.work import WorkText
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.testing.role_http import real_collaborator_settings


@override_settings(**real_collaborator_settings())
class EquipmentReportPageTests(WorkPageCase):
    def setUp(self):
        super().setUp()
        modules = {INVENTORY, EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE}
        self.enterContext(test_agency_modules(modules))
        self.enterContext(test_agency_modules(modules, agency_id=str(self.org.pk)))
        made = assets.create_equipment_asset(
            values={"asset_tag": "SYN-REPORT-PAGE", "name": "Synthetic report asset"},
            **self.context(self.admin),
        )
        self.asset_id = str(made.body["asset_id"])
        work.post_work(
            scope=ASSET_SCOPE,
            asset_id=self.asset_id,
            text=WorkText(
                kind="REPAIR",
                performed_at=datetime(2026, 1, 10, 12, tzinfo=UTC),
                description="Synthetic equipment repair",
                performed_by="Station 1",
            ),
            **self.context(self.admin),
        )
        self.admin_client = self.harness.sign_in("admin")[0]

    def test_report_and_export_stay_in_the_equipment_scope(self):
        page_url = reverse("equipment-maintenance-reports")
        page = self.admin_client.get(page_url, {"report": "work", "run": "1"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="asset"')
        self.assertNotContains(page, 'name="vehicle"')
        self.assertContains(page, "Synthetic report asset")
        self.assertContains(page, "Synthetic equipment repair")
        self.assertContains(page, reverse("equipment-maintenance-report-export"))
        self.assertNotContains(page, reverse("vehicle-maintenance-report-export"))

        exported = self.admin_client.get(
            reverse("equipment-maintenance-report-export"),
            {
                "report": "work",
                "format": "csv",
                "operation_id": str(uuid4()),
                "asset": self.asset_id,
            },
        )
        self.assertEqual(exported.status_code, 200)
        self.assertTrue(
            exported["Content-Disposition"].endswith('"equipment-maintenance-work.csv"')
        )
        contents = exported.content.decode("utf-8")
        self.assertTrue(contents.startswith("Asset,"))
        self.assertIn("Synthetic report asset", contents)
        self.assertIn("Synthetic equipment repair", contents)
        self.assertTrue(AuditEvent.objects.filter(action="MAINTENANCE_REPORT_EXPORT").exists())

    def test_equipment_asset_and_place_report_is_available_in_page_and_export(self):
        page = self.admin_client.get(
            reverse("equipment-maintenance-reports"),
            {"report": "assets", "run": "1"},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Equipment maintenance reports")
        self.assertContains(page, "Assets with their places")
        # The places are chosen from a menu, as in the due list.
        self.assertContains(page, '<option value="Not recorded">Not recorded</option>', html=True)
        self.assertContains(page, "Synthetic report asset")
        self.assertContains(page, "Not recorded")

        exported = self.admin_client.get(
            reverse("equipment-maintenance-report-export"),
            {
                "report": "assets",
                "format": "csv",
                "operation_id": str(uuid4()),
                "place": "Not recorded",
            },
        )
        self.assertEqual(exported.status_code, 200)
        contents = exported.content.decode("utf-8")
        self.assertIn("Asset ID,Name,Category,Serial number,Make,Model,Place,Status", contents)
        self.assertIn("SYN-REPORT-PAGE", contents)

    def test_equipment_report_routes_are_unavailable_when_the_module_is_off(self):
        modules = {INVENTORY, VEHICLE_MAINTENANCE}
        with (
            test_agency_modules(modules),
            test_agency_modules(modules, agency_id=str(self.org.pk)),
        ):
            for route in (
                "equipment-maintenance-reports",
                "equipment-maintenance-report-export",
            ):
                with self.subTest(route=route):
                    answer = self.admin_client.get(
                        reverse(route),
                        {
                            "report": "work",
                            "format": "csv",
                            "operation_id": str(uuid4()),
                        },
                    )
                    self.assertEqual(answer.status_code, 404)
