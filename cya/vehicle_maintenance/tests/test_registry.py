from django.test import SimpleTestCase

from cya.routing import modules
from cya.routing.registries import REGISTRIES
from cya.vehicle_maintenance import registry


class VehicleMaintenanceRegistryTests(SimpleTestCase):
    def test_core_collects_this_registry(self):
        self.assertIs(dict(REGISTRIES)["vehicle_maintenance"], registry)

    def test_the_module_alone_has_its_shared_records_and_no_other_module(self):
        with modules.test_agency_modules({"vehicle_maintenance"}):
            available = {mark for mark in modules.MARKS if modules.available(mark)}
        self.assertEqual(
            available,
            {
                modules.CORE,
                "vehicle_maintenance",
                modules.VEHICLE_RECORDS,
                modules.METER_READINGS,
                modules.SUPPLIER_DIRECTORY,
                modules.MAINTENANCE,
            },
        )

    def test_report_export_is_not_a_read_only_view_as_or_offboarding_route(self):
        self.assertIn("vehicle-maintenance-reports", registry.VIEW_AS_READABLE)
        self.assertIn("vehicle-maintenance-reports", registry.READABLE_WHILE_OFFBOARDING)
        self.assertNotIn("vehicle-maintenance-report-export", registry.VIEW_AS_READABLE)
        self.assertNotIn("vehicle-maintenance-report-export", registry.READABLE_WHILE_OFFBOARDING)

    def test_file_route_is_offboarding_readable_and_posted_routes_are_not_readable(self):
        self.assertNotIn("vehicle-maintenance-file", registry.VIEW_AS_READABLE)
        self.assertIn("vehicle-maintenance-file", registry.READABLE_WHILE_OFFBOARDING)
        self.assertFalse(registry.POSTED & registry.VIEW_AS_READABLE)
        self.assertFalse(registry.POSTED & registry.READABLE_WHILE_OFFBOARDING)
