"""Accountable property: assets, separate place/custody/responsibility, attachment, status,
outstanding value and history (SPEC 10.13 PROP-1 to PROP-3, CST-3 to CST-5, STO-2; issue #611)."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.db.models import F
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.fields import new_id
from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import catalog, conditions, incidents, ledger, navigation, recipients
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
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.pages import page_text
from cya.testing.property import record_asset
from cya.testing.transfers import dispatch_two_stage_transfer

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
