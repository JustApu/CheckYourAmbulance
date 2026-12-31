"""Accountable property: assets, separate place/custody/responsibility, attachment, status,
outstanding value and history (SPEC 10.13 PROP-1 to PROP-3, CST-3 to CST-5, STO-2; issue #611)."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import F
from django.http import Http404
from django.test import RequestFactory, tag

from cya.accounts.fields import new_id
from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent, CommandReceipt
from cya.core.row_budget import RowBudget, TooManyRows
from cya.inventory import catalog, conditions, facade, incidents, ledger, navigation, recipients
from cya.inventory import property as assets
from cya.inventory.commands import create_location, retire_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import (
    CatalogItem,
    PropertyAsset,
    PropertyAssetEvent,
    PropertyCondition,
    StorageLocation,
)
from cya.inventory.property_views import property_detail, property_list
from cya.inventory.tests.test_catalog import GLOVES, CatalogCase
from cya.maintenance import assets as equipment_assets
from cya.maintenance.access import current_grants
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.check_policy import check_access
from cya.maintenance.grants import set_role_groups
from cya.routing.modules import EQUIPMENT_MAINTENANCE, INVENTORY, test_agency_modules
from cya.testing.installed import requires_module
from cya.testing.pages import page_text
from cya.testing.property import record_asset
from cya.testing.transfers import dispatch_two_stage_transfer
from cya.testing.vehicles import create_vehicle as record_vehicle
from cya.testing.vehicles import set_vehicle_active as set_vehicle_activity

MONITOR = {
    **GLOVES,
    "internal_id": "MON-1",
    "name": "Synthetic cardiac monitor",
    "tracking_mode": "INDIVIDUAL",
    "lot_policy": "NOT_TRACKED",
    "expiry_policy": "NOT_TRACKED",
}
ASSET = {"asset_tag": "A-100", "serial_number": "SN-100", "make": "Synthetic", "model_name": "M1"}


class PropertyCase(CatalogCase):
    def setUp(self):
        super().setUp()
        self.item_id = self.create_item(**MONITOR)
        self.station = self.location("Synthetic station 1")
        self.other_station = self.location("Synthetic station 2")
        self.person = self.recipient("Synthetic Medic")
        self.unit = self.recipient("Synthetic Unit", kind="ORGANIZATION")
        conditions.ensure_default_conditions(self.org.pk)
        self.good = str(PropertyCondition.objects.get(organization=self.org, seed_key="GOOD").pk)

    def location(self, name, kind="ORDINARY"):
        return self.invoke(create_location, name=name, kind=kind).body["location_id"]

    def recipient(self, name, kind="PERSON"):
        return self.invoke(
            recipients.create_recipient,
            values={"name": name, "kind": kind, "external": kind == "ORGANIZATION"},
        ).body["recipient_id"]

    def allow(self, permission, location_id=None, role="SUPERVISOR"):
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role=role,
                permission=permission,
                location_id=location_id,
                effect="ALLOW",
                **self.context(self.admin),
            )

    def add(self, actor=None, home=None, **overrides):
        values = {**ASSET, **overrides.pop("values", {})}
        kwargs = {"item_id": self.item_id, "home_location_id": home or self.station}
        kwargs.update(overrides)
        return self.invoke(assets.create_asset, actor, values=values, **kwargs).body["asset_id"]

    def row(self, asset_id):
        return PropertyAsset.objects.get(pk=asset_id)

    def receipt_for(self, asset_id, command_type="PROPERTY_ASSET_MOVE", **response):
        """A synthetic receipt of ``command_type`` naming the asset, as a direct write would
        forge one."""
        # Audit writes need an explicit transaction.
        with transaction.atomic():
            return append_receipt(
                organization=self.org,
                operation_id=new_id(),
                actor_user=self.admin,
                command_type=command_type,
                request_digest="0" * 64,
                response_status=200,
                response_body={"asset_id": str(asset_id), **response},
                correlation_id=new_id(),
            ).pk

    def change(self, command, asset_id, actor=None, **kwargs):
        revision = kwargs.pop("revision", None) or self.row(asset_id).revision
        return self.invoke(command, actor, asset_id=asset_id, revision=revision, **kwargs)

    def refused(self, command, asset_id, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.change(command, asset_id, actor, **kwargs)
        return raised.exception.reason_code

    def events(self, asset_id):
        return list(
            PropertyAssetEvent.objects.filter(asset_id=asset_id)
            .order_by("sequence")
            .values_list("event_type", flat=True)
        )


class PropertyCommandTests(PropertyCase):
    def test_add_to_inventory_keeps_shared_place_and_records_no_move(self):
        from cya.inventory.property import add_to_inventory

        equipment_asset = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-ADD-1",
            name="Synthetic pump",
            category="Medical equipment",
            item=None,
            home_location=None,
            location=None,
            place_kind="NAMED",
            place_name="Training room",
        )
        result = self.change(
            add_to_inventory,
            str(equipment_asset.pk),
            item_id=self.item_id,
            home_location_id=self.station,
            condition_id=self.good,
        )
        row = self.row(str(equipment_asset.pk))
        self.assertEqual(
            (str(row.item_id), str(row.home_location_id)), (self.item_id, self.station)
        )
        self.assertEqual(
            (row.place_kind, row.place_name, row.location_id), ("NAMED", "Training room", None)
        )
        self.assertEqual(
            list(PropertyAssetEvent.objects.filter(asset=row).values_list("event_type", flat=True)),
            ["CREATED", "ADDED_TO_INVENTORY"],
        )
        self.assertEqual(result.body["asset_id"], str(equipment_asset.pk))
        self.assertEqual(
            self.refused(
                add_to_inventory,
                str(equipment_asset.pk),
                item_id=self.item_id,
                home_location_id=self.station,
                condition_id=self.good,
            ),
            "ALREADY_IN_INVENTORY",
        )

    def test_an_asset_keeps_its_identity_and_complete_history(self):
        asset_id = self.add(
            values={"barcode": "ASSET-BC-1", "acquired_on": "2026-01-02"},
            location_id=self.other_station,
            condition_id=self.good,
            acquisition_cost="1250.50",
        )
        row = self.row(asset_id)
        self.assertEqual(
            (row.asset_tag, row.serial_number, row.make, row.model_name, row.barcode),
            ("A-100", "SN-100", "Synthetic", "M1", "ASSET-BC-1"),
        )
        self.assertEqual(
            (row.status, row.revision, str(row.condition_id)), ("IN_SERVICE", 1, self.good)
        )
        self.assertEqual(str(row.home_location_id), self.station)
        self.assertEqual(str(row.location_id), self.other_station)
        self.assertEqual(row.acquisition_cost, Decimal("1250.5000"))
        event = PropertyAssetEvent.objects.get(asset_id=asset_id)
        self.assertEqual((event.event_type, event.sequence), ("CREATED", 1))
        self.assertEqual(event.snapshot["asset_tag"], "A-100")
        self.assertEqual(event.snapshot["acquired_on"], "2026-01-02")
        self.assertNotIn("acquisition_cost", event.snapshot)
        audit = AuditEvent.objects.get(action="PROPERTY_ASSET_CREATE", outcome="SUCCEEDED")
        self.assertEqual((audit.target_type, str(audit.target_id)), ("PROPERTY_ASSET", asset_id))
        self.assertNotIn("1250", page_text(audit.new_snapshot))

        self.change(assets.update_asset, asset_id, values={**ASSET, "serial_number": "SN-101"})
        self.assertEqual(self.row(asset_id).serial_number, "SN-101")
        self.assertEqual(self.row(asset_id).revision, 2)
        self.assertEqual(self.events(asset_id), ["CREATED", "UPDATED"])
        latest = PropertyAssetEvent.objects.get(asset_id=asset_id, sequence=2)
        self.assertEqual(
            (latest.snapshot["serial_number"], latest.snapshot["revision"]), ("SN-101", 2)
        )

    def test_asset_update_can_clear_its_barcode_and_acquisition_date(self):
        asset_id = self.add(values={"barcode": "ASSET-TO-CLEAR", "acquired_on": "2026-01-02"})

        self.change(
            assets.update_asset,
            asset_id,
            values={**ASSET, "barcode": None, "acquired_on": None},
        )

        row = self.row(asset_id)
        self.assertIsNone(row.barcode)
        self.assertIsNone(row.acquired_on)
        event = PropertyAssetEvent.objects.get(asset_id=asset_id, sequence=2)
        self.assertIsNone(event.snapshot["barcode"])
        self.assertIsNone(event.snapshot["acquired_on"])

    def test_location_custody_and_responsibility_change_separately(self):
        asset_id = self.add()
        self.change(assets.move_asset, asset_id, location_id=self.other_station)
        self.change(assets.set_custodian, asset_id, recipient_id=self.person)
        self.change(assets.set_responsible, asset_id, recipient_id=self.unit)
        row = self.row(asset_id)
        self.assertEqual(str(row.location_id), self.other_station)
        self.assertEqual(str(row.custodian_id), self.person)
        self.assertEqual(str(row.responsible_id), self.unit)
        self.assertEqual(str(row.home_location_id), self.station)
        self.change(assets.set_custodian, asset_id, recipient_id=None)
        row = self.row(asset_id)
        self.assertIsNone(row.custodian_id)
        self.assertEqual(str(row.responsible_id), self.unit, "responsibility stays")
        self.assertEqual(str(row.location_id), self.other_station, "the place stays")
        self.change(assets.move_asset, asset_id, location_id=None)
        self.assertEqual(
            self.events(asset_id),
            [
                "CREATED",
                "MOVED",
                "CUSTODY_CHANGED",
                "RESPONSIBILITY_CHANGED",
                "CUSTODY_CHANGED",
                "MOVED",
            ],
        )
        last = PropertyAssetEvent.objects.get(asset_id=asset_id, sequence=6)
        self.assertEqual((last.location_id, str(last.responsible_id)), (None, self.unit))

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_inventory_place_uses_property_access_at_the_home(self):
        self.allow("property", self.station)
        asset_id = self.add(location_id=self.station)
        self.change(assets.move_asset, asset_id, location_id=self.other_station)
        with test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)):
            history = facade.asset_place_history(self.supervisor, asset_id)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["from_place"]["label"], "Synthetic station 1")
        self.assertEqual(history[0]["to_place"]["label"], "Synthetic station 2")

    def test_named_and_unknown_places_are_recorded_in_the_same_history(self):
        asset_id = self.add()
        self.change(assets.move_asset, asset_id, place_kind="NAMED", place_name="  Training room  ")
        row = self.row(asset_id)
        self.assertEqual(
            (row.place_kind, row.place_name, row.location_id),
            ("NAMED", "Training room", None),
        )
        self.change(assets.move_asset, asset_id, place_kind="UNKNOWN")
        events = list(PropertyAssetEvent.objects.filter(asset_id=asset_id).order_by("sequence"))
        self.assertEqual([event.event_type for event in events], ["CREATED", "MOVED", "MOVED"])
        self.assertEqual((events[1].place_kind, events[1].place_name), ("NAMED", "Training room"))
        self.assertEqual((events[2].place_kind, events[2].place_name), ("UNKNOWN", None))
        self.assertEqual(
            self.refused(assets.move_asset, asset_id, place_kind="NAMED", place_name=" \t "),
            "INVALID_ASSET_PLACE",
        )

    @requires_module("vehicle_checks")
    def test_vehicle_place_is_same_agency_and_active(self):
        asset_id = self.add()
        vehicle_id = record_vehicle(
            organization=self.org,
            user=self.admin,
            vin="1HGCM82633A004352",
            display_name="Synthetic unit",
        )
        self.change(assets.move_asset, asset_id, place_kind="VEHICLE", vehicle_id=vehicle_id)
        self.assertEqual(self.row(asset_id).place_kind, "VEHICLE")
        self.assertEqual(str(self.row(asset_id).place_vehicle_id), vehicle_id)
        set_vehicle_activity(
            organization=self.org, user=self.admin, vehicle_id=vehicle_id, active=False
        )
        self.assertEqual(
            self.refused(
                assets.move_asset,
                asset_id,
                place_kind="VEHICLE",
                vehicle_id=vehicle_id,
            ),
            "VEHICLE_INACTIVE",
        )

    def test_invalid_input_is_refused_with_a_reason(self):
        cases = {
            "INVALID_ASSET_ASSET_TAG": {"values": {"asset_tag": "  "}},
            "INVALID_ASSET_SERIAL_NUMBER": {"values": {"serial_number": "x" * 101}},
            "INVALID_ASSET_BARCODE": {"values": {"barcode": "has space"}},
            "BARCODE_RESERVED": {"values": {"barcode": "CYAABCDEFGH"}},
            "INVALID_ASSET_ACQUIRED_ON": {"values": {"acquired_on": "2026-02-30"}},
            "ACQUIRED_IN_FUTURE": {"values": {"acquired_on": "2999-01-01"}},
            "INVALID_ASSET": {"values": {"unknown": "x"}},
            "INVALID_COST": {"acquisition_cost": "-1"},
            "HOME_LOCATION_INVALID": {"home_location_id": str(uuid4())},
            "LOCATION_INVALID": {"location_id": str(uuid4())},
            "ITEM_NOT_FOUND": {"item_id": str(uuid4())},
            "ITEM_NOT_INDIVIDUAL": {"item_id": self.create_item()},
        }
        for code, overrides in cases.items():
            with self.subTest(code=code):
                values = {**ASSET, **overrides.pop("values", {})}
                kwargs = {
                    "item_id": self.item_id,
                    "home_location_id": self.station,
                    **overrides,
                }
                self.assertEqual(self.refusal(assets.create_asset, values=values, **kwargs), code)
        in_transit = dispatch_two_stage_transfer(
            organization=self.org, context=self.context
        ).transit_location
        self.assertEqual(
            self.refusal(
                assets.create_asset,
                item_id=self.item_id,
                home_location_id=str(in_transit.pk),
                values=ASSET,
            ),
            "HOME_LOCATION_INVALID",
        )
        self.assertFalse(PropertyAsset.objects.exists())

    def test_asset_ids_and_barcodes_name_one_record(self):
        first = self.add(values={"barcode": "00012345600012"})
        self.assertEqual(
            self.refusal(
                assets.create_asset,
                item_id=self.item_id,
                home_location_id=self.station,
                values={**ASSET, "barcode": None},
            ),
            "ASSET_TAG_EXISTS",
        )
        # The same GTIN in another form, on another asset or a catalog item.
        self.assertEqual(
            self.refusal(
                assets.create_asset,
                item_id=self.item_id,
                home_location_id=self.station,
                values={**ASSET, "asset_tag": "A-101", "barcode": "012345600012"},
            ),
            "BARCODE_ASSIGNED",
        )
        gloves = self.create_item()
        self.assertEqual(
            self.refusal(catalog.add_barcode, item_id=gloves, code="012345600012"),
            "BARCODE_ASSIGNED",
        )
        self.invoke(catalog.add_barcode, item_id=gloves, code="GLOVE-CODE")
        self.assertEqual(
            self.refused(assets.update_asset, first, values={**ASSET, "barcode": "GLOVE-CODE"}),
            "BARCODE_ASSIGNED",
        )

    def test_the_tracking_mode_is_fixed_once_an_asset_exists(self):
        self.add()
        item = CatalogItem.objects.get(pk=self.item_id)
        self.assertEqual(
            self.refusal(
                catalog.update_item,
                item_id=self.item_id,
                revision=item.revision,
                values={**MONITOR, "tracking_mode": "RETURNABLE"},
            ),
            "ITEM_HAS_POSTED_TRANSACTIONS",
        )
        self.assertEqual(
            self.refusal(
                catalog.create_variant,
                item_id=self.item_id,
                values={"internal_id": "MON-1-B", "attributes": {"Size": "B"}},
            ),
            "ITEM_HAS_POSTED_TRANSACTIONS",
        )

    def test_an_individually_tracked_item_is_never_ledger_stock(self):
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(
                ledger.post_transaction,
                transaction_type="RECEIPT",
                lines=[{"item_id": self.item_id, "location_id": self.station, "quantity": 1}],
            )
        self.assertEqual(raised.exception.reason_code, "ITEM_IS_ASSET")

    def test_an_item_with_variants_needs_one(self):
        item_id = self.create_item(**{**MONITOR, "internal_id": "MON-2"})
        variant = self.add_variant(item_id, "MON-2-A", {"Model": "A"})
        self.assertEqual(
            self.refusal(
                assets.create_asset,
                item_id=item_id,
                home_location_id=self.station,
                values=ASSET,
            ),
            "VARIANT_REQUIRED",
        )
        asset_id = self.add(item_id=item_id, variant_id=variant)
        self.assertEqual(str(self.row(asset_id).variant_id), variant)

    def test_attaching_an_asset_never_makes_it_part_of_itself(self):
        a = self.add()
        b = self.add(values={"asset_tag": "B-1"})
        c = self.add(values={"asset_tag": "C-1"})
        self.change(assets.attach_asset, b, parent_id=a)
        self.change(assets.attach_asset, c, parent_id=b)
        self.assertEqual(self.refused(assets.attach_asset, a, parent_id=c), "ASSET_CYCLE")
        self.assertEqual(self.refused(assets.attach_asset, a, parent_id=a), "ASSET_CYCLE")
        # The database refuses it too.
        with self.assertRaisesRegex(DatabaseError, "contain itself"):
            PropertyAsset.objects.filter(pk=a).update(parent_id=c, revision=F("revision") + 1)
        self.assertIsNone(self.row(a).parent_id)
        self.change(assets.attach_asset, c, parent_id=None)
        self.assertEqual(self.events(c), ["CREATED", "ATTACHED", "DETACHED"])
        self.change(assets.attach_asset, a, parent_id=c)
        self.assertEqual(str(self.row(a).parent_id), c)

    def test_moving_an_attached_asset_to_another_parent_records_an_attachment(self):
        a = self.add()
        b = self.add(values={"asset_tag": "B-1"})
        c = self.add(values={"asset_tag": "C-1"})
        self.change(assets.attach_asset, a, parent_id=b)
        self.change(assets.attach_asset, a, parent_id=c)
        self.assertEqual(self.events(a), ["CREATED", "ATTACHED", "ATTACHED"])
        self.assertEqual(str(self.row(a).parent_id), c)
        moved = PropertyAssetEvent.objects.get(asset_id=a, sequence=3)
        self.assertEqual(str(moved.parent_id), c)
        self.assertEqual(moved.snapshot["revision"], self.row(a).revision)

    def test_permanent_issue_is_an_assignment_and_is_not_outstanding(self):
        from cya.inventory import assignment as assignments

        asset_id = self.add(acquisition_cost="100")
        self.add(values={"asset_tag": "A-2"}, acquisition_cost="40")
        self.add(values={"asset_tag": "A-3"})
        # PROP-6 (#613): the status command neither sets nor clears a permanent issue.
        self.assertEqual(
            self.refused(
                assets.set_status, asset_id, status="PERMANENTLY_ISSUED", reason="Synthetic"
            ),
            "PERMANENT_ISSUE_VIA_ASSIGNMENT",
        )
        total = assets.outstanding(self.admin)
        self.assertEqual((total.count, total.known, total.unknown_count), (3, Decimal("140"), 1))
        self.assertFalse(total.complete)

        assignment_id = self.change(
            assignments.assign,
            asset_id,
            assignee_kind="RECIPIENT",
            assignee_id=self.person,
            kind="PERMANENT",
        ).body["assignment_id"]
        total = assets.outstanding(self.admin)
        self.assertEqual((total.count, total.known, total.unknown_count), (2, Decimal("40"), 1))
        event = PropertyAssetEvent.objects.get(asset_id=asset_id, event_type="STATUS_CHANGED")
        self.assertEqual(
            (event.status, event.reason), ("PERMANENTLY_ISSUED", assignments.PERMANENT_ISSUE_TEXT)
        )
        self.assertEqual(event.acquisition_cost, Decimal("100"), "its cost stays in its history")
        self.assertEqual(
            self.refused(assets.set_custodian, asset_id, recipient_id=None), "CUSTODIAN_REQUIRED"
        )
        self.assertEqual(
            self.refused(assets.set_status, asset_id, status="IN_SERVICE", reason="Synthetic"),
            "PERMANENT_ISSUE_VIA_ASSIGNMENT",
        )
        self.invoke(assignments.return_assignment, assignment_id=assignment_id, revision=1)
        self.assertEqual(self.row(asset_id).status, "IN_SERVICE")
        self.assertEqual(assets.outstanding(self.admin).count, 3)

    def test_retiring_belongs_to_property_incidents(self):
        asset_id = self.add()
        for status in ("RETIRED", "WRITTEN_OFF", "LOST"):
            with self.subTest(status=status):
                self.assertEqual(
                    self.refused(assets.set_status, asset_id, status=status, reason="x"),
                    "STATUS_NOT_AVAILABLE",
                )
        # A closed asset (retired by resolving an incident, #617) changes only its home and cost.
        incident_id = self.invoke(
            incidents.report_incident, asset_id=asset_id, kind="DAMAGE", description="Synthetic"
        ).body["incident_id"]
        self.invoke(
            incidents.resolve_incident,
            incident_id=incident_id,
            revision=1,
            outcome="RETIRED",
            reason="Synthetic",
        )
        self.assertEqual(self.row(asset_id).status, "RETIRED")
        self.assertEqual(
            self.refused(assets.move_asset, asset_id, location_id=self.other_station),
            "ASSET_CLOSED",
        )
        other = self.add(values={"asset_tag": "B-1"})
        self.assertEqual(
            self.refused(assets.attach_asset, other, parent_id=asset_id), "PARENT_CLOSED"
        )
        self.change(assets.rehome_asset, asset_id, home_location_id=self.other_station)
        self.assertEqual(assets.outstanding(self.admin).count, 1)

    def test_a_new_custodian_must_be_an_active_recipient(self):
        asset_id = self.add()
        self.change(assets.set_custodian, asset_id, recipient_id=self.person)
        self.invoke(
            recipients.set_recipient_active, recipient_id=self.person, revision=1, active=False
        )
        self.assertEqual(str(self.row(asset_id).custodian_id), self.person, "they keep it")
        self.assertEqual(
            self.refused(assets.set_responsible, asset_id, recipient_id=self.person),
            "RECIPIENT_INACTIVE",
        )
        self.assertEqual(
            self.refused(assets.set_responsible, asset_id, recipient_id=str(uuid4())),
            "RECIPIENT_NOT_FOUND",
        )
        # A new permanent issue is to a recipient who is still active (PROP-6, #613).
        from cya.inventory import assignment as assignments

        self.assertEqual(
            self.refused(
                assignments.assign,
                asset_id,
                assignee_kind="RECIPIENT",
                assignee_id=self.person,
                kind="PERMANENT",
            ),
            "RECIPIENT_INACTIVE",
        )

    def test_stale_revisions_and_empty_changes_are_refused(self):
        asset_id = self.add()
        self.change(assets.move_asset, asset_id, location_id=self.other_station)
        self.assertEqual(
            self.refused(assets.move_asset, asset_id, revision=1, location_id=None),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refused(assets.move_asset, asset_id, location_id=self.other_station),
            "NO_CHANGE",
        )
        self.assertEqual(self.refused(assets.update_asset, asset_id, values=ASSET), "NO_CHANGE")

    def test_a_location_with_property_cannot_be_retired(self):
        asset_id = self.add()
        for location in (self.station, self.other_station):
            if location == self.other_station:
                self.change(assets.move_asset, asset_id, location_id=location)
            with self.subTest(location=location):
                self.assertEqual(
                    self.refusal(retire_location, location_id=location), "LOCATION_HAS_PROPERTY"
                )

    def test_another_agencys_asset_is_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign_item = CatalogItem.objects.create(organization=other, **MONITOR)
        foreign_home = StorageLocation.objects.create(organization=other, name="Foreign")
        foreign = record_asset(
            organization=other,
            user=User.objects.create(
                organization=other, email="foreign@example.org", display_name="Synthetic"
            ),
            asset_tag="F-1",
            item=foreign_item,
            home_location=foreign_home,
        )
        self.assertEqual(
            self.refused(assets.move_asset, str(foreign.pk), revision=1, location_id=None),
            "ASSET_NOT_FOUND",
        )
        asset_id = self.add()
        self.assertEqual(
            self.refused(assets.attach_asset, asset_id, parent_id=str(foreign.pk)),
            "ASSET_NOT_FOUND",
        )
        self.assertEqual(
            self.refusal(
                assets.create_asset,
                item_id=str(foreign_item.pk),
                home_location_id=self.station,
                values={**ASSET, "asset_tag": "X-1"},
            ),
            "ITEM_NOT_FOUND",
        )
        # The tenant references hold in the database too.
        with self.assertRaises(DatabaseError):
            PropertyAsset.objects.filter(pk=asset_id).update(
                home_location_id=foreign_home.pk, revision=F("revision") + 1
            )

    def history(self, asset_id):
        """The asset row and its events, to show a refused write changed neither."""
        return (
            PropertyAsset.objects.filter(pk=asset_id).values().get(),
            list(
                PropertyAssetEvent.objects.filter(asset_id=asset_id)
                .order_by("sequence")
                .values_list("sequence", "event_type", "snapshot")
            ),
        )

    def test_the_database_binds_each_event_to_its_command_and_asset(self):
        kept = {"barcode": "ASSET-BC-3", "acquired_on": "2026-01-02"}
        a = self.add(values=kept)
        b = self.add(values={"asset_tag": "B-1"})
        self.change(assets.update_asset, a, values={**ASSET, **kept, "serial_number": "SN-2"})
        updated = PropertyAssetEvent.objects.get(asset_id=a, sequence=2)
        b_created = PropertyAssetEvent.objects.get(asset_id=b, sequence=1)
        # What the next event on ``a`` must record: the row at revision 3.
        following = {**updated.snapshot, "revision": 3}

        def forge(template, command_type=None, **changes):
            fields = {
                field.attname: getattr(template, field.attname)
                for field in PropertyAssetEvent._meta.concrete_fields
                if field.attname != "id"
            }
            if command_type:
                receipt = CommandReceipt.objects.get(
                    pk=self.receipt_for(template.asset_id, command_type)
                )
                fields.update(command_id=receipt.pk, recorded_at=receipt.recorded_at)
            PropertyAssetEvent.objects.create(**{**fields, **changes})

        # Each event is the row at its next revision, its identity unchanged: no other revision,
        # type, item, missing or extra key.
        for snapshot in (
            {**following, "revision": 2},
            {**following, "revision": 4},
            {**following, "revision": "3"},
            {**following, "item_id": str(uuid4())},
            {**following, "serial_number": 100},
            {**following, "cost": "1"},
            {k: v for k, v in following.items() if k != "barcode"},
        ):
            with self.subTest(snapshot=snapshot):
                with self.assertRaisesRegex(DatabaseError, "does not match the asset"):
                    forge(updated, "PROPERTY_ASSET_UPDATE", sequence=3, snapshot=snapshot)
        # A kind of change changes only its own part of the asset.
        for event_type, command_type, changes in (
            ("MOVED", "PROPERTY_ASSET_MOVE", {"snapshot": {**following, "asset_tag": "X"}}),
            ("MOVED", "PROPERTY_ASSET_MOVE", {"custodian_id": self.person}),
            ("MOVED", "PROPERTY_ASSET_MOVE", {"acquisition_cost": Decimal("1")}),
            ("UPDATED", "PROPERTY_ASSET_UPDATE", {"status": "OUT_OF_SERVICE"}),
            ("STATUS_CHANGED", "PROPERTY_ASSET_STATUS", {"location_id": self.other_station}),
        ):
            with self.subTest(event_type=event_type, changes=changes):
                with self.assertRaisesRegex(DatabaseError, "does not match the asset"):
                    forge(
                        updated,
                        command_type,
                        event_type=event_type,
                        sequence=3,
                        **{"snapshot": following, **changes},
                    )
        # A command on one asset cannot write another asset's history.
        with self.assertRaisesRegex(DatabaseError, "attribution mismatch"):
            forge(
                b_created,
                event_type="UPDATED",
                sequence=2,
                command_id=updated.command_id,
                actor_user_id=updated.actor_user_id,
                recorded_at=updated.recorded_at,
            )
        # One command writes one event of each kind (an assignment may add a second kind, #613).
        with self.assertRaises(DatabaseError):
            forge(updated, sequence=3, snapshot=following)
        self.assertEqual(self.events(a), ["CREATED", "UPDATED"])
        self.assertEqual(self.events(b), ["CREATED"])

        # An event the row never took blocks the next event, and the row can change only to it.
        forge(
            updated,
            "PROPERTY_ASSET_UPDATE",
            sequence=3,
            snapshot={**following, "serial_number": "SN-3"},
        )
        with self.assertRaisesRegex(DatabaseError, "event it never took"):
            forge(
                updated,
                "PROPERTY_ASSET_UPDATE",
                sequence=4,
                snapshot={**following, "serial_number": "SN-4", "revision": 4},
            )
        with self.assertRaisesRegex(DatabaseError, "needs its event"):
            PropertyAsset.objects.filter(pk=a).update(
                serial_number="SN-4", revision=F("revision") + 1
            )
        PropertyAsset.objects.filter(pk=a).update(serial_number="SN-3", revision=F("revision") + 1)
        self.assertEqual(assets.snapshot(self.row(a)), {**following, "serial_number": "SN-3"})

    def test_an_attachment_event_says_which_way_it_went(self):
        a = self.add()
        b = self.add(values={"asset_tag": "B-1"})
        c = self.add(values={"asset_tag": "C-1"})
        self.change(assets.attach_asset, a, parent_id=b)
        before = {asset: self.history(asset) for asset in (a, c)}

        def forge(asset_id, event_type, parent_id, named=None):
            """An attachment event whose receipt names ``named`` as the parent (by default the
            event's own parent, so only the direction is wrong)."""
            latest = (
                PropertyAssetEvent.objects.filter(asset_id=asset_id).order_by("-sequence").first()
            )
            receipt = CommandReceipt.objects.get(
                pk=self.receipt_for(
                    asset_id,
                    "PROPERTY_ASSET_ATTACH",
                    parent_id=parent_id if named is None else named,
                )
            )
            fields = {
                field.attname: getattr(latest, field.attname)
                for field in PropertyAssetEvent._meta.concrete_fields
                if field.attname != "id"
            }
            fields.update(
                command_id=receipt.pk,
                recorded_at=receipt.recorded_at,
                sequence=latest.sequence + 1,
                event_type=event_type,
                parent_id=parent_id,
                snapshot={**latest.snapshot, "revision": latest.snapshot["revision"] + 1},
            )
            PropertyAssetEvent.objects.create(**fields)

        for asset_id, event_type, parent_id, named in (
            # Labelled as a detachment, but it attaches (the review's case) or moves the asset.
            (c, "DETACHED", a, None),
            (a, "DETACHED", c, None),
            # Labelled as an attachment, but it detaches or changes nothing.
            (a, "ATTACHED", None, None),
            (a, "ATTACHED", b, None),
            (c, "ATTACHED", None, None),
            # A detachment of an asset that is not attached.
            (c, "DETACHED", None, None),
            # The right direction, but not the parent its command names.
            (c, "ATTACHED", a, b),
            (a, "DETACHED", None, c),
        ):
            with self.subTest(asset=asset_id, event_type=event_type, parent=parent_id):
                with self.assertRaisesRegex(DatabaseError, "does not match the asset"):
                    forge(asset_id, event_type, parent_id, named)
        self.assertEqual({asset: self.history(asset) for asset in (a, c)}, before)
        # The same forgeries with the direction and the parent right are accepted, so each refusal
        # above is the direction or the parent: moving an attached asset to another parent, and
        # attaching an unattached one. Each asset can then take its event.
        forge(a, "ATTACHED", c)
        forge(c, "ATTACHED", b)
        for asset_id, parent_id in ((a, c), (c, b)):
            PropertyAsset.objects.filter(pk=asset_id).update(
                parent_id=parent_id, revision=F("revision") + 1
            )
        self.assertEqual(self.events(a), ["CREATED", "ATTACHED", "ATTACHED"])
        self.assertEqual(self.events(c), ["CREATED", "ATTACHED"])
        self.assertEqual(str(self.row(a).parent_id), c)
        self.assertEqual(str(self.row(c).parent_id), b)

    def test_a_direct_write_cannot_change_an_asset_without_its_event(self):
        asset_id = self.add(acquisition_cost="100")
        other = self.add(values={"asset_tag": "B-1"})
        before = self.history(asset_id)
        for field, value in {
            "asset_tag": "RAW-1",
            "serial_number": "RAW",
            "make": "RAW",
            "model_name": "RAW",
            "barcode": "RAW-BC",
            "acquired_on": "2026-01-05",
            "condition_id": self.good,
            "status": "OUT_OF_SERVICE",
            "home_location_id": self.other_station,
            "location_id": self.other_station,
            "custodian_id": self.person,
            "responsible_id": self.unit,
            "parent_id": other,
            "acquisition_cost": Decimal("5"),
        }.items():
            for message, revision in (
                ("revision mismatch", {}),
                ("needs its event", {"revision": F("revision") + 1}),
            ):
                with self.subTest(field=field, message=message):
                    with self.assertRaisesRegex(DatabaseError, message):
                        PropertyAsset.objects.filter(pk=asset_id).update(
                            **{field: value}, **revision
                        )
                    self.assertEqual(self.history(asset_id), before)

        # An insert needs the receipt of its own create command.
        fields = {
            "organization_id": self.org.pk,
            "item_id": self.item_id,
            "home_location_id": self.station,
            "asset_tag": "RAW-1",
        }
        for receipt in (
            lambda new: None,
            lambda new: self.receipt_for(uuid4(), "PROPERTY_ASSET_CREATE"),
            lambda new: self.receipt_for(new, "PROPERTY_ASSET_MOVE"),
            lambda new: self.receipt_for(asset_id, "PROPERTY_ASSET_CREATE"),
        ):
            new = new_id()
            receipt(new)
            with self.subTest(receipt=receipt):
                with self.assertRaisesRegex(DatabaseError, "needs its create command"):
                    PropertyAsset.objects.create(id=new, **fields)
        self.assertFalse(PropertyAsset.objects.filter(asset_tag="RAW-1").exists())
        self.assertEqual(self.history(asset_id), before)

    def test_every_command_writes_one_event_and_the_history_replays_to_the_asset(self):
        part = self.add(values={"asset_tag": "P-1"})
        asset_id = self.add(acquisition_cost="100")
        steps = (
            (assets.update_asset, {"values": {**ASSET, "serial_number": "SN-2"}}),
            (assets.move_asset, {"location_id": self.other_station}),
            (assets.set_custodian, {"recipient_id": self.person}),
            (assets.set_responsible, {"recipient_id": self.unit}),
            (assets.rehome_asset, {"home_location_id": self.other_station}),
            (assets.attach_asset, {"parent_id": part}),
            (assets.attach_asset, {"parent_id": None}),
            (assets.set_status, {"status": "OUT_OF_SERVICE"}),
            (assets.correct_cost, {"acquisition_cost": "90", "reason": "Synthetic"}),
        )
        for revision, (command, kwargs) in enumerate(steps, start=2):
            self.change(command, asset_id, **kwargs)
            row = self.row(asset_id)
            events = list(PropertyAssetEvent.objects.filter(asset_id=asset_id).order_by("sequence"))
            self.assertEqual(
                [(e.sequence, e.snapshot["revision"]) for e in events],
                [(n, n) for n in range(1, revision + 1)],
            )
            latest = events[-1]
            self.assertEqual(latest.snapshot, assets.snapshot(row))
            columns = (
                "status",
                "home_location_id",
                "location_id",
                "custodian_id",
                "responsible_id",
                "parent_id",
                "acquisition_cost",
            )
            self.assertEqual(
                [getattr(latest, f) for f in columns], [getattr(row, f) for f in columns]
            )

    def test_history_is_append_only_and_assets_are_never_deleted(self):
        asset_id = self.add()
        event = PropertyAssetEvent.objects.get(asset_id=asset_id)
        with self.assertRaises(DatabaseError):
            PropertyAssetEvent.objects.filter(pk=event.pk).update(reason="Tampered")
        with self.assertRaises(DatabaseError):
            PropertyAssetEvent.objects.filter(pk=event.pk).delete()
        with connection.cursor() as cursor, self.assertRaises(DatabaseError):
            cursor.execute("DELETE FROM property_asset WHERE id=%s", [asset_id])
        with self.assertRaises(DatabaseError):
            PropertyAsset.objects.filter(pk=asset_id).update(serial_number="SN-X")
        with self.assertRaises(DatabaseError):
            PropertyAsset.objects.filter(pk=asset_id).update(
                item_id=self.create_item(**{**MONITOR, "internal_id": "MON-9"}),
                revision=F("revision") + 1,
            )
        self.assertEqual(self.row(asset_id).revision, 1)


class PropertyAndReceiptTypeAuditTargetTests(PropertyCase):
    """0027_receipt_type_rules rebuilt the audit target list and guard from 0025_property_rules
    (#611), so both new targets stay valid together."""

    def test_an_asset_and_a_receipt_type_are_both_audit_targets(self):
        from cya.inventory import receipt_types

        asset_id = self.add()
        type_id = self.invoke(
            receipt_types.create_receipt_type, values={"name": "Synthetic grant"}
        ).body["receipt_type_id"]
        self.assertTrue(
            AuditEvent.objects.filter(target_type="PROPERTY_ASSET", target_id=asset_id).exists()
        )
        self.assertTrue(
            AuditEvent.objects.filter(target_type="RECEIPT_TYPE", target_id=type_id).exists()
        )
        # The guard still refuses an unknown target of either type.
        for target_type in ("PROPERTY_ASSET", "RECEIPT_TYPE"):
            with self.subTest(target_type=target_type):
                event = AuditEvent.objects.filter(target_type=target_type).first()
                fields = {
                    f.attname: getattr(event, f.attname)
                    for f in AuditEvent._meta.concrete_fields
                    if f.attname != "id"
                }
                fields["target_id"] = str(uuid4())
                with (
                    self.assertRaisesRegex(DatabaseError, "audit target scope mismatch"),
                    transaction.atomic(),
                ):
                    AuditEvent.objects.create(**fields)


class PropertyPermissionTests(PropertyCase):
    def test_property_at_the_home_location_is_needed_and_denials_are_audited(self):
        asset_id = self.add()
        with self.assertRaises(CommandDenied):
            self.add(actor=self.supervisor, values={"asset_tag": "S-1"})
        with self.assertRaises(CommandDenied):
            self.change(assets.move_asset, asset_id, self.supervisor, location_id=None)
        self.assertEqual(
            AuditEvent.objects.filter(
                action__startswith="PROPERTY_ASSET_", outcome="DENIED", actor_user=self.supervisor
            ).count(),
            2,
        )
        self.allow("property", self.station)
        self.change(assets.move_asset, asset_id, self.supervisor, location_id=self.other_station)
        # Re-homing needs property at both homes.
        with self.assertRaises(CommandDenied):
            self.change(
                assets.rehome_asset, asset_id, self.supervisor, home_location_id=self.other_station
            )
        other = self.add(home=self.other_station, values={"asset_tag": "O-1"})
        with self.assertRaises(CommandDenied):
            self.change(assets.attach_asset, asset_id, self.supervisor, parent_id=other)
        self.allow("property", self.other_station)
        self.change(
            assets.rehome_asset, asset_id, self.supervisor, home_location_id=self.other_station
        )
        self.assertEqual(self.events(asset_id), ["CREATED", "MOVED", "REHOMED"])

    def test_re_homing_never_gives_cost_access_the_current_home_lacks(self):
        asset_id = self.add(acquisition_cost="40")
        self.allow("property", self.station)
        self.allow("property", self.other_station)
        for permission in ("financial_view", "financial_manage"):
            with self.subTest(permission=permission):
                self.allow(permission, self.other_station)
                self.assertEqual(
                    self.refused(
                        assets.rehome_asset,
                        asset_id,
                        self.supervisor,
                        home_location_id=self.other_station,
                    ),
                    "REHOME_WOULD_SHOW_COST",
                )
                self.allow(permission, self.station)
        self.change(
            assets.rehome_asset, asset_id, self.supervisor, home_location_id=self.other_station
        )
        self.assertEqual(str(self.row(asset_id).home_location_id), self.other_station)

    def test_costs_need_the_financial_grants_at_the_home_location(self):
        self.allow("property", self.station)
        with self.assertRaises(CommandDenied):
            self.add(actor=self.supervisor, acquisition_cost="10")
        asset_id = self.add(actor=self.supervisor)
        self.assertIsNone(self.row(asset_id).acquisition_cost)
        with self.assertRaises(CommandDenied):
            self.change(
                assets.correct_cost, asset_id, self.supervisor, acquisition_cost="5", reason="x"
            )
        access = assets.Access(self.supervisor)
        self.assertFalse(assets.may_view_cost(access, self.row(asset_id)))
        self.assertEqual(assets.outstanding(self.supervisor).valued_count, 0)

        self.allow("financial_manage", self.station)
        self.assertEqual(
            self.refused(
                assets.correct_cost, asset_id, self.supervisor, acquisition_cost="5", reason=" "
            ),
            "REASON_REQUIRED",
        )
        self.change(
            assets.correct_cost,
            asset_id,
            self.supervisor,
            acquisition_cost="5",
            reason="Synthetic invoice found",
        )
        self.assertEqual(self.row(asset_id).acquisition_cost, Decimal("5"))
        event = PropertyAssetEvent.objects.get(asset_id=asset_id, event_type="COST_CORRECTED")
        self.assertEqual(event.reason, "Synthetic invoice found")
        audit = AuditEvent.objects.get(action="PROPERTY_ASSET_COST_CORRECT", outcome="SUCCEEDED")
        self.assertNotIn("acquisition_cost", str(audit.new_snapshot))
        self.allow("financial_view", self.station)
        total = assets.outstanding(self.supervisor)
        self.assertEqual((total.valued_count, total.known, total.complete), (1, Decimal("5"), True))

    def test_property_commands_are_refused_without_inventory(self):
        with test_agency_modules(set()), self.assertRaises(CommandDenied):
            assets.create_asset(
                item_id=self.item_id,
                home_location_id=self.station,
                values=ASSET,
                **self.context(self.admin),
            )
        self.assertFalse(PropertyAsset.objects.exists())

    def test_a_replayed_operation_changes_nothing_more(self):
        context = self.context(self.admin)
        kwargs = {"item_id": self.item_id, "home_location_id": self.station, "values": ASSET}
        with test_agency_modules({INVENTORY}):
            first = assets.create_asset(**kwargs, **context)
            again = assets.create_asset(**kwargs, **context)
        self.assertTrue(again.replayed)
        self.assertFalse(again.operation_reused)
        self.assertEqual(again.body["asset_id"], first.body["asset_id"])
        self.assertEqual(PropertyAsset.objects.count(), 1)
        self.assertEqual(PropertyAssetEvent.objects.count(), 1)

    def test_concurrent_creates_with_one_asset_id_have_one_winner(self):
        self.allow("property", self.station)

        def create(actor):
            try:
                return self.add(actor=actor)
            except CommandRefused as error:
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, CommandRefused) for result in results), 1)
        self.assertEqual(PropertyAsset.objects.filter(asset_tag="A-100").count(), 1)
        self.assertEqual(PropertyAssetEvent.objects.count(), 1)

    def test_concurrent_attachments_cannot_form_a_cycle(self):
        a = self.add()
        b = self.add(values={"asset_tag": "B-1"})

        def attach(asset_id, parent_id):
            try:
                return self.change(assets.attach_asset, asset_id, parent_id=parent_id)
            except CommandRefused as error:
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attach, (a, b), (b, a)))
        self.assertEqual(sum(isinstance(result, CommandRefused) for result in results), 1)
        rows = {str(row.pk): row.parent_id for row in PropertyAsset.objects.all()}
        self.assertEqual(sum(parent is not None for parent in rows.values()), 1)


class PropertyPageTests(PropertyCase):
    def get(self, view, user, path="/inventory/property/", data=None, **kwargs):
        request = RequestFactory().get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def post(self, view, user, data, path="/inventory/property/", **kwargs):
        request = RequestFactory().post(path, {"operation_id": str(uuid4()), **data})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def detail(self, user, asset_id, method="get", data=None):
        path = f"/inventory/property/{asset_id}/"
        if method == "post":
            return self.post(property_detail, user, data, path=path, asset_id=asset_id)
        return self.get(property_detail, user, path=path, data=data, asset_id=asset_id)

    def test_property_list_uses_human_variant_labels(self):
        item_id = self.create_item(**{**MONITOR, "internal_id": "SYN-MONITOR"})
        variant_id = self.add_variant(item_id, "SYN-MONITOR-L", {"Size": "Large"})
        self.add(item_id=item_id, variant_id=variant_id)

        page = self.get(property_list, self.admin)

        self.assertContains(page, "Synthetic cardiac monitor")
        self.assertContains(page, "Size: Large")
        self.assertNotContains(page, "SYN-MONITOR-L")

    def test_items_that_look_the_same_are_withheld_with_a_notice(self):
        self.assertNotContains(self.get(property_list, self.admin), "indistinguishable")
        first = self.create_item(**{**MONITOR, "internal_id": "SYN-TWIN-1", "name": "Twin monitor"})
        second = self.create_item(
            **{**MONITOR, "internal_id": "SYN-TWIN-2", "name": "Twin monitor"}
        )

        page = self.get(property_list, self.admin)

        self.assertContains(page, "indistinguishable")
        self.assertNotContains(page, first)
        self.assertNotContains(page, second)

    def test_pages_without_property_are_denied_and_audited(self):
        asset_id = self.add()
        self.assertEqual(self.get(property_list, self.crew).status_code, 403)
        self.assertEqual(self.detail(self.crew, asset_id).status_code, 403)
        self.assertEqual(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_PROPERTY", outcome="DENIED", actor_user=self.crew
            ).count(),
            2,
        )
        with test_agency_modules({INVENTORY}):
            self.assertIn("inventory-property", navigation.available_links(self.admin))

    def test_adding_an_asset_from_the_page_opens_it(self):
        response = self.post(
            property_list,
            self.admin,
            {
                "item": self.item_id,
                "home_location_id": self.station,
                "location_id": "",
                "acquisition_cost": "300",
                **ASSET,
            },
        )
        self.assertEqual(response.status_code, 302)
        asset = PropertyAsset.objects.get()
        self.assertTrue(response["Location"].startswith(f"/inventory/property/{asset.pk}/"))
        page = self.detail(self.admin, str(asset.pk))
        self.assertContains(page, "A-100")
        self.assertContains(page, "<dd>300.0000</dd>")
        self.assertContains(page, "Asset added")

    def test_the_list_shows_only_assets_at_granted_homes_and_no_cost_without_financial_view(self):
        here = self.add(acquisition_cost="777")
        there = self.add(home=self.other_station, values={"asset_tag": "THERE-1"})
        self.allow("property", self.station)
        page = self.get(property_list, self.supervisor)
        self.assertContains(page, "A-100")
        self.assertNotContains(page, "THERE-1")
        self.assertNotContains(page, "<strong>777.00</strong>")
        with self.assertRaises(Http404):
            self.detail(self.supervisor, there)
        detail = self.detail(self.supervisor, here)
        self.assertNotContains(detail, "<dt>Acquisition cost</dt>", html=False)
        self.assertNotContains(detail, "Correct the acquisition cost")
        self.allow("financial_view", self.station)
        self.assertContains(self.detail(self.supervisor, here), "<dd>777.0000</dd>")
        self.assertContains(self.get(property_list, self.supervisor), "<strong>777.00</strong>")

    def test_asset_detail_shows_current_storage_with_property_at_the_home(self):
        asset_id = self.add(location_id=self.station)
        self.change(assets.move_asset, asset_id, location_id=self.other_station)
        self.allow("property", self.station)

        page = self.detail(self.supervisor, asset_id)

        self.assertContains(page, "Synthetic station 2")

    def test_a_cost_correction_reason_shows_only_with_the_cost(self):
        asset_id = self.add(acquisition_cost="12")
        self.change(
            assets.correct_cost, asset_id, acquisition_cost="15", reason="Synthetic invoice 9911"
        )
        self.allow("property", self.station)
        page = self.detail(self.supervisor, asset_id)
        self.assertContains(page, "Acquisition cost corrected")
        self.assertNotContains(page, "Synthetic invoice 9911")
        self.allow("financial_view", self.station)
        self.assertContains(self.detail(self.supervisor, asset_id), "Synthetic invoice 9911")

    def test_search_accepts_any_text_and_finds_assets_by_barcode(self):
        self.add(values={"barcode": "ASSET-BC-7"})
        self.add(values={"asset_tag": "B-200"})
        found = self.get(property_list, self.admin, data={"q": "ASSET-BC-7"})
        self.assertContains(found, "A-100")
        self.assertNotContains(found, "B-200")
        accented = self.get(property_list, self.admin, data={"q": "Défibrillateur"})
        self.assertEqual(accented.status_code, 200)
        self.assertNotContains(accented, "A-100")

    def test_an_inactive_holder_is_still_shown_on_the_asset_page(self):
        asset_id = self.add()
        self.change(assets.set_custodian, asset_id, recipient_id=self.person)
        self.invoke(
            recipients.set_recipient_active, recipient_id=self.person, revision=1, active=False
        )
        self.assertContains(self.detail(self.admin, asset_id), "Synthetic Medic (inactive)")

    def test_the_asset_page_records_each_change(self):
        asset_id = self.add()
        for data in (
            {"action": "move", "location_id": self.other_station},
            {"action": "custodian", "recipient_id": self.person},
            {"action": "responsible", "recipient_id": self.unit},
            {"action": "status", "status": "OUT_OF_SERVICE", "reason": ""},
        ):
            with self.subTest(action=data["action"]):
                revision = self.row(asset_id).revision
                response = self.detail(
                    self.admin, asset_id, "post", {**data, "revision": str(revision)}
                )
                self.assertEqual(response.status_code, 302)
        row = self.row(asset_id)
        self.assertEqual(row.status, "OUT_OF_SERVICE")
        self.assertEqual(str(row.custodian_id), self.person)
        page = self.detail(self.admin, asset_id)
        self.assertContains(page, "Synthetic Medic")
        self.assertContains(page, "Responsible party changed")

    def test_bad_page_requests_are_refused(self):
        asset_id = self.add()
        revision = str(self.row(asset_id).revision)
        for data in (
            {"action": "unknown", "revision": revision},
            {"action": "move", "revision": "x"},
            {"action": "move", "revision": revision, "location_id": "not-an-id"},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.detail(self.admin, asset_id, "post", data).status_code, 400)
        stale = self.detail(
            self.admin, asset_id, "post", {"action": "move", "revision": "9", "location_id": ""}
        )
        self.assertEqual(stale.status_code, 409)
        self.assertContains(stale, "Someone else changed this asset", status_code=409)
        missing = self.detail(
            self.admin,
            asset_id,
            "post",
            {"action": "attach", "revision": revision, "parent_tag": "NONE"},
        )
        self.assertEqual(missing.status_code, 409)
        with self.assertRaises(Http404):
            self.detail(self.admin, "not-a-uuid")

    def test_place_names_are_offered_only_from_assets_the_viewer_may_see(self):
        self.allow("property", self.station)
        for asset_tag, home, name in (
            ("NP-1", self.station, "Shown bench"),
            ("NP-2", self.station, "Shown bench"),
            ("NP-3", self.other_station, "Elsewhere bench"),
        ):
            asset_id = self.add(
                location_id=home,
                home_location_id=home,
                values={"asset_tag": asset_tag, "serial_number": f"SN-{asset_tag}"},
            )
            self.change(assets.move_asset, asset_id, place_kind="NAMED", place_name=name)
        first = str(PropertyAsset.objects.get(asset_tag="NP-1").pk)
        page = self.detail(self.supervisor, first)
        self.assertContains(page, '<option value="Shown bench">', count=1)
        self.assertNotContains(page, "Elsewhere bench")
        page = self.detail(self.admin, first)
        self.assertContains(page, '<option value="Elsewhere bench">', count=1)


class SharedAssetRecordTests(PropertyCase):
    """Issue #811: shared hooks expose identity/place without Inventory-only fields."""

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_check_history_names_a_visible_storage_place_when_inventory_is_off(self):
        location = StorageLocation.objects.get(pk=self.station)
        asset = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-CHECK-PLACE",
            name="Synthetic monitor",
            category="Monitoring",
            item=None,
            home_location=None,
            location=location,
            place_kind="STORAGE",
        )
        check = {
            "id": "check-1",
            "place_kind": "STORAGE",
            "place_location_id": str(location.pk),
            "place_vehicle_id": None,
        }
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            labels = equipment_assets.check_place_labels(self.admin, str(asset.pk), [check])
        self.assertEqual(labels, {"check-1": location.name})

    def allow_equipment_management_for_supervisor(self):
        bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)
        grants = current_grants(str(self.org.pk), EQUIPMENT_MAINTENANCE)
        current = {group for group, holders in grants.items() if "SUPERVISOR" in holders}
        set_role_groups(
            module=EQUIPMENT_MAINTENANCE,
            role_id="SUPERVISOR",
            expected_groups=current,
            groups={"view", "manage_equipment"},
            **self.context(self.admin),
        )

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_only_asset_has_one_shared_identity_without_inventory_data(self):
        from cya.inventory.shared_assets import asset_record_contexts, asset_record_options

        asset = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-1",
            name="Synthetic monitor",
            category="Monitoring",
            item=None,
            home_location=None,
            location=None,
            place_kind="UNKNOWN",
        )
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            found = asset_record_contexts(self.admin, [asset.pk])
            options = asset_record_options(self.admin)
        self.assertEqual(found[str(asset.pk)].name, "Synthetic monitor")
        self.assertEqual(found[str(asset.pk)].category, "Monitoring")
        self.assertEqual(found[str(asset.pk)].place_kind, "UNKNOWN")
        self.assertEqual({row.id for row in options}, {str(asset.pk)})
        self.assertNotIn("home_location_id", found[str(asset.pk)]._fields)
        self.assertNotIn("custodian_id", found[str(asset.pk)]._fields)
        self.assertNotIn("acquisition_cost", found[str(asset.pk)]._fields)
        self.assertFalse(assets.visible_assets(self.admin).filter(pk=asset.pk).exists())

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_closed_inventory_assets_can_be_edited_and_moved_only_when_inventory_is_off(self):
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            self.allow_equipment_management_for_supervisor()
        for status in ("RETIRED", "WRITTEN_OFF"):
            with self.subTest(status=status):
                asset_id = self.add(
                    location_id=self.station,
                    values={"asset_tag": f"A-{status}", "serial_number": f"SN-{status}"},
                )
                incident = self.invoke(
                    incidents.report_incident,
                    kind="DAMAGE",
                    description="Synthetic closure",
                    asset_id=asset_id,
                )
                self.invoke(
                    incidents.resolve_incident,
                    incident_id=incident.body["incident_id"],
                    revision=1,
                    outcome=status,
                    reason="Synthetic closure",
                )
                closed = self.row(asset_id)
                self.assertEqual(closed.status, status)
                unchanged = (
                    closed.item_id,
                    closed.home_location_id,
                    closed.custodian_id,
                    closed.responsible_id,
                    closed.parent_id,
                )

                with (
                    test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
                    test_agency_modules({EQUIPMENT_MAINTENANCE}),
                ):
                    equipment_assets.update_equipment_asset(
                        asset_id=asset_id,
                        revision=closed.revision,
                        values={"name": "Closed asset, checked"},
                        **self.context(self.admin),
                    )
                    edited = self.row(asset_id)
                    equipment_assets.move_equipment_asset(
                        asset_id=asset_id,
                        revision=edited.revision,
                        place_kind="NAMED",
                        place_name="Repair room",
                        **self.context(self.admin),
                    )
                moved = self.row(asset_id)
                self.assertEqual(
                    (moved.status, moved.name, moved.place_kind, moved.place_name),
                    (status, "Closed asset, checked", "NAMED", "Repair room"),
                )
                self.assertEqual(
                    (
                        moved.item_id,
                        moved.home_location_id,
                        moved.custodian_id,
                        moved.responsible_id,
                        moved.parent_id,
                    ),
                    unchanged,
                )

                with (
                    test_agency_modules(
                        {INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)
                    ),
                    test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
                ):
                    for command, values in (
                        (
                            equipment_assets.update_equipment_asset,
                            {
                                "asset_id": asset_id,
                                "revision": moved.revision,
                                "values": {"name": "Should refuse"},
                            },
                        ),
                        (
                            equipment_assets.move_equipment_asset,
                            {
                                "asset_id": asset_id,
                                "revision": moved.revision,
                                "place_kind": "NAMED",
                                "place_name": "Should refuse",
                            },
                        ),
                    ):
                        with (
                            self.subTest(status=status, command=command.__name__),
                            self.assertRaises(CommandRefused) as caught,
                        ):
                            command(**values, **self.context(self.admin))
                        self.assertEqual(caught.exception.reason_code, "ASSET_IN_INVENTORY")
                final = self.row(asset_id)
                self.assertEqual(
                    (final.status, final.name, final.place_name),
                    (status, "Closed asset, checked", "Repair room"),
                )

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_closed_equipment_only_asset_remains_refused_while_inventory_is_on(self):
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            self.allow_equipment_management_for_supervisor()
        asset = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-CLOSED-ONLY",
            name="Equipment-only asset",
            item=None,
            home_location=None,
            location=None,
            place_kind="UNKNOWN",
        )
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            equipment_assets.retire_equipment_asset(
                asset_id=str(asset.pk),
                revision=asset.revision,
                reason="Synthetic retirement",
                **self.context(self.admin),
            )
        retired = self.row(str(asset.pk))
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            for command, values in (
                (
                    equipment_assets.update_equipment_asset,
                    {
                        "asset_id": str(asset.pk),
                        "revision": retired.revision,
                        "values": {"name": "Should refuse"},
                    },
                ),
                (
                    equipment_assets.move_equipment_asset,
                    {
                        "asset_id": str(asset.pk),
                        "revision": retired.revision,
                        "place_kind": "NAMED",
                        "place_name": "Should refuse",
                    },
                ),
            ):
                with (
                    self.subTest(command=command.__name__),
                    self.assertRaises(CommandRefused) as caught,
                ):
                    command(**values, **self.context(self.admin))
                self.assertEqual(caught.exception.reason_code, "ASSET_CLOSED")

    def test_shared_record_hooks_refuse_when_no_module_has_asset_records(self):
        from cya.inventory.shared_assets import asset_record_contexts, asset_record_options

        asset = self.add()
        with (
            test_agency_modules(set()),
            test_agency_modules(set(), agency_id=str(self.org.pk)),
        ):
            self.assertEqual(asset_record_contexts(self.admin, [asset]), {})
            self.assertEqual(asset_record_options(self.admin), [])

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_storage_choices_only_include_property_visible_locations(self):
        self.allow("property", self.station)
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            choices = facade.equipment_place_options(self.supervisor)
        visible_ids = {row["id"] for row in choices["storage"]}
        self.assertIn(self.station, visible_ids)
        self.assertNotIn(self.other_station, visible_ids)

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_storage_limit_is_applied_after_property_filtering(self):
        from cya.inventory.shared_assets import equipment_place_options

        location = StorageLocation.objects.get(pk=self.station)

        class Locations:
            def exclude(self, **_values):
                return self

            def order_by(self, *_fields):
                return self

            def __getitem__(self, _slice):
                return [location]

        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
            patch.object(assets.Access, "locations", return_value={self.station}),
            patch.object(StorageLocation.objects, "filter", return_value=Locations()) as query,
        ):
            choices = equipment_place_options(self.supervisor)

        self.assertEqual(choices["storage"], [{"id": self.station, "name": location.name}])
        self.assertEqual(query.call_args.kwargs["pk__in"], {self.station})

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_inventory_asset_place_uses_its_home_property_access(self):
        from cya.inventory.shared_assets import asset_record_contexts, asset_record_options

        self.allow("property", self.station)
        asset_id = self.add(location_id=self.station)
        self.change(assets.move_asset, asset_id, location_id=self.other_station)
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            viewer = asset_record_contexts(self.supervisor, [asset_id])[asset_id]
            listed = next(
                row
                for row in asset_record_options(self.supervisor, active_only=False)
                if row.id == asset_id
            )
            history = facade.asset_place_history(self.supervisor, asset_id)
        self.assertEqual(viewer.place_label, "Synthetic station 2")
        self.assertEqual(viewer.place_location_id, self.other_station)
        self.assertEqual(listed.place_label, "Synthetic station 2")
        self.assertEqual(history[0]["from_place"]["label"], "Synthetic station 1")
        self.assertEqual(history[0]["to_place"]["label"], "Synthetic station 2")

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_inventory_asset_hides_place_without_home_property_access(self):
        from cya.inventory.shared_assets import asset_record_contexts

        self.allow("property", self.other_station)
        asset_id = self.add(location_id=self.station)
        secret = "Restricted calibration location"
        self.change(
            assets.move_asset,
            asset_id,
            location_id=self.other_station,
            note=secret,
        )
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            viewer = asset_record_contexts(self.supervisor, [asset_id])[asset_id]
            history = facade.asset_place_history(self.supervisor, asset_id)
        self.assertEqual(viewer.place_label, "Place not visible")
        self.assertIsNone(viewer.place_location_id)
        self.assertEqual(history, [])

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_a_report_names_an_earlier_place_only_with_home_property_access(self):
        from cya.inventory.shared_assets import places_at

        asset_id = self.add(location_id=self.station)
        self.change(assets.move_asset, asset_id, location_id=self.other_station)
        created, moved = PropertyAssetEvent.objects.filter(asset_id=asset_id).order_by("sequence")
        moments = {
            "before": (asset_id, created.recorded_at - timedelta(seconds=1)),
            "first": (asset_id, created.recorded_at),
            "second": (asset_id, moved.recorded_at),
        }

        def named():
            with (
                test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
                test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
            ):
                return tuple(places_at(self.supervisor, moments, RowBudget(2)).values())

        self.allow("property", self.other_station)
        self.assertEqual(named(), ("Place not visible",) * 3)
        self.allow("property", self.station)
        self.assertEqual(named(), ("Not recorded", "Synthetic station 1", "Synthetic station 2"))

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_an_earlier_place_is_found_without_reading_a_long_history(self):
        from cya.inventory.shared_assets import places_at

        self.allow("property", self.station)
        ids = [
            self.add(location_id=self.station, values={"asset_tag": tag, "serial_number": tag})
            for tag in ("LONG-1", "LONG-2")
        ]
        for place in (self.other_station, self.station) * 3:
            for asset_id in ids:
                self.change(assets.move_asset, asset_id, location_id=place)
        events = PropertyAssetEvent.objects.filter(asset_id=ids[0]).order_by("sequence")
        times = list(events.values_list("recorded_at", flat=True))
        self.assertEqual(len(times), 7)
        after = PropertyAssetEvent.objects.latest("recorded_at").recorded_at + timedelta(seconds=1)

        def named(moments, limit):
            with (
                test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
                test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
            ):
                return places_at(self.supervisor, moments, RowBudget(limit))

        # One change for each asset, whatever came before it.
        of_both = {pk: (pk, after) for pk in ids}
        self.assertEqual(named(of_both, 2), dict.fromkeys(ids, "Synthetic station 1"))
        with self.assertRaises(TooManyRows):
            named(of_both, 1)
        # The last change by the first moment and the two after it, and none of a later time.
        moments = {place: (ids[0], times[place]) for place in (1, 2, 3)}
        expected = {1: "Synthetic station 2", 2: "Synthetic station 1", 3: "Synthetic station 2"}
        self.assertEqual(named(moments, 3), expected)
        with self.assertRaises(TooManyRows):
            named(moments, 2)

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_named_and_vehicle_places_of_an_inventory_asset_need_its_home_property_access(self):
        from cya.inventory.shared_assets import (
            asset_record_contexts,
            asset_record_options,
            equipment_place_options,
        )

        asset_id = self.add(location_id=self.station)
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            vehicle_id = record_vehicle(
                organization=self.org,
                user=self.admin,
                vin="1HGCM82633A004352",
                display_name="Synthetic Medic 9",
            )
            self.allow_equipment_management_for_supervisor()
            for revision, place in (
                (1, {"place_kind": "NAMED", "place_name": "Hidden bench"}),
                (2, {"place_kind": "VEHICLE", "vehicle_id": vehicle_id}),
                (3, {"place_kind": "NAMED", "place_name": "Hidden bench"}),
            ):
                facade.move_equipment_asset(
                    asset_id=asset_id,
                    revision=revision,
                    note="Hidden note",
                    **place,
                    **self.context(self.supervisor),
                )

        def seen():
            with (
                test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
                test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
            ):
                return (
                    asset_record_contexts(self.supervisor, [asset_id])[asset_id],
                    asset_record_options(self.supervisor),
                    facade.asset_place_history(self.supervisor, asset_id),
                    equipment_place_options(self.supervisor)["named"],
                )

        # Property view at another station does not show this asset's place.
        self.allow("property", self.other_station)
        answers = seen()
        self.assertEqual(answers[0].place_label, "Place not visible")
        self.assertEqual(answers[2:], ([], []))
        for secret in ("Hidden", "Synthetic Medic 9", vehicle_id, "VEHICLE", "NAMED"):
            self.assertNotIn(secret, str(answers))

        self.allow("property", self.station)
        record, _listed, history, named = seen()
        self.assertEqual((record.place_kind, record.place_label), ("NAMED", "Hidden bench"))
        self.assertIn("Synthetic Medic 9", str(history))
        self.assertIn("Hidden note", str(history))
        self.assertEqual(named, ["Hidden bench"])

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_add_options_use_human_readable_item_and_variant_labels(self):
        from cya.inventory.shared_assets import inventory_add_options

        variant_id = self.add_variant(self.item_id, "MON-1-L", {"Size": "Large"})
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            options = inventory_add_options(self.supervisor)

        self.assertIn("Synthetic cardiac monitor", options["items"][0]["name"])
        variant = next(row for row in options["variants"] if row["id"] == variant_id)
        self.assertIn("Synthetic cardiac monitor", variant["name"])
        self.assertIn("Size: Large", variant["name"])
        self.assertNotIn("MON-1-L", variant["name"])
        self.assertFalse(options["ambiguous"])

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_add_options_omit_indistinguishable_choices(self):
        from cya.inventory.shared_assets import inventory_add_options

        duplicate_item = self.create_item(**{**MONITOR, "internal_id": "MON-2"})
        first_variant = self.add_variant(self.item_id, "MON-1-L", {"Size": "Large"})
        second_variant = self.add_variant(duplicate_item, "MON-2-L", {"Size": "Large"})
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            options = inventory_add_options(self.supervisor)

        self.assertTrue(options["ambiguous"])
        self.assertFalse(
            any(row["id"] in {str(self.item_id), duplicate_item} for row in options["items"])
        )
        self.assertFalse(
            any(row["id"] in {first_variant, second_variant} for row in options["variants"])
        )

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_only_asset_place_uses_current_storage_property_access(self):
        from cya.inventory.shared_assets import asset_record_contexts

        asset = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-STORAGE-SCOPE",
            name="Equipment-only asset",
            location=StorageLocation.objects.get(pk=self.other_station),
            place_kind="STORAGE",
        )
        self.allow("property", self.station)
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            hidden = asset_record_contexts(self.supervisor, [asset.pk])[str(asset.pk)]
        self.assertEqual(hidden.place_label, "Storage location not visible")
        self.assertIsNone(hidden.place_location_id)

        self.allow("property", self.other_station)
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            visible = asset_record_contexts(self.supervisor, [asset.pk])[str(asset.pk)]
        self.assertEqual(visible.place_label, "Synthetic station 2")
        self.assertEqual(visible.place_location_id, self.other_station)

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_inventory_off_shows_stored_places_but_keeps_custody_hidden(self):
        from cya.inventory.shared_assets import asset_record_contexts

        asset_id = self.add(location_id=self.station)
        self.change(assets.move_asset, asset_id, location_id=self.other_station)
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            record = asset_record_contexts(self.supervisor, [asset_id])[asset_id]
            history = facade.asset_place_history(self.supervisor, asset_id)
            custody = facade.asset_custody_contexts(self.supervisor, [asset_id])
            choices = facade.equipment_place_options(self.supervisor)
        self.assertEqual(record.place_label, "Synthetic station 2")
        self.assertEqual(record.place_location_id, self.other_station)
        self.assertEqual(history[0]["from_place"]["label"], "Synthetic station 1")
        self.assertEqual(history[0]["to_place"]["label"], "Synthetic station 2")
        self.assertEqual(custody, {})
        self.assertEqual(choices["storage"], [])

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_move_answers_the_same_for_hidden_and_unknown_storage_ids(self):
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            self.allow_equipment_management_for_supervisor()
            created = equipment_assets.create_equipment_asset(
                values={"asset_tag": "EQA-HIDDEN-PLACE", "name": "Synthetic asset"},
                **self.context(self.admin),
            )
            asset_id = created.body["asset_id"]
            revision = equipment_assets.asset_contexts(self.admin, [asset_id])[asset_id].revision
            refusal_codes = []
            for location_id in (self.other_station, str(uuid4())):
                with self.assertRaises(CommandRefused) as caught:
                    equipment_assets.move_equipment_asset(
                        asset_id=asset_id,
                        revision=revision,
                        place_kind="STORAGE",
                        location_id=location_id,
                        **self.context(self.supervisor),
                    )
                refusal_codes.append(caught.exception.reason_code)
        self.assertEqual(refusal_codes, ["LOCATION_INVALID", "LOCATION_INVALID"])

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_inventory_off_on_and_off_again_preserves_custody_and_latest_place(self):
        self.allow("property", self.station)
        asset_id = self.add(location_id=self.station)
        self.change(assets.set_custodian, asset_id, recipient_id=self.person)
        self.change(assets.set_responsible, asset_id, recipient_id=self.unit)
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            self.allow_equipment_management_for_supervisor()
            initial = equipment_assets.asset_contexts(self.admin, [asset_id])[asset_id]
            self.assertTrue(initial.in_inventory)

        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            equipment_assets.move_equipment_asset(
                asset_id=asset_id,
                revision=initial.revision,
                place_kind="NAMED",
                place_name="Calibration room",
                note="Inventory module paused",
                **self.context(self.supervisor),
            )

        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            row = self.row(asset_id)
            self.assertEqual((row.item_id, str(row.home_location_id)), (self.item_id, self.station))
            self.assertEqual(
                (str(row.custodian_id), str(row.responsible_id)), (self.person, self.unit)
            )
            current = equipment_assets.asset_contexts(self.admin, [asset_id])[asset_id]
            self.assertEqual(
                (current.place_kind, current.place_label), ("NAMED", "Calibration room")
            )
            event_types = list(
                PropertyAssetEvent.objects.filter(asset_id=asset_id)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            )
            self.assertEqual(
                event_types,
                ["CREATED", "CUSTODY_CHANGED", "RESPONSIBILITY_CHANGED", "MOVED"],
            )
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            final = equipment_assets.asset_contexts(self.admin, [asset_id])[asset_id]
        self.assertEqual((final.place_kind, final.place_label), ("NAMED", "Calibration room"))
        row = self.row(asset_id)
        self.assertEqual((str(row.custodian_id), str(row.responsible_id)), (self.person, self.unit))

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_restore_uses_latest_non_closed_status_after_an_inventory_event(self):
        asset_id = self.add()

        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            self.allow_equipment_management_for_supervisor()
            equipment_assets.retire_equipment_asset(
                asset_id=asset_id,
                revision=1,
                reason="Synthetic retirement",
                **self.context(self.supervisor),
            )

        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            self.change(assets.rehome_asset, asset_id, home_location_id=self.other_station)

        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            equipment_assets.restore_equipment_asset(
                asset_id=asset_id,
                revision=3,
                reason="Synthetic restoration",
                **self.context(self.supervisor),
            )

        self.assertEqual(self.row(asset_id).status, "IN_SERVICE")

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_equipment_add_to_inventory_keeps_place_and_appends_no_move(self):
        self.allow("property", self.station)
        equipment_asset = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-ADD-INVENTORY",
            name="Synthetic monitor",
            category="Medical equipment",
            item=None,
            home_location=None,
            location=None,
            place_kind="NAMED",
            place_name="Calibration room",
        )
        with (
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY, EQUIPMENT_MAINTENANCE}),
        ):
            bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)
            result = equipment_assets.add_asset_to_inventory(
                asset_id=str(equipment_asset.pk),
                revision=equipment_asset.revision,
                item_id=self.item_id,
                home_location_id=self.station,
                condition_id=self.good,
                **self.context(self.admin),
            )
        row = self.row(str(equipment_asset.pk))
        self.assertEqual(result.body["asset_id"], str(equipment_asset.pk))
        self.assertEqual(
            (str(row.item_id), str(row.home_location_id)), (self.item_id, self.station)
        )
        self.assertEqual(
            (row.place_kind, row.place_name, row.location_id),
            ("NAMED", "Calibration room", None),
        )
        self.assertEqual(
            list(
                PropertyAssetEvent.objects.filter(asset=row)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED", "ADDED_TO_INVENTORY"],
        )


@requires_module(EQUIPMENT_MAINTENANCE)
class EquipmentStatusTests(PropertyCase):
    """One status of an asset, changed by one module at a time (SPEC EQC-14, issue #841)."""

    def setUp(self):
        super().setUp()
        bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)

    @contextmanager
    def using(self, *modules):
        with (
            test_agency_modules(set(modules), agency_id=str(self.org.pk)),
            test_agency_modules(set(modules)),
        ):
            yield

    def put(self, asset_id, status, actor=None):
        return equipment_assets.set_equipment_asset_status(
            asset_id=asset_id,
            revision=self.row(asset_id).revision,
            status=status,
            reason="Synthetic",
            **self.context(actor or self.admin),
        )

    def refuses(self, code, asset_id, status):
        before = self.row(asset_id).revision
        with self.assertRaises(CommandRefused) as caught:
            self.put(asset_id, status)
        self.assertEqual(caught.exception.reason_code, code)
        self.assertEqual(self.row(asset_id).revision, before)

    def test_inventory_changes_it_while_the_agency_has_inventory(self):
        asset_id = self.add()
        with self.using(INVENTORY, EQUIPMENT_MAINTENANCE):
            self.refuses("ASSET_IN_INVENTORY", asset_id, "OUT_OF_SERVICE")
        with self.using(EQUIPMENT_MAINTENANCE):
            self.put(asset_id, "OUT_OF_SERVICE")
        with self.using(INVENTORY, EQUIPMENT_MAINTENANCE):
            self.assertEqual(self.row(asset_id).status, "OUT_OF_SERVICE")
            self.refuses("ASSET_IN_INVENTORY", asset_id, "IN_SERVICE")
            self.change(assets.set_status, asset_id, status="IN_SERVICE", reason="Secret reason")
            found = equipment_assets.status_page(
                str(self.org.pk), asset_id, offset=0, limit=10
            ).changes
        self.assertEqual(
            [(change.status, change.reason) for change in found],
            [("IN_SERVICE", ""), ("OUT_OF_SERVICE", "Synthetic"), ("IN_SERVICE", "")],
        )

    def test_the_property_permission_alone_is_enough_and_needed_in_inventory(self):
        """Crew checks equipment but does not manage checks; a supervisor starts with both."""
        asset_id = self.add()
        change = {"status": "OUT_OF_SERVICE", "reason": "Synthetic"}
        with self.using(INVENTORY, EQUIPMENT_MAINTENANCE):
            self.assertFalse(check_access(self.crew).may("set_equipment_service_status"))
            self.assertTrue(check_access(self.supervisor).may("set_equipment_service_status"))
            with self.assertRaises(CommandDenied):
                self.change(assets.set_status, asset_id, self.supervisor, **change)
        self.assertEqual(self.row(asset_id).status, "IN_SERVICE")
        self.allow("property", self.station, role="CREW")
        with self.using(INVENTORY, EQUIPMENT_MAINTENANCE):
            self.change(assets.set_status, asset_id, self.crew, **change)
        self.assertEqual(self.row(asset_id).status, "OUT_OF_SERVICE")
        # Without Inventory, its permission gives no right to it.
        with self.using(EQUIPMENT_MAINTENANCE):
            with self.assertRaises(CommandDenied):
                self.put(asset_id, "IN_SERVICE", self.crew)
            self.put(asset_id, "IN_SERVICE", self.supervisor)

    def test_a_permanently_issued_asset_keeps_that_status(self):
        from cya.inventory import assignment as assignments

        asset_id = self.add()
        self.change(
            assignments.assign,
            asset_id,
            assignee_kind="RECIPIENT",
            assignee_id=self.person,
            kind="PERMANENT",
        )
        with self.using(EQUIPMENT_MAINTENANCE):
            for status in ("IN_SERVICE", "OUT_OF_SERVICE"):
                self.refuses("ASSET_PERMANENTLY_ISSUED", asset_id, status)
            [change] = equipment_assets.status_page(
                str(self.org.pk), asset_id, offset=0, limit=1
            ).changes
        self.assertEqual((change.status, change.reason), ("PERMANENTLY_ISSUED", ""))

    def test_the_database_takes_only_such_a_change(self):
        """It does not know the agency's modules: that Inventory decides is up to the command."""
        asset_id = self.add()

        def event(**values):
            receipt = CommandReceipt.objects.get(
                pk=self.receipt_for(asset_id, "EQUIPMENT_ASSET_STATUS")
            )
            row = self.row(asset_id)
            for name, value in {"status": "OUT_OF_SERVICE", **values}.items():
                if name != "reason":
                    setattr(row, name, value)
            row.revision += 1
            with transaction.atomic():
                assets.record_event(
                    receipt,
                    SimpleNamespace(user=self.admin, roles=()),
                    row,
                    "STATUS_CHANGED",
                    reason=values.get("reason", "Synthetic"),
                )

        for values in (
            {"reason": ""},
            {"reason": " "},
            {"status": "IN_SERVICE"},
            {"status": "RETIRED"},
            {"status": "PERMANENTLY_ISSUED"},
        ):
            with (
                self.subTest(values),
                self.assertRaisesRegex(DatabaseError, "in or out of service with a reason"),
            ):
                event(**values)
        event()


@tag("migration_rollback")
class EquipmentStatusMigrationTests(PropertyCase):
    """The undo of cya_inventory 0017 (issue #841)."""

    def rule(self):
        with connection.cursor() as cursor:
            cursor.execute("SHOW CREATE TRIGGER `cya_property_asset_evt_bi`")
            return cursor.fetchone()[2]

    def rules_and_records(self):
        """Every trigger of the database, and which migrations it has."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT trigger_name, action_statement FROM information_schema.triggers"
                " WHERE trigger_schema=DATABASE()"
            )
            rules = dict(cursor.fetchall())
        return rules, set(MigrationRecorder(connection).applied_migrations())

    def migrate(self, targets=None):
        executor = MigrationExecutor(connection)
        executor.migrate(targets or executor.loader.graph.leaf_nodes())

    def test_it_round_trips(self):
        latest = self.rule()
        self.assertIn("'EQUIPMENT_ASSET_STATUS'", latest)
        try:
            self.migrate([("cya_inventory", "0016_service_vendors")])
            earlier = self.rule()
        finally:
            self.migrate()
        self.assertNotIn("EQUIPMENT_ASSET_STATUS", earlier)
        self.assertEqual(
            "vehicle place is invalid" in earlier, "vehicle place is invalid" in latest
        )
        self.assertEqual(self.rule(), latest)

    @requires_module(EQUIPMENT_MAINTENANCE)
    def test_it_is_refused_while_such_a_change_exists(self):
        asset_id = self.add()
        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
        ):
            bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)
            equipment_assets.set_equipment_asset_status(
                asset_id=asset_id,
                revision=1,
                status="OUT_OF_SERVICE",
                reason="Synthetic",
                **self.context(self.admin),
            )
        try:
            # The migration that refuses comes first; later ones hold no row here and go before it.
            self.migrate([("cya_module_links", "0013_asset_status")])
            before = self.rules_and_records()
            with self.assertRaisesRegex(RuntimeError, "cannot reverse while"):
                self.migrate([("cya_inventory", "0016_service_vendors")])
            # Refused before the first step, so no rule and no record of a migration was undone.
            self.assertEqual(self.rules_and_records(), before)
        finally:
            self.migrate()
        self.assertIn("'EQUIPMENT_ASSET_STATUS'", self.rule())


@tag("migration_rollback")
class SharedAssetMigrationTests(PropertyCase):
    """Issue #811: the legacy Inventory shape round trips, and new-only rows block reversal."""

    migration = ("cya_inventory", "0015_shared_asset_identity_and_places")
    previous = ("cya_inventory", "0014_issuance_entitlement_rules")

    def trigger_definitions(self):
        definitions = {}
        with connection.cursor() as cursor:
            for name in (
                "cya_property_asset_bi",
                "cya_property_asset_bu",
                "cya_property_asset_evt_bi",
                "cya_property_asset_evt_update",
            ):
                cursor.execute(f"SHOW CREATE TRIGGER `{name}`")
                definitions[name] = cursor.fetchone()[2]
        return definitions

    def reverse_shared_asset_data(self):
        from importlib import import_module

        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor

        migration = import_module("cya.inventory.migrations.0015_shared_asset_identity_and_places")
        apps = MigrationExecutor(connection).loader.project_state([self.migration]).apps
        with connection.schema_editor() as schema_editor:
            migration._reverse_shared_asset_data(apps, schema_editor)

    def test_installed_shared_asset_trigger_bodies_contain_the_new_guards(self):
        with connection.cursor() as cursor:
            for name in (
                "cya_property_asset_bi",
                "cya_property_asset_bu",
                "cya_property_asset_evt_bi",
                "cya_property_asset_evt_update",
            ):
                with self.subTest(trigger=name):
                    cursor.execute(f"SHOW CREATE TRIGGER `{name}`")
                    row = cursor.fetchone()
                    self.assertIsNotNone(row)
                    self.assertIn("CREATE", row[2].upper())
                    if name != "cya_property_asset_evt_update":
                        self.assertIn("place_kind", row[2])
            cursor.execute("SHOW CREATE TRIGGER `cya_property_asset_evt_bi`")
            event_body = cursor.fetchone()[2]
            for required in (
                "ADDED_TO_INVENTORY",
                "EQUIPMENT_ASSET_CREATE",
                "EQUIPMENT_ASSET_MOVE",
                "NEW.place_kind",
            ):
                self.assertIn(required, event_body)

    def test_shared_asset_identity_columns_remain_nullable_ascii_bin(self):
        expected = {
            ("property_asset", "item_id"),
            ("property_asset", "home_location_id"),
            ("property_asset_event", "home_location_id"),
        }
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT TABLE_NAME, COLUMN_NAME, IS_NULLABLE, COLLATION_NAME "
                "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
                "AND (TABLE_NAME, COLUMN_NAME) IN "
                "(('property_asset','item_id'), ('property_asset','home_location_id'), "
                "('property_asset_event','home_location_id'))"
            )
            actual = {
                (table, column): (nullable, collation)
                for table, column, nullable, collation in cursor.fetchall()
            }
        self.assertEqual(set(actual), expected)
        self.assertEqual(set(actual.values()), {("YES", "ascii_bin")})

    def test_database_check_rejects_half_filled_inventory_identity_pair(self):
        asset_id = self.add()
        table = "test_shared_asset_inventory_pair"
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"CREATE TEMPORARY TABLE `{table}` LIKE `property_asset`")
                cursor.execute(
                    f"INSERT INTO `{table}` SELECT * FROM `property_asset` WHERE id=%s",
                    [asset_id],
                )
                for column in ("item_id", "home_location_id"):
                    with self.subTest(null_column=column):
                        with self.assertRaises(DatabaseError) as refused:
                            with transaction.atomic():
                                cursor.execute(
                                    f"UPDATE `{table}` SET `{column}`=NULL WHERE id=%s",
                                    [asset_id],
                                )
                        self.assertIn("property_asset_inventory_pair", str(refused.exception))
                cursor.execute(
                    f"UPDATE `{table}` SET item_id=NULL, home_location_id=NULL WHERE id=%s",
                    [asset_id],
                )
                cursor.execute(
                    f"SELECT item_id, home_location_id FROM `{table}` WHERE id=%s", [asset_id]
                )
                self.assertEqual(cursor.fetchone(), (None, None))
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f"DROP TEMPORARY TABLE IF EXISTS `{table}`")

    def test_module_link_migration_replaces_each_vehicle_guard_and_adds_both_keys(self):
        from importlib import import_module

        migration = import_module("cya.module_links.migrations.0004_shared_asset_vehicle_places")
        triggers = migration._asset_vehicle_triggers()
        self.assertEqual(set(triggers), set(migration.ASSET_TRIGGER_NAMES))
        for name, sql in triggers.items():
            with self.subTest(trigger=name):
                self.assertNotIn(migration.VEHICLE_GUARD, sql)
                self.assertEqual(sql.count(migration.VEHICLE_VALIDATION), 1)
        self.assertEqual(
            {table for table, _name, _sql in migration.VEHICLE_KEYS},
            {"property_asset", "property_asset_event"},
        )

    def test_inventory_identity_and_place_round_trip(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor

        asset_id = self.add(location_id=self.other_station)
        try:
            MigrationExecutor(connection).migrate([self.previous])
            old_apps = MigrationExecutor(connection).loader.project_state([self.previous]).apps
            OldAsset = old_apps.get_model("cya_inventory", "PropertyAsset")
            old = OldAsset.objects.get(pk=asset_id)
            self.assertEqual(
                (str(old.item_id), str(old.home_location_id)), (self.item_id, self.station)
            )
            self.assertEqual(str(old.location_id), self.other_station)

            MigrationExecutor(connection).migrate([self.migration])
            row = PropertyAsset.objects.get(pk=asset_id)
            event = PropertyAssetEvent.objects.get(asset_id=asset_id, sequence=row.revision)
            catalog_category = CatalogItem.objects.get(pk=self.item_id).category
            self.assertEqual((row.name, row.category), (MONITOR["name"], catalog_category))
            self.assertEqual((row.place_kind, row.location_id), ("STORAGE", self.other_station))
            self.assertNotIn("name", event.snapshot)
            self.assertNotIn("category", event.snapshot)
            self.assertEqual(len(event.snapshot), 9)

            self.change(
                assets.update_asset,
                asset_id,
                values={**ASSET, "serial_number": "SN-101"},
            )
            latest = PropertyAssetEvent.objects.get(asset_id=asset_id, sequence=2)
            self.assertEqual(latest.snapshot["name"], MONITOR["name"])
            self.assertEqual(latest.snapshot["category"], catalog_category)
            self.assertEqual(len(latest.snapshot), 11)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())

    def test_equipment_only_asset_refuses_reverse_migration(self):
        equipment_asset = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-REVERSE-GUARD",
            name="Synthetic asset",
            item=None,
            home_location=None,
            location=None,
            place_kind="UNKNOWN",
        )
        with self.assertRaisesRegex(RuntimeError, "non-Inventory asset data"):
            self.reverse_shared_asset_data()
        row = PropertyAsset.objects.get(pk=equipment_asset.pk)
        self.assertIsNone(row.item_id)
        self.assertEqual(row.place_kind, "UNKNOWN")

    def test_reverse_refuses_historical_named_place_before_changing_triggers(self):
        asset_id = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-REVERSE-HISTORY",
            name=MONITOR["name"],
            category=CatalogItem.objects.get(pk=self.item_id).category,
            item=CatalogItem.objects.get(pk=self.item_id),
            home_location=StorageLocation.objects.get(pk=self.station),
            location=None,
            place_kind="NAMED",
            place_name="Calibration room",
        ).pk
        self.allow("property", self.station)
        self.change(assets.move_asset, str(asset_id), location_id=self.station)
        event = PropertyAssetEvent.objects.get(asset_id=asset_id, sequence=1)
        before_event = (event.place_kind, event.place_name, dict(event.snapshot))
        before_triggers = self.trigger_definitions()

        with self.assertRaisesRegex(RuntimeError, "non-Inventory asset data"):
            self.reverse_shared_asset_data()

        row = PropertyAsset.objects.get(pk=asset_id)
        event.refresh_from_db()
        self.assertEqual((row.place_kind, row.place_name), ("STORAGE", None))
        self.assertEqual((event.place_kind, event.place_name, dict(event.snapshot)), before_event)
        self.assertEqual(self.trigger_definitions(), before_triggers)

    def test_reverse_refuses_added_to_inventory_history_before_changing_triggers(self):
        from cya.inventory.property import add_to_inventory

        equipment_asset = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-REVERSE-ADDED",
            name=MONITOR["name"],
            category=CatalogItem.objects.get(pk=self.item_id).category,
            item=None,
            home_location=None,
            location=None,
            place_kind="UNKNOWN",
        )
        self.change(
            add_to_inventory,
            str(equipment_asset.pk),
            item_id=self.item_id,
            home_location_id=self.station,
            condition_id=self.good,
        )
        before = list(
            PropertyAssetEvent.objects.filter(asset_id=equipment_asset.pk)
            .order_by("sequence")
            .values_list("event_type", "place_kind", "snapshot")
        )
        before_row = PropertyAsset.objects.get(pk=equipment_asset.pk)
        before_identity = (
            before_row.item_id,
            before_row.home_location_id,
            before_row.name,
            before_row.category,
            before_row.place_kind,
            before_row.place_vehicle_id,
            before_row.place_name,
        )
        before_triggers = self.trigger_definitions()

        with self.assertRaisesRegex(RuntimeError, "non-Inventory asset data"):
            self.reverse_shared_asset_data()

        self.assertEqual(
            list(
                PropertyAssetEvent.objects.filter(asset_id=equipment_asset.pk)
                .order_by("sequence")
                .values_list("event_type", "place_kind", "snapshot")
            ),
            before,
        )
        after_row = PropertyAsset.objects.get(pk=equipment_asset.pk)
        self.assertEqual(
            (
                after_row.item_id,
                after_row.home_location_id,
                after_row.name,
                after_row.category,
                after_row.place_kind,
                after_row.place_vehicle_id,
                after_row.place_name,
            ),
            before_identity,
        )
        self.assertEqual(self.trigger_definitions(), before_triggers)

    def test_reverse_migration_preflight_refuses_added_history_before_schema_or_trigger_ddl(self):
        from importlib import import_module

        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor

        from cya.inventory.property import add_to_inventory

        equipment_asset = record_asset(
            organization=self.org,
            user=self.admin,
            asset_tag="EQA-REVERSE-OP-GUARD",
            name=MONITOR["name"],
            category=CatalogItem.objects.get(pk=self.item_id).category,
            item=None,
            home_location=None,
            location=None,
            place_kind="UNKNOWN",
        )
        self.change(
            add_to_inventory,
            str(equipment_asset.pk),
            item_id=self.item_id,
            home_location_id=self.station,
            condition_id=self.good,
        )
        before_events = list(
            PropertyAssetEvent.objects.filter(asset_id=equipment_asset.pk)
            .order_by("sequence")
            .values_list("event_type", "place_kind", "snapshot")
        )
        before_row = PropertyAsset.objects.get(pk=equipment_asset.pk)
        before_identity = (
            before_row.item_id,
            before_row.home_location_id,
            before_row.name,
            before_row.category,
            before_row.place_kind,
            before_row.place_vehicle_id,
            before_row.place_name,
        )
        before_triggers = self.trigger_definitions()

        migration = import_module("cya.inventory.migrations.0015_shared_asset_identity_and_places")
        operation = migration.Migration.operations[-1]
        state = MigrationExecutor(connection).loader.project_state([self.migration])
        with connection.schema_editor() as schema_editor:
            with self.assertRaisesRegex(RuntimeError, "non-Inventory asset data"):
                operation.database_backwards("cya_inventory", schema_editor, state, state)

        self.assertEqual(
            list(
                PropertyAssetEvent.objects.filter(asset_id=equipment_asset.pk)
                .order_by("sequence")
                .values_list("event_type", "place_kind", "snapshot")
            ),
            before_events,
        )
        after_row = PropertyAsset.objects.get(pk=equipment_asset.pk)
        self.assertEqual(
            (
                after_row.item_id,
                after_row.home_location_id,
                after_row.name,
                after_row.category,
                after_row.place_kind,
                after_row.place_vehicle_id,
                after_row.place_name,
            ),
            before_identity,
        )
        self.assertEqual(self.trigger_definitions(), before_triggers)

    @requires_module("vehicle_checks")
    def test_module_link_reverse_refuses_vehicle_places_before_changing_guards_or_keys(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor

        executor = MigrationExecutor(connection)
        current = ("cya_module_links", "0004_shared_asset_vehicle_places")
        previous = ("cya_module_links", "0003_maintenance_work")
        # Later migrations are taken out here; other tests need them back.
        leaves = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(leaves))
        executor.migrate([current])

        vehicle_id = record_vehicle(
            organization=self.org,
            user=self.admin,
            vin="1HGCM82633A004353",
            display_name="Synthetic reverse guard unit",
        )
        asset_id = self.add()
        self.change(
            assets.move_asset,
            asset_id,
            place_kind="VEHICLE",
            vehicle_id=vehicle_id,
        )
        before_triggers = self.trigger_definitions()
        with connection.cursor() as cursor:
            asset_constraints = connection.introspection.get_constraints(cursor, "property_asset")
            event_constraints = connection.introspection.get_constraints(
                cursor, "property_asset_event"
            )
        self.assertIn("cya_asset_place_vehicle_org_fk", asset_constraints)
        self.assertIn("cya_asset_evt_vehicle_org_fk", event_constraints)

        with self.assertRaisesRegex(RuntimeError, "names a vehicle"):
            MigrationExecutor(connection).migrate([previous])

        row = PropertyAsset.objects.get(pk=asset_id)
        self.assertEqual((row.place_kind, str(row.place_vehicle_id)), ("VEHICLE", vehicle_id))
        self.assertEqual(
            PropertyAssetEvent.objects.filter(
                asset_id=asset_id, place_kind="VEHICLE", place_vehicle_id=vehicle_id
            ).count(),
            1,
        )
        self.assertEqual(self.trigger_definitions(), before_triggers)
        with connection.cursor() as cursor:
            self.assertIn(
                "cya_asset_place_vehicle_org_fk",
                connection.introspection.get_constraints(cursor, "property_asset"),
            )
            self.assertIn(
                "cya_asset_evt_vehicle_org_fk",
                connection.introspection.get_constraints(cursor, "property_asset_event"),
            )
