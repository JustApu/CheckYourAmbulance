from django.test import SimpleTestCase

from cya.equipment_maintenance import registry
from cya.routing import modules
from cya.routing.registries import REGISTRIES


class EquipmentMaintenanceRegistryTests(SimpleTestCase):
    def test_asset_workflow_routes_are_registered(self):
        self.assertEqual(
            registry.ROUTES,
            {
                "equipment-maintenance",
                "equipment-maintenance-setup",
                "equipment-maintenance-template",
                "equipment-maintenance-template-new",
                "equipment-assets",
                "equipment-asset-new",
                "equipment-asset",
                "equipment-maintenance-vendors",
            },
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
            },
        )
