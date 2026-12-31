from django.test import SimpleTestCase

from cya.equipment_maintenance import registry, urls
from cya.routing import modules
from cya.routing.registries import REGISTRIES


class EquipmentMaintenanceRegistryTests(SimpleTestCase):
    def test_every_route_of_the_module_is_registered(self):
        self.assertEqual(registry.URL_NAMES, {pattern.name for pattern in urls.urlpatterns})

    def test_what_a_read_only_visit_may_open(self):
        never = registry.POSTED | {
            "equipment-maintenance-check-report-export",
            "equipment-maintenance-report-export",
        }
        self.assertEqual(registry.VIEW_AS_READABLE, registry.ROUTES - never - registry.FILE)
        self.assertEqual(
            registry.READABLE_WHILE_OFFBOARDING,
            registry.ROUTES - never - registry.WEBSOCKET_ROUTES,
        )

    def test_core_collects_this_registry(self):
        self.assertIs(dict(REGISTRIES)["equipment_maintenance"], registry)

    def test_the_module_alone_has_its_shared_records_and_no_other_module(self):
        with modules.test_agency_modules({"equipment_maintenance"}):
            available = {mark for mark in modules.MARKS if modules.available(mark)}
        self.assertEqual(
            available,
            {
                modules.CORE,
                "equipment_maintenance",
                modules.VEHICLE_RECORDS,
                "asset-records",
                modules.SUPPLIER_DIRECTORY,
                modules.MAINTENANCE,
                modules.CHECK_SETTINGS,
            },
        )
