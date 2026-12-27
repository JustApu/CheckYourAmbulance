from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import RequestFactory

from cya.core.audit_commands import CommandRefused
from cya.equipment_maintenance import asset_pages
from cya.maintenance.tests.test_grants import GrantCase
from cya.routing.modules import EQUIPMENT_MAINTENANCE, INVENTORY, test_agency_modules
from cya.testing.vehicles import create_vehicle


class EquipmentAssetPageTests(GrantCase):
    def asset_record(self, *, status="IN_SERVICE", in_inventory=False):
        return SimpleNamespace(
            id=str(uuid4()),
            asset_tag="EQA-1",
            name="Synthetic asset",
            serial_number="",
            make="",
            model_name="",
            category="",
            active=status not in {"RETIRED", "WRITTEN_OFF"},
            status=status,
            in_inventory=in_inventory,
            place_kind="UNKNOWN",
            place_location_id=None,
            place_label="Not recorded",
            place_vehicle_id=None,
            place_name=None,
            revision=1,
        )

    def render_detail(self, request, record, *, inventory_enabled=True, place_options=None):
        inventory_options = {
            "enabled": inventory_enabled,
            "ambiguous": False,
            "items": [{"id": "item-1", "name": "Synthetic item"}],
            "homes": [{"id": "home-1", "name": "Synthetic home"}],
            "variants": [],
            "conditions": [],
        }
        place_options = place_options or {"storage": [], "vehicles": [], "named": []}
        with (
            patch.object(asset_pages.assets, "asset_contexts", return_value={record.id: record}),
            patch.object(
                asset_pages.assets, "inventory_add_options", return_value=inventory_options
            ),
            patch.object(asset_pages.assets, "place_history", return_value=[]),
            patch.object(asset_pages.assets, "custody_contexts", return_value={}),
            patch.object(asset_pages.assets, "equipment_place_options", return_value=place_options),
        ):
            return asset_pages.asset_detail(request, record.id)

    def test_a_withheld_place_history_is_not_called_empty(self):
        request = RequestFactory().get("/")
        request.cya_user = self.admin
        record = self.asset_record(in_inventory=True)
        withheld = "you may not see its place history"
        page = self.render_detail(request, record)
        self.assertContains(page, "No recorded moves.")
        self.assertNotContains(page, withheld)
        record.place_kind = "NOT_VISIBLE"
        page = self.render_detail(request, record)
        self.assertContains(page, withheld)
        self.assertNotContains(page, "No recorded moves.")

    def test_asset_list_caps_a_large_offset(self):
        request = RequestFactory().get(
            "/equipment-maintenance/assets/", {"offset": "999999999999999999999999"}
        )
        request.cya_user = self.admin

        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
            patch.object(asset_pages.assets, "asset_options", return_value=[]) as options,
        ):
            response = asset_pages.asset_list(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(options.call_args.kwargs["offset"], 1_000_000)

    def test_asset_list_can_return_to_the_previous_page(self):
        request = RequestFactory().get("/equipment-maintenance/assets/", {"offset": "50"})
        request.cya_user = self.admin
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
            patch.object(asset_pages.assets, "asset_options", return_value=[self.asset_record()]),
        ):
            response = asset_pages.asset_list(request)

        self.assertContains(response, 'href="?offset=0">Show previous assets</a>')

    def test_viewer_without_equipment_manage_sees_an_available_inventory_add_form(self):
        record = self.asset_record()
        request = RequestFactory().get(f"/equipment-maintenance/assets/{record.id}/")
        request.cya_user = self.supervisor
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            response = self.render_detail(request, record)

        self.assertContains(response, 'name="action" value="add_to_inventory"')
        self.assertNotContains(response, "Save details")

    def test_refused_update_keeps_an_empty_posted_field_empty(self):
        record = self.asset_record()
        request = RequestFactory().post(
            f"/equipment-maintenance/assets/{record.id}/",
            {
                "action": "update",
                "operation_id": str(uuid4()),
                "revision": "1",
                "asset_tag": "EQA-1",
                "name": "",
                "category": "",
                "serial_number": "",
                "make": "",
                "model_name": "",
            },
        )
        request.cya_user = self.admin
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            patch.object(
                asset_pages.assets,
                "update_equipment_asset",
                side_effect=CommandRefused("INVALID_ASSET_NAME"),
            ),
        ):
            response = self.render_detail(request, record)

        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response, 'id="name" name="name" maxlength="200" required value="">', status_code=400
        )
        self.assertNotContains(
            response,
            'id="name" name="name" maxlength="200" required value="Synthetic asset">',
            status_code=400,
        )

    def test_refused_move_keeps_the_selected_vehicle_and_storage(self):
        record = self.asset_record()
        vehicle_id, location_id = str(uuid4()), str(uuid4())
        request = RequestFactory().post(
            f"/equipment-maintenance/assets/{record.id}/",
            {
                "action": "move",
                "operation_id": str(uuid4()),
                "revision": "1",
                "place_kind": "VEHICLE",
                "vehicle_id": vehicle_id,
                "location_id": location_id,
                "place_name": "",
                "note": "",
            },
        )
        request.cya_user = self.admin
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            patch.object(
                asset_pages.assets,
                "move_equipment_asset",
                side_effect=CommandRefused("INVALID_PLACE"),
            ),
        ):
            response = self.render_detail(
                request,
                record,
                place_options={
                    "storage": [{"id": location_id, "name": "Synthetic storage"}],
                    "vehicles": [{"id": vehicle_id, "label": "Synthetic vehicle"}],
                    "named": [],
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response, '<option value="VEHICLE" selected>Vehicle</option>', status_code=400
        )
        self.assertContains(response, f'<option value="{vehicle_id}" selected>', status_code=400)
        self.assertContains(response, f'<option value="{location_id}" selected>', status_code=400)

    def test_a_move_to_another_kind_of_place_ignores_the_old_places_field(self):
        """A browser sends every place field, and the old place's one is still filled in."""
        modules = {EQUIPMENT_MAINTENANCE}
        self.enterContext(test_agency_modules(modules))
        self.enterContext(test_agency_modules(modules, agency_id=str(self.org.pk)))
        vehicle_id = create_vehicle(
            organization=self.org,
            user=self.admin,
            vin="1HGCM82633A004352",
            display_name="Synthetic unit",
            number="EQA-4",
        )
        asset_id = asset_pages.assets.create_equipment_asset(
            values={"asset_tag": "EQA-MOVE", "name": "Synthetic monitor"}, **self.context()
        ).body["asset_id"]
        fields = {"vehicle_id": "", "location_id": "", "place_name": ""}
        for kind, filled in (
            ("NAMED", {"place_name": "Training room"}),
            ("VEHICLE", {"vehicle_id": vehicle_id}),
            ("NAMED", {"place_name": "Workshop"}),
            ("UNKNOWN", {}),
        ):
            fields.update(filled)
            with self.subTest(kind=kind, fields=fields):
                record = asset_pages.assets.asset_contexts(self.admin, [asset_id])[asset_id]
                request = RequestFactory().post(
                    f"/equipment-maintenance/assets/{asset_id}/",
                    {
                        "action": "move",
                        "operation_id": str(uuid4()),
                        "revision": record.revision,
                        "place_kind": kind,
                        **fields,
                    },
                )
                request.cya_user = self.admin
                self.assertEqual(asset_pages.asset_detail(request, asset_id).status_code, 302)
                record = asset_pages.assets.asset_contexts(self.admin, [asset_id])[asset_id]
                self.assertEqual(record.place_kind, kind)
                self.assertEqual(record.place_name, filled.get("place_name"))
                self.assertEqual(record.place_vehicle_id, filled.get("vehicle_id"))

    def test_retired_asset_shows_only_restore(self):
        record = self.asset_record(status="RETIRED")
        request = RequestFactory().get(f"/equipment-maintenance/assets/{record.id}/")
        request.cya_user = self.admin
        with test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)):
            response = self.render_detail(request, record)

        self.assertContains(response, "Restore asset")
        self.assertNotContains(response, "Save details")
        self.assertNotContains(response, "Save place")
        self.assertNotContains(response, "Add to Inventory")

    def test_closed_asset_edit_and_move_forms_follow_inventory_availability(self):
        for status in ("RETIRED", "WRITTEN_OFF"):
            record = self.asset_record(status=status, in_inventory=True)
            request = RequestFactory().get(f"/equipment-maintenance/assets/{record.id}/")
            request.cya_user = self.admin
            with (
                self.subTest(status=status, inventory=False),
                test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            ):
                response = self.render_detail(request, record, inventory_enabled=False)
            self.assertContains(response, "Save details")
            self.assertContains(response, "Save place")
            self.assertContains(
                response,
                "status, custody, responsibility, assignment and Inventory home will not change",
            )
            if status == "RETIRED":
                self.assertContains(response, "Restore asset")
            else:
                self.assertNotContains(response, "Restore asset")

            with (
                self.subTest(status=status, inventory=True),
                test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            ):
                response = self.render_detail(request, record, inventory_enabled=True)
            self.assertNotContains(response, "Save details")
            self.assertNotContains(response, "Save place")

    def test_closed_equipment_only_asset_stays_immutable_while_inventory_is_on(self):
        for status in ("RETIRED", "WRITTEN_OFF"):
            record = self.asset_record(status=status)
            request = RequestFactory().get(f"/equipment-maintenance/assets/{record.id}/")
            request.cya_user = self.admin
            with (
                self.subTest(status=status),
                test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            ):
                response = self.render_detail(request, record, inventory_enabled=True)
            self.assertContains(response, "cannot be changed here")
            self.assertNotContains(response, "Save details")
            self.assertNotContains(response, "Save place")
            if status == "RETIRED":
                self.assertContains(response, "Restore asset")
            else:
                self.assertNotContains(response, "Restore asset")
