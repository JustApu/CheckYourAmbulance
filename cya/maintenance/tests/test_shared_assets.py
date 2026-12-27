"""Equipment assets use the shared Inventory-owned identity under Equipment permissions (#811)."""

from contextvars import copy_context
from uuid import uuid4

from django.test import RequestFactory
from django.urls import resolve, reverse

from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.maintenance import assets
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.tests.test_grants import GrantCase
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.testing.agency_case import other_agency
from cya.testing.vehicles import create_vehicle, set_vehicle_active


class EquipmentSharedAssetTests(GrantCase):
    def test_equipment_asset_commands_keep_one_place_history(self):
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            created = assets.create_equipment_asset(
                values={
                    "asset_tag": "EQA-SHARED-1",
                    "name": "Synthetic monitor",
                    "category": "Medical equipment",
                    "serial_number": "SN-SHARED-1",
                    "make": "Synthetic",
                    "model_name": "M-1",
                },
                **self.context(),
            )
            asset_id = created.body["asset_id"]
            initial = assets.asset_contexts(self.admin, [asset_id])[asset_id]
            self.assertFalse(initial.in_inventory)
            self.assertEqual(initial.place_kind, "UNKNOWN")

            assets.move_equipment_asset(
                asset_id=asset_id,
                revision=initial.revision,
                place_kind="NAMED",
                place_name="Training room",
                note="Stored after inspection",
                **self.context(),
            )
            place_choices = assets.equipment_place_options(self.admin)
            after_move = assets.asset_contexts(self.admin, [asset_id])[asset_id]
            assets.update_equipment_asset(
                asset_id=asset_id,
                revision=after_move.revision,
                values={"name": "Synthetic monitor, checked"},
                **self.context(),
            )
            current = assets.asset_contexts(self.admin, [asset_id])[asset_id]
            self.assertEqual(current.name, "Synthetic monitor, checked")
            self.assertEqual((current.place_kind, current.place_name), ("NAMED", "Training room"))
            history = assets.place_history(self.admin, asset_id)
            self.assertIn("Training room", place_choices["named"])
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["from_place"]["kind"], "UNKNOWN")
            self.assertEqual(history[0]["to_place"]["label"], "Training room")
            self.assertEqual(history[0]["note"], "Stored after inspection")

            assets.retire_equipment_asset(
                asset_id=asset_id,
                revision=current.revision,
                reason="Replaced",
                **self.context(),
            )
            after_retire = assets.asset_contexts(self.admin, [asset_id])[asset_id]
            assets.restore_equipment_asset(
                asset_id=asset_id,
                revision=after_retire.revision,
                reason="Replacement delayed",
                **self.context(),
            )
            self.assertTrue(assets.asset_contexts(self.admin, [asset_id])[asset_id].active)

    def test_equipment_commands_require_the_manage_equipment_group(self):
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            with self.assertRaises(CommandDenied):
                assets.create_equipment_asset(
                    values={"asset_tag": "EQA-DENIED", "name": "Synthetic asset"},
                    **self.context(self.supervisor),
                )

    def test_create_refuses_invalid_input_and_replays_one_operation(self):
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            with self.assertRaises(CommandRefused) as caught:
                assets.create_equipment_asset(
                    values={"asset_tag": "EQA-BAD", "name": "   "}, **self.context()
                )
            self.assertEqual(caught.exception.reason_code, "INVALID_ASSET_NAME")

            context = self.context()
            first = assets.create_equipment_asset(
                values={"asset_tag": "EQA-REPLAY", "name": "Synthetic asset"}, **context
            )
            again = assets.create_equipment_asset(
                values={"asset_tag": "EQA-REPLAY", "name": "Synthetic asset"}, **context
            )
            same_tag = [
                row
                for row in assets.asset_options(self.admin, active_only=False, limit=500)
                if row.asset_tag == "EQA-REPLAY"
            ]
        self.assertFalse(first.replayed)
        self.assertTrue(again.replayed)
        self.assertEqual(again.body, first.body)
        self.assertEqual(len(same_tag), 1)

    def test_duplicate_serial_in_the_same_make_and_model_needs_confirmation(self):
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            common = {
                "serial_number": "SN-DUPLICATE",
                "make": "Synthetic",
                "model_name": "Model 4",
            }
            assets.create_equipment_asset(
                values={"asset_tag": "EQA-DUP-1", "name": "First", **common},
                **self.context(),
            )
            with self.assertRaises(CommandRefused) as caught:
                assets.create_equipment_asset(
                    values={"asset_tag": "EQA-DUP-2", "name": "Second", **common},
                    **self.context(),
                )
            self.assertEqual(caught.exception.reason_code, "DUPLICATE_SERIAL_CONFIRMATION_REQUIRED")
            confirmed = assets.create_equipment_asset(
                values={"asset_tag": "EQA-DUP-2", "name": "Second", **common},
                confirm_duplicate=True,
                **self.context(),
            )
        self.assertTrue(confirmed.body["asset_id"])

    def test_equipment_only_agency_can_use_shared_vehicle_identity_as_a_place(self):
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            vehicle_id = create_vehicle(
                organization=self.org,
                user=self.admin,
                vin="1HGCM82633A004352",
                display_name="Synthetic unit",
                number="EQA-3",
            )
            created = assets.create_equipment_asset(
                values={"asset_tag": "EQA-VEHICLE-PLACE", "name": "Synthetic asset"},
                **self.context(),
            )
            assets.move_equipment_asset(
                asset_id=created.body["asset_id"],
                revision=1,
                place_kind="VEHICLE",
                vehicle_id=vehicle_id,
                **self.context(),
            )
            placed = assets.asset_contexts(self.admin, [created.body["asset_id"]])[
                created.body["asset_id"]
            ]
            self.assertEqual((placed.place_kind, placed.place_label), ("VEHICLE", "Synthetic unit"))
            set_vehicle_active(
                organization=self.org, user=self.admin, vehicle_id=vehicle_id, active=False
            )
            with self.assertRaises(CommandRefused) as caught:
                assets.move_equipment_asset(
                    asset_id=created.body["asset_id"],
                    revision=placed.revision,
                    place_kind="VEHICLE",
                    vehicle_id=vehicle_id,
                    **self.context(),
                )
        self.assertEqual(caught.exception.reason_code, "VEHICLE_INACTIVE")

    def test_a_move_on_the_page_ignores_the_old_places_field(self):
        """A browser sends every place field, and the old place's one is still filled in."""
        self.enterContext(test_agency_modules({EQUIPMENT_MAINTENANCE}))
        self.enterContext(test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)))
        vehicle_id = create_vehicle(
            organization=self.org,
            user=self.admin,
            vin="1HGCM82633A004352",
            display_name="Synthetic unit",
            number="EQA-4",
        )
        asset_id = assets.create_equipment_asset(
            values={"asset_tag": "EQA-MOVE", "name": "Synthetic monitor"}, **self.context()
        ).body["asset_id"]
        url = reverse("equipment-asset", args=[asset_id])
        page = resolve(url).func
        fields = {"vehicle_id": "", "location_id": str(uuid4()), "place_name": ""}
        for kind, filled in (
            ("NAMED", {"place_name": "Training room"}),
            ("VEHICLE", {"vehicle_id": vehicle_id}),
            ("NAMED", {"place_name": "Workshop"}),
            ("UNKNOWN", {}),
        ):
            fields.update(filled)
            with self.subTest(kind=kind, fields=fields):
                record = assets.asset_contexts(self.admin, [asset_id])[asset_id]
                values = {"action": "move", "operation_id": str(uuid4()), "place_kind": kind}
                request = RequestFactory().post(
                    url, {**values, "revision": record.revision, **fields}
                )
                request.cya_user = self.admin
                self.assertEqual(page(request, asset_id).status_code, 302)
                record = assets.asset_contexts(self.admin, [asset_id])[asset_id]
                self.assertEqual(
                    (record.place_kind, record.place_name, record.place_vehicle_id),
                    (kind, filled.get("place_name"), filled.get("vehicle_id")),
                )

    def test_concurrent_edits_at_one_revision_have_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor

        from django.db import connections

        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            created = assets.create_equipment_asset(
                values={"asset_tag": "EQA-RACE", "name": "Original"}, **self.context()
            )
            start = assets.asset_contexts(self.admin, [created.body["asset_id"]])[
                created.body["asset_id"]
            ]
            contexts = [self.context(), self.context()]

            def update(choice):
                name, context = choice
                try:
                    with test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)):
                        return assets.update_equipment_asset(
                            asset_id=start.id,
                            revision=start.revision,
                            values={"name": name},
                            **context,
                        )
                except CommandRefused as error:
                    return error.reason_code
                finally:
                    connections.close_all()

            choices = [("First edit", contexts[0]), ("Second edit", contexts[1])]
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(copy_context().run, update, choice) for choice in choices]
                results = [future.result() for future in futures]
        self.assertEqual(sum(not isinstance(result, str) for result in results), 1)
        self.assertIn("STALE_REVISION", results)

    def test_equipment_asset_command_refuses_when_module_is_off(self):
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            created = assets.create_equipment_asset(
                values={"asset_tag": "EQA-OFF", "name": "Synthetic asset"}, **self.context()
            )
            asset_id = created.body["asset_id"]
            assets.move_equipment_asset(
                asset_id=asset_id,
                revision=1,
                place_kind="NAMED",
                place_name="Room 1",
                **self.context(),
            )
            history = assets.place_history(self.admin, asset_id)
            self.assertTrue(history)
        with (
            test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({VEHICLE_MAINTENANCE}),
        ):
            calls = (
                (
                    assets.create_equipment_asset,
                    {"values": {"asset_tag": "EQA-OFF-2", "name": "Another asset"}},
                ),
                (
                    assets.update_equipment_asset,
                    {"asset_id": asset_id, "revision": 2, "values": {"name": "Changed"}},
                ),
                (
                    assets.move_equipment_asset,
                    {
                        "asset_id": asset_id,
                        "revision": 2,
                        "place_kind": "NAMED",
                        "place_name": "Room 2",
                    },
                ),
                (
                    assets.retire_equipment_asset,
                    {"asset_id": asset_id, "revision": 2, "reason": "Test"},
                ),
                (
                    assets.restore_equipment_asset,
                    {"asset_id": asset_id, "revision": 2, "reason": "Test"},
                ),
                (
                    assets.add_asset_to_inventory,
                    {
                        "asset_id": asset_id,
                        "revision": 2,
                        "item_id": str(uuid4()),
                        "home_location_id": str(uuid4()),
                    },
                ),
            )
            receipts = CommandReceipt.objects.count()
            for command, values in calls:
                denied = AuditEvent.objects.filter(outcome="DENIED").count()
                with self.subTest(command=command.__name__), self.assertRaises(CommandDenied):
                    command(**values, **self.context())
                self.assertEqual(AuditEvent.objects.filter(outcome="DENIED").count(), denied + 1)
            self.assertEqual(CommandReceipt.objects.count(), receipts)
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            rows = [
                row
                for row in assets.asset_options(self.admin, active_only=False, limit=500)
                if row.asset_tag == "EQA-OFF"
            ]
            self.assertEqual(len(rows), 1)
            current = assets.asset_contexts(self.admin, [asset_id])[asset_id]
            self.assertEqual((current.name, current.revision), ("Synthetic asset", 2))
            self.assertEqual(len(assets.place_history(self.admin, asset_id)), len(history))

    def test_asset_identity_and_commands_are_scoped_to_the_agency(self):
        other, other_admin = other_agency()
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(other.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            bootstrap_maintenance_access(str(other.pk), EQUIPMENT_MAINTENANCE)
            created = assets.create_equipment_asset(
                values={"asset_tag": "EQA-TENANT", "name": "Synthetic asset"},
                **self.context(),
            )
            self.assertEqual(assets.asset_contexts(other_admin, [created.body["asset_id"]]), {})
            with self.assertRaises(CommandRefused) as caught:
                assets.move_equipment_asset(
                    asset_id=created.body["asset_id"],
                    revision=1,
                    place_kind="NAMED",
                    place_name="Other agency room",
                    organization_id=str(other.pk),
                    actor_id=str(other_admin.pk),
                    operation_id=str(uuid4()),
                    correlation_id=str(uuid4()),
                    request_attempt_id=str(uuid4()),
                )
        self.assertEqual(caught.exception.reason_code, "ASSET_NOT_FOUND")
