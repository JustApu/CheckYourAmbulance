"""Multi-item receiving (SPEC 10.8 MOV-1, 10.7 LED-5, CST-1 to CST-3, CAT-8, IAZ-5; issue #587)."""

import copy
import datetime
import json
import re
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import catalog, receipt_types, receiving, stock, suppliers
from cya.inventory.commands import retire_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import (
    CatalogItem,
    CostLayer,
    InventoryReceipt,
    InventoryReceiptEvent,
    InventoryReceiptLine,
    LedgerLine,
    LedgerTransaction,
    ReceiptType,
    StockBalance,
    Supplier,
)
from cya.inventory.receiving_views import receipt_detail, receipt_list, receipt_new
from cya.inventory.tests.test_catalog import GLOVES
from cya.inventory.tests.test_ledger import LATER, LedgerCase
from cya.inventory.tests.test_suppliers import ACME
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.documents import create_command_in_flight
from cya.testing.pages import page_text


class ReceivingCase(LedgerCase):
    def setUp(self):
        super().setUp()
        self.supplier_id = self.invoke(suppliers.create_supplier, values=ACME).body["supplier_id"]
        # The agency's seeded receipt types (#668), by seed key.
        receipt_types.ensure_default_receipt_types(self.org.pk)
        self.type_ids = {
            row.seed_key: str(row.pk)
            for row in ReceiptType.objects.filter(organization=self.org).exclude(seed_key=None)
        }

    def today(self):
        return stock.agency_today(self.org)

    def header(self, **overrides):
        return {
            "source_type": "SUPPLIER",
            "supplier_id": self.supplier_id,
            "receipt_type": self.type_ids["PURCHASE"],
            "received_on": self.today().isoformat(),
            "reference": "PO-1",
            **overrides,
        }

    def create(self, lines=(), actor=None, **header):
        return self.invoke(
            receiving.create_receipt, actor, header=self.header(**header), lines=list(lines)
        ).body["receipt_id"]

    def row(self, receipt_id):
        return InventoryReceipt.objects.get(pk=receipt_id)

    def lines_of(self, receipt_id):
        return list(
            InventoryReceiptLine.objects.filter(receipt_id=receipt_id).order_by("line_number")
        )

    def update(self, receipt_id, lines, actor=None, revision=None, **header):
        return self.invoke(
            receiving.update_receipt,
            actor,
            receipt_id=receipt_id,
            revision=revision or self.row(receipt_id).revision,
            header=self.header(**header),
            lines=list(lines),
        )

    def post_receipt(self, receipt_id, actor=None, revision=None):
        return self.invoke(
            receiving.post_receipt,
            actor,
            receipt_id=receipt_id,
            revision=revision or self.row(receipt_id).revision,
        ).body

    def post_refusal(self, receipt_id, actor=None):
        return self.refusal(
            receiving.post_receipt,
            actor,
            receipt_id=receipt_id,
            revision=self.row(receipt_id).revision,
        )

    def create_refusal(self, lines=(), actor=None, **header):
        return self.refusal(
            receiving.create_receipt, actor, header=self.header(**header), lines=list(lines)
        )

    def stock_total(self):
        return sum(StockBalance.objects.values_list("quantity", flat=True))


class ReceivingCommandTests(ReceivingCase):
    def test_a_draft_holds_nothing_and_posting_writes_one_receipt_transaction(self):
        box = self.add_unit(self.item_id, "box", 10)
        receipt_id = self.create(
            [
                self.line(self.shelf, 3, unit_cost="2.50"),
                self.line(self.cabinet, 2, unit_conversion_id=box),
            ]
        )
        draft = self.row(receipt_id)
        self.assertEqual(
            (draft.status, draft.revision, draft.receiver_id), ("DRAFT", 1, self.admin.pk)
        )
        # LED-5: a draft changes no balance and writes nothing to the ledger.
        self.assertFalse(LedgerTransaction.objects.exists())
        self.assertEqual(self.stock_total(), 0)
        self.update(
            receipt_id,
            [
                self.line(self.shelf, 3, unit_cost="2.50"),
                self.line(self.cabinet, 2, unit_conversion_id=box),
                self.line(self.shelf, 4, lot="L2"),
            ],
        )
        self.assertEqual(len(self.lines_of(receipt_id)), 3)
        self.assertEqual(self.stock_total(), 0)
        body = self.post_receipt(receipt_id)
        posted = self.row(receipt_id)
        self.assertEqual(
            (posted.status, posted.revision, str(posted.posted_transaction_id)),
            ("POSTED", 3, body["transaction_id"]),
        )
        [txn] = LedgerTransaction.objects.all()
        self.assertEqual((txn.transaction_type, txn.line_count), ("RECEIPT", 3))
        self.assertEqual(posted.posted_at, txn.recorded_at)
        self.assertEqual(txn.effective_at, txn.recorded_at)
        ledger_lines = list(
            LedgerLine.objects.filter(ledger_transaction=txn).order_by("line_number")
        )
        self.assertEqual(
            [
                (str(line.location_id), line.quantity, line.base_quantity, line.lot)
                for line in ledger_lines
            ],
            [(self.shelf, 3, 3, "L1"), (self.cabinet, 2, 20, "L1"), (self.shelf, 4, 4, "L2")],
        )
        self.assertEqual(self.balance(self.shelf), 3)
        self.assertEqual(self.balance(self.cabinet), 20)
        self.assertEqual(self.balance(self.shelf, lot="L2"), 4)
        # CST-1, CST-2: one layer per line, at the cost entered or unknown.
        layers = list(
            CostLayer.objects.filter(ledger_line__ledger_transaction=txn).order_by(
                "ledger_line__line_number"
            )
        )
        self.assertEqual(
            [(layer.origin, layer.entered_unit_cost) for layer in layers],
            [("RECEIPT", Decimal("2.5000")), ("RECEIPT", None), ("RECEIPT", None)],
        )
        audited = AuditEvent.objects.filter(
            action="INVENTORY_RECEIPT_POST", outcome="SUCCEEDED", target_id=receipt_id
        )
        self.assertEqual(audited.count(), 1)

    def test_a_discarded_draft_is_kept_never_posts_and_never_moves_stock(self):
        receipt_id = self.create([self.line(self.shelf, 5)])
        self.invoke(receiving.discard_receipt, receipt_id=receipt_id, revision=1)
        row = self.row(receipt_id)
        self.assertEqual((row.status, row.revision), ("DISCARDED", 2))
        self.assertEqual(self.post_refusal(receipt_id), "RECEIPT_NOT_DRAFT")
        self.assertEqual(
            self.refusal(
                receiving.update_receipt,
                receipt_id=receipt_id,
                revision=2,
                header=self.header(),
                lines=[],
            ),
            "RECEIPT_NOT_DRAFT",
        )
        self.assertFalse(LedgerTransaction.objects.exists())
        self.assertEqual(self.stock_total(), 0)
        self.assertEqual(len(self.lines_of(receipt_id)), 1)

    def test_posting_replays_by_operation_id(self):
        receipt_id = self.create([self.line(self.shelf, 5)])
        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            first = receiving.post_receipt(receipt_id=receipt_id, revision=1, **context)
            again = receiving.post_receipt(receipt_id=receipt_id, revision=1, **context)
        self.assertEqual(first.body, again.body)
        self.assertTrue(again.replayed)
        self.assertFalse(again.operation_reused)
        self.assertEqual(LedgerTransaction.objects.count(), 1)
        self.assertEqual(self.balance(self.shelf), 5)

    def test_an_empty_draft_is_not_posted(self):
        receipt_id = self.create()
        self.assertEqual(self.post_refusal(receipt_id), "RECEIPT_HAS_NO_LINES")
        self.assertEqual(self.row(receipt_id).status, "DRAFT")

    def test_a_stale_revision_is_refused(self):
        receipt_id = self.create([self.line(self.shelf, 1)])
        self.update(receipt_id, [self.line(self.shelf, 2)])
        self.assertEqual(
            self.refusal(
                receiving.update_receipt,
                receipt_id=receipt_id,
                revision=1,
                header=self.header(),
                lines=[self.line(self.shelf, 3)],
            ),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refusal(receiving.post_receipt, receipt_id=receipt_id, revision=1),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refusal(receiving.discard_receipt, receipt_id=receipt_id, revision=1),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refusal(receiving.post_receipt, receipt_id=str(uuid4()), revision=1),
            "RECEIPT_NOT_FOUND",
        )
        self.assertEqual(self.lines_of(receipt_id)[0].quantity, 2)

    def test_a_posted_receipt_refuses_every_change(self):
        receipt_id = self.create([self.line(self.shelf, 1)])
        self.post_receipt(receipt_id)
        self.assertEqual(
            self.refusal(
                receiving.update_receipt,
                receipt_id=receipt_id,
                revision=2,
                header=self.header(),
                lines=[self.line(self.shelf, 3)],
            ),
            "RECEIPT_NOT_DRAFT",
        )
        self.assertEqual(
            self.refusal(receiving.discard_receipt, receipt_id=receipt_id, revision=2),
            "RECEIPT_NOT_DRAFT",
        )
        self.assertEqual(self.balance(self.shelf), 1)


class ReceivingValidationTests(ReceivingCase):
    def test_invalid_input_is_refused_with_a_reason(self):
        tomorrow = (self.today() + datetime.timedelta(days=1)).isoformat()
        other_org = Organization.objects.create(name="Other Agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=other_org, email="synthetic.stranger@example.org", display_name="X"
        )
        for quantity in (0, -1, "3", True, 1.5, 10_000_001):
            with self.subTest(quantity=quantity):
                self.assertEqual(
                    self.create_refusal([self.line(self.shelf, quantity)]), "INVALID_QUANTITY"
                )
        for header, code in (
            ({"received_on": tomorrow}, "RECEIVED_ON_IN_FUTURE"),
            ({"received_on": "15/12/2026"}, "INVALID_RECEIVED_ON"),
            ({"supplier_id": None}, "SUPPLIER_REQUIRED"),
            ({"supplier_id": str(uuid4())}, "SUPPLIER_NOT_FOUND"),
            ({"source_text": "Also a donor"}, "INVALID_SOURCE_TEXT"),
            ({"source_type": "OTHER"}, "SUPPLIER_NOT_ALLOWED"),
            ({"source_type": "OTHER", "supplier_id": None}, "SOURCE_TEXT_REQUIRED"),
            (
                {"source_type": "OTHER", "supplier_id": None, "source_text": "x" * 201},
                "INVALID_SOURCE_TEXT",
            ),
            ({"source_type": "GIFT"}, "INVALID_SOURCE_TYPE"),
            ({"receipt_type": "LOAN"}, "INVALID_RECEIPT_TYPE"),
            ({"reference": "x" * 101}, "INVALID_REFERENCE"),
            ({"reference": "bad\x00ref"}, "INVALID_REFERENCE"),
            ({"notes": "x" * 2001}, "INVALID_NOTES"),
            ({"receiver_id": str(stranger.pk)}, "RECEIVER_NOT_FOUND"),
            ({"unexpected": "x"}, "INVALID_RECEIPT"),
        ):
            with self.subTest(code=code, header=list(header)):
                self.assertEqual(self.create_refusal([self.line(self.shelf, 1)], **header), code)
        for line, code in (
            (self.line(self.shelf, 1, expiry=None), "EXPIRY_REQUIRED"),
            (self.line(self.shelf, 1, expiry="2001-01-01"), "STOCK_EXPIRED"),
            (self.line(self.shelf, 1, lot="L\n1"), "INVALID_LOT"),
            (self.line(self.shelf, 1, unit_cost="-1"), "INVALID_COST"),
            (self.line(str(uuid4()), 1), "LOCATION_NOT_FOUND"),
            (self.line(self.shelf, 1, item_id=str(uuid4())), "CATALOG_ITEM_NOT_FOUND"),
            (self.line(self.shelf, 1, destination_location_id=self.cabinet), "INVALID_LINE"),
            (self.line(self.shelf, 1, line_id=str(uuid4())), "INVALID_LINE"),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.create_refusal([line]), code)
        self.assertEqual(
            self.create_refusal([self.line(self.shelf, 1), self.line(self.shelf, 2)]),
            "DUPLICATE_STOCK_GROUP",
        )
        no_lots = self.create_item(internal_id="SYN-NOLOT", lot_policy="NOT_TRACKED")
        self.assertEqual(
            self.create_refusal([self.line(self.shelf, 1, item_id=no_lots)]), "LOT_NOT_TRACKED"
        )
        self.assertEqual(
            self.create_refusal(
                [self.line(self.shelf, 1)],
                source_type="OTHER",
                supplier_id=None,
                source_text="Donor\nTwo",
            ),
            "INVALID_SOURCE_TEXT",
        )
        self.assertFalse(InventoryReceipt.objects.exists())
        # Another source named in text is a valid source.
        donated = self.create(
            [self.line(self.shelf, 1)],
            source_type="OTHER",
            supplier_id=None,
            source_text="Synthetic county donation",
            receipt_type=self.type_ids["DONATION"],
        )
        self.assertEqual(self.row(donated).source_text, "Synthetic county donation")

    def test_inactive_items_retired_locations_and_inactive_suppliers_are_refused(self):
        item = CatalogItem.objects.get(pk=self.item_id)
        self.invoke(
            catalog.set_item_active, item_id=self.item_id, revision=item.revision, active=False
        )
        self.assertEqual(self.create_refusal([self.line(self.shelf, 1)]), "CATALOG_ITEM_INACTIVE")
        empty = self.location("Synthetic empty shelf")
        self.invoke(retire_location, location_id=empty)
        other = self.create_item(internal_id="SYN-OTHER")
        self.assertEqual(
            self.create_refusal([self.line(empty, 1, item_id=other)]), "LOCATION_RETIRED"
        )
        supplier = Supplier.objects.get(pk=self.supplier_id)
        self.invoke(
            suppliers.set_supplier_active,
            supplier_id=self.supplier_id,
            revision=supplier.revision,
            active=False,
        )
        self.assertEqual(
            self.create_refusal([self.line(self.shelf, 1, item_id=other)]), "SUPPLIER_INACTIVE"
        )

    def test_posting_revalidates_every_line_and_the_source(self):
        """LED-5: what was valid when saved is checked again when posted."""
        items = {
            name: self.create_item(internal_id=f"SYN-{name.upper()}")
            for name in ("expiry", "inactive", "unit", "location", "supplier")
        }
        box = self.add_unit(items["unit"], "box", 10)

        def stop_tracking_expiry():
            item = CatalogItem.objects.get(pk=items["expiry"])
            self.invoke(
                catalog.update_item,
                item_id=items["expiry"],
                revision=item.revision,
                values={**GLOVES, "internal_id": "SYN-EXPIRY", "expiry_policy": "NOT_TRACKED"},
            )

        def deactivate_item():
            item = CatalogItem.objects.get(pk=items["inactive"])
            self.invoke(
                catalog.set_item_active,
                item_id=items["inactive"],
                revision=item.revision,
                active=False,
            )

        def deactivate_supplier():
            supplier = Supplier.objects.get(pk=self.supplier_id)
            self.invoke(
                suppliers.set_supplier_active,
                supplier_id=self.supplier_id,
                revision=supplier.revision,
                active=False,
            )

        cases = (
            (
                stop_tracking_expiry,
                self.line(self.shelf, 1, item_id=items["expiry"]),
                "EXPIRY_NOT_TRACKED",
            ),
            (
                deactivate_item,
                self.line(self.shelf, 1, item_id=items["inactive"]),
                "CATALOG_ITEM_INACTIVE",
            ),
            (
                lambda: self.retire_unit(items["unit"], box),
                self.line(self.shelf, 1, item_id=items["unit"], unit_conversion_id=box),
                "UNIT_NOT_AVAILABLE",
            ),
            (
                lambda: self.invoke(retire_location, location_id=self.cabinet),
                self.line(self.cabinet, 1, item_id=items["location"]),
                "LOCATION_RETIRED",
            ),
            (
                deactivate_supplier,
                self.line(self.shelf, 1, item_id=items["supplier"]),
                "SUPPLIER_INACTIVE",
            ),
        )
        for change, line, code in cases:
            with self.subTest(code=code):
                receipt_id = self.create([line])
                change()
                self.assertEqual(self.post_refusal(receipt_id), code)
                self.assertEqual(self.row(receipt_id).status, "DRAFT")
        self.assertFalse(LedgerTransaction.objects.exists())
        self.assertEqual(self.stock_total(), 0)


class ReceivingPermissionTests(ReceivingCase):
    def test_drafting_discarding_and_posting_need_manage_stock_at_every_line_location(self):
        # An empty draft needs manage stock at one active location.
        with self.assertRaises(CommandDenied):
            self.create(actor=self.supervisor)
        self.allow("manage_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.create(
                [self.line(self.shelf, 1), self.line(self.cabinet, 1)], actor=self.supervisor
            )
        mine = self.create([self.line(self.shelf, 1)], actor=self.supervisor)
        self.assertEqual(self.row(mine).receiver_id, self.supervisor.pk)
        # A draft that also names the cabinet is out of reach: editing, discarding and posting.
        both = self.create([self.line(self.shelf, 2), self.line(self.cabinet, 2)])
        with self.assertRaises(CommandDenied):
            self.update(both, [self.line(self.shelf, 2)], actor=self.supervisor)
        with self.assertRaises(CommandDenied):
            self.invoke(receiving.discard_receipt, self.supervisor, receipt_id=both, revision=1)
        with self.assertRaises(CommandDenied):
            self.post_receipt(both, actor=self.supervisor)
        self.assertEqual(
            AuditEvent.objects.filter(outcome="DENIED", actor_user=self.supervisor).count(), 5
        )
        self.post_receipt(mine, actor=self.supervisor)
        self.assertEqual(self.balance(self.shelf), 1)
        self.allow("manage_stock", self.cabinet)
        self.post_receipt(both, actor=self.supervisor)
        self.assertEqual(self.balance(self.cabinet), 2)

    def test_a_cost_needs_financial_manage_and_others_keep_it_unchanged(self):
        self.allow("manage_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.create([self.line(self.shelf, 1, unit_cost="3")], actor=self.supervisor)
        costed = self.create([self.line(self.shelf, 4, unit_cost="3")])
        [line] = self.lines_of(costed)
        # Without financial rights the supervisor edits the quantity; the cost is kept.
        self.update(
            costed,
            [{**self.line(self.shelf, 6), "line_id": str(line.pk)}],
            actor=self.supervisor,
        )
        [line] = self.lines_of(costed)
        self.assertEqual((line.quantity, line.unit_cost), (6, Decimal("3.0000")))
        # The kept cost keeps its author but is stale: the quantity changed (issue #667).
        self.assertEqual((line.cost_author_id, line.cost_stale), (self.admin.pk, True))
        for unit_cost in ("4", None):
            with self.subTest(unit_cost=unit_cost), self.assertRaises(CommandDenied):
                self.update(
                    costed,
                    [{**self.line(self.shelf, 6, unit_cost=unit_cost), "line_id": str(line.pk)}],
                    actor=self.supervisor,
                )
        # Posting a costed line needs financial manage there too (CST-3).
        with self.assertRaises(CommandDenied):
            self.post_receipt(costed, actor=self.supervisor)
        self.allow("financial_manage", self.shelf)
        self.post_receipt(costed, actor=self.supervisor)
        self.assertEqual(CostLayer.objects.get().entered_unit_cost, Decimal("3.0000"))

    def test_removing_or_reidentifying_a_costed_line_needs_financial_manage(self):
        self.allow("manage_stock", self.shelf)
        self.allow("manage_stock", self.cabinet)
        costed = self.create([self.line(self.shelf, 4, unit_cost="3"), self.line(self.cabinet, 1)])
        first, second = self.lines_of(costed)
        keep_second = {**self.line(self.cabinet, 1), "line_id": str(second.pk)}
        for label, lines in (
            ("removed", [keep_second]),
            (
                "moved",
                [{**self.line(self.cabinet, 4, lot="L2"), "line_id": str(first.pk)}, keep_second],
            ),
            (
                "another item",
                [
                    {
                        **self.line(self.shelf, 4),
                        "item_id": self.create_item(name="Synthetic swabs", internal_id="SW-1"),
                        "line_id": str(first.pk),
                    },
                    keep_second,
                ],
            ),
        ):
            with self.subTest(label), self.assertRaises(CommandDenied):
                self.update(costed, lines, actor=self.supervisor)
        self.assertEqual(self.lines_of(costed)[0].unit_cost, Decimal("3.0000"))
        # An uncosted line is removed freely.
        self.update(
            costed,
            [{**self.line(self.shelf, 4), "line_id": str(first.pk)}],
            actor=self.supervisor,
        )
        [line] = self.lines_of(costed)
        self.assertEqual(line.unit_cost, Decimal("3.0000"))
        # With financial manage at the old location the costed line may be removed.
        self.allow("financial_manage", self.shelf)
        self.update(costed, [self.line(self.cabinet, 1)], actor=self.supervisor)
        self.assertIsNone(self.lines_of(costed)[0].unit_cost)

    def test_giving_a_cost_needs_financial_manage_even_when_it_matches(self):
        # A matching cost and a wrong one are denied alike, so a cost can't be probed.
        self.allow("manage_stock", self.shelf)
        costed = self.create([self.line(self.shelf, 4, unit_cost="3")])
        [line] = self.lines_of(costed)
        outcomes = []
        for unit_cost in ("3", "3.0000", "4", None):
            with self.subTest(unit_cost=unit_cost), self.assertRaises(CommandDenied) as caught:
                self.update(
                    costed,
                    [{**self.line(self.shelf, 4, unit_cost=unit_cost), "line_id": str(line.pk)}],
                    actor=self.supervisor,
                )
            outcomes.append(type(caught.exception))
        self.assertEqual(len(set(outcomes)), 1)
        reasons = set(
            AuditEvent.objects.filter(
                action="INVENTORY_RECEIPT_UPDATE", outcome="DENIED", actor_user=self.supervisor
            ).values_list("reason_code", flat=True)
        )
        self.assertEqual(len(reasons), 1)
        self.assertEqual(self.row(costed).revision, 1)

    def test_receivers_never_add_suppliers(self):
        # Owner decision 2026-12-16: only catalog managers add suppliers (CAT-8).
        self.allow("manage_stock", self.shelf)
        values = {"name": "Synthetic dock supplier"}
        with self.assertRaises(CommandDenied):
            self.invoke(suppliers.create_supplier, self.supervisor, values=values)
        self.assertFalse(Supplier.objects.filter(name=values["name"]).exists())


class ReceivingHistoryTests(ReceivingCase):
    def events(self, receipt_id):
        return list(
            InventoryReceiptEvent.objects.filter(receipt_id=receipt_id).order_by("sequence")
        )

    def audit(self, action, receipt_id):
        return AuditEvent.objects.get(action=action, outcome="SUCCEEDED", target_id=receipt_id)

    def test_each_command_appends_one_event_with_the_receipt_after_it(self):
        receipt_id = self.create([self.line(self.shelf, 4, unit_cost="3")])
        [created] = self.events(receipt_id)
        self.assertEqual((created.sequence, created.event_type), (1, "CREATED"))
        self.assertEqual(created.actor_user, self.admin)
        snapshot = created.snapshot
        self.assertEqual((snapshot["status"], snapshot["revision"]), ("DRAFT", 1))
        self.assertEqual(snapshot["reference"], "PO-1")
        [line] = snapshot["lines"]
        self.assertEqual((line["quantity"], line["unit_cost"]), (4, "3.0000"))
        self.assertEqual(line["location_id"], self.shelf)
        audit = self.audit("INVENTORY_RECEIPT_CREATE", receipt_id)
        self.assertIsNone(audit.prior_snapshot)
        self.assertEqual((line["cost_author"], line["cost_stale"]), (str(self.admin.pk), False))
        # The audit snapshot is the same receipt without costs or their lineage (CST-3); it
        # names the cost author (issue #667).
        without = {
            **snapshot,
            "lines": [{k: v for k, v in line.items() if k not in ("unit_cost", "cost_stale")}],
        }
        self.assertEqual(audit.new_snapshot, {"schema_version": 1, "values": without})
        self.assertNotIn("unit_cost", str(audit.new_snapshot))

        self.update(receipt_id, [self.line(self.shelf, 5, unit_cost="3.5")], reference="PO-2")
        events = self.events(receipt_id)
        self.assertEqual([event.event_type for event in events], ["CREATED", "UPDATED"])
        updated = events[1].snapshot
        self.assertEqual((updated["revision"], updated["reference"]), (2, "PO-2"))
        self.assertEqual(updated["lines"][0]["unit_cost"], "3.5000")
        audit = self.audit("INVENTORY_RECEIPT_UPDATE", receipt_id)
        self.assertEqual(audit.prior_snapshot["values"], without)
        self.assertEqual(audit.new_snapshot["values"]["lines"][0]["quantity"], 5)
        self.assertNotIn("unit_cost", str(audit.new_snapshot))

        transaction_id = self.post_receipt(receipt_id)["transaction_id"]
        posted = self.events(receipt_id)[2]
        self.assertEqual((posted.sequence, posted.event_type), (3, "POSTED"))
        self.assertEqual(posted.snapshot["status"], "POSTED")
        self.assertEqual(posted.snapshot["posted_transaction_id"], transaction_id)
        self.assertEqual(posted.recorded_at, self.row(receipt_id).posted_at)
        self.assertEqual(
            self.audit("INVENTORY_RECEIPT_POST", receipt_id).prior_snapshot["values"]["revision"],
            2,
        )

        discarded = self.create([self.line(self.cabinet, 1)])
        self.invoke(receiving.discard_receipt, receipt_id=discarded, revision=1)
        self.assertEqual(
            [
                (event.sequence, event.event_type, event.snapshot["status"])
                for event in self.events(discarded)
            ],
            [(1, "CREATED", "DRAFT"), (2, "DISCARDED", "DISCARDED")],
        )
        # A refused or denied command appends nothing.
        with self.assertRaises((CommandDenied, CommandRefused)):
            self.update(discarded, [], actor=self.supervisor)
        self.assertEqual(InventoryReceiptEvent.objects.count(), 5)

    def test_the_database_binds_an_event_to_the_receipt_as_its_command_left_it(self):
        receipt_id = self.create(
            [self.line(self.shelf, 4, unit_cost="3"), self.line(self.cabinet, 1)]
        )
        [created] = self.events(receipt_id)
        # An update whose event is withheld, so its command can be given one by hand.
        with mock.patch.object(receiving, "_write_event"):
            self.update(
                receipt_id,
                [self.line(self.shelf, 5, unit_cost="3.5"), self.line(self.cabinet, 2)],
                reference="PO-2",
            )
        command = CommandReceipt.objects.get(command_type="INVENTORY_RECEIPT_UPDATE")
        row = self.row(receipt_id)
        good = receiving.snapshot(row, self.lines_of(receipt_id), costs=True)

        def insert(snapshot, sequence=2, target=receipt_id):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO inventory_receipt_event (id, organization_id, receipt_id, "
                    "command_id, actor_user_id, actor_roles_at_time, actor_custom_roles_at_time, "
                    "sequence, event_type, snapshot, recorded_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, '[]', %s, 'UPDATED', %s, %s)",
                    [
                        str(uuid4()),
                        str(self.org.pk),
                        target,
                        str(command.pk),
                        str(self.admin.pk),
                        json.dumps(created.actor_roles_at_time),
                        sequence,
                        json.dumps(snapshot),
                        command.recorded_at.astimezone(datetime.UTC).replace(tzinfo=None),
                    ],
                )

        def forged(change):
            value = copy.deepcopy(good)
            change(value)
            return value

        cases = {
            "header field": (
                forged(lambda s: s.update(reference="PO-forged")),
                "does not match its receipt",
            ),
            "missing header key": (
                forged(lambda s: s.pop("notes")),
                "does not match its receipt",
            ),
            "line quantity": (
                forged(lambda s: s["lines"][0].update(quantity=6)),
                "lines do not match",
            ),
            "line cost": (
                forged(lambda s: s["lines"][0].update(unit_cost="9.9900")),
                "lines do not match",
            ),
            "hidden cost": (
                forged(lambda s: s["lines"][0].update(unit_cost=None)),
                "lines do not match",
            ),
            "missing line": (forged(lambda s: s["lines"].pop()), "lines do not match"),
            "extra line": (
                forged(lambda s: s["lines"].append({**s["lines"][1], "line_number": 3})),
                "lines do not match",
            ),
            "lines out of order": (
                forged(lambda s: s["lines"].reverse()),
                "lines do not match",
            ),
        }
        for label, (snapshot, message) in cases.items():
            with self.subTest(label), self.assertRaisesRegex(DatabaseError, message):
                insert(snapshot)
        self.assertEqual(len(self.events(receipt_id)), 1)
        # A command for this receipt cannot attribute an event to another receipt, even
        # with that receipt's own true snapshot.
        other = self.create([self.line(self.shelf, 1)])
        theirs = receiving.snapshot(self.row(other), self.lines_of(other), costs=True)
        with self.assertRaisesRegex(DatabaseError, "attribution mismatch"):
            insert(theirs, target=other)
        self.assertEqual(len(self.events(other)), 1)
        # The true snapshot is accepted, once: one command writes one event.
        insert(good)
        self.assertEqual(self.events(receipt_id)[1].snapshot, good)
        # A second event of the same command passes the trigger and fails the unique key.
        with self.assertRaisesRegex(DatabaseError, "inv_receipt_evt_command|Duplicate"):
            insert(good, sequence=3)
        self.assertEqual(len(self.events(receipt_id)), 2)

    def test_the_database_binds_a_receipt_transaction_to_its_posting_command(self):
        receipt_id = self.create([self.line(self.shelf, 4)])
        self.post_receipt(receipt_id)
        posted = self.row(receipt_id)
        command = CommandReceipt.objects.get(command_type="INVENTORY_RECEIPT_POST")
        self.assertEqual(
            str(command.response_body["transaction_id"]), str(posted.posted_transaction_id)
        )
        # A copy of the posted transaction under a new id carries the posting command's
        # actor, time and command id, but is not the transaction that command reported.
        columns = ", ".join(
            f"`{field.column}`"
            for field in LedgerTransaction._meta.concrete_fields
            if field.column != "id"
        )
        with self.assertRaisesRegex(
            DatabaseError, "ledger transaction receipt attribution mismatch"
        ):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    f"INSERT INTO ledger_transaction (`id`, {columns}) "  # noqa: S608 (model columns)
                    f"SELECT %s, {columns} FROM ledger_transaction WHERE id=%s",
                    [str(uuid4()), str(posted.posted_transaction_id)],
                )
        self.assertEqual(LedgerTransaction.objects.filter(command=command).count(), 1)

    def test_the_database_refuses_changing_or_deleting_an_event(self):
        receipt_id = self.create([self.line(self.shelf, 4, unit_cost="3")])
        for sql in (
            "UPDATE inventory_receipt_event SET snapshot='{}' WHERE receipt_id=%s",
            "UPDATE inventory_receipt_event SET sequence=9 WHERE receipt_id=%s",
            "DELETE FROM inventory_receipt_event WHERE receipt_id=%s",
        ):
            with self.subTest(sql=sql[:40]), self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql, [receipt_id])
        [event] = self.events(receipt_id)
        self.assertEqual(event.snapshot["lines"][0]["unit_cost"], "3.0000")
        # An event must come from its receipt command.
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryReceiptEvent.objects.create(
                organization=self.org,
                receipt_id=receipt_id,
                command=event.command,
                actor_user=self.admin,
                sequence=2,
                event_type="UPDATED",
                snapshot=event.snapshot,
                recorded_at=event.recorded_at,
            )


class ReceivingDatabaseTests(ReceivingCase):
    def test_the_database_freezes_posted_receipts_and_their_lines(self):
        receipt_id = self.create([self.line(self.shelf, 2)])
        self.post_receipt(receipt_id)
        discarded = self.create([self.line(self.cabinet, 2)])
        self.invoke(receiving.discard_receipt, receipt_id=discarded, revision=1)
        for sql, target in (
            ("UPDATE inventory_receipt_line SET quantity=9 WHERE receipt_id=%s", receipt_id),
            ("DELETE FROM inventory_receipt_line WHERE receipt_id=%s", receipt_id),
            ("UPDATE inventory_receipt SET notes='x', revision=revision+1 WHERE id=%s", receipt_id),
            (
                "UPDATE inventory_receipt SET status='DRAFT', posted_transaction_id=NULL, "
                "posted_at=NULL, revision=revision+1 WHERE id=%s",
                receipt_id,
            ),
            ("DELETE FROM inventory_receipt WHERE id=%s", receipt_id),
            ("UPDATE inventory_receipt_line SET quantity=9 WHERE receipt_id=%s", discarded),
            (
                "UPDATE inventory_receipt SET status='DRAFT', revision=revision+1 WHERE id=%s",
                discarded,
            ),
        ):
            with self.subTest(sql=sql[:60]), self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql, [target])
        self.assertEqual(self.lines_of(receipt_id)[0].quantity, 2)
        self.assertEqual(self.row(receipt_id).status, "POSTED")

    def test_the_database_posts_a_receipt_only_with_its_own_transaction(self):
        other = self.post("RECEIPT", [self.line(self.shelf, 2)])
        receipt_id = self.create([self.line(self.shelf, 2)])
        posted_at = LedgerTransaction.objects.get(pk=other).recorded_at
        # A matching transaction posted by another command is not this receipt's posting.
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE inventory_receipt SET status='POSTED', posted_transaction_id=%s, "
                "posted_at=%s, revision=revision+1 WHERE id=%s",
                [other, posted_at, receipt_id],
            )
        # A receipt starts as a draft.
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryReceipt.objects.create(
                organization=self.org,
                status="DISCARDED",
                source_type="OTHER",
                source_text="Synthetic",
                receipt_type_id=self.type_ids["OTHER"],
                received_on=self.today(),
                receiver=self.admin,
                created_by=self.admin,
                created_at=posted_at,
            )
        self.assertEqual(self.row(receipt_id).status, "DRAFT")

    def test_a_receipt_is_inserted_only_by_its_create_command_its_creator_and_time(self):
        # Issue #684: the header's creator and creation time are its create command's actor and
        # recorded_at, and the update trigger keeps them.
        refused = "a new receipt needs its create command"

        def insert(receipt_id, created_by, created_at):
            InventoryReceipt.objects.create(
                id=receipt_id,
                organization=self.org,
                source_type="OTHER",
                source_text="Synthetic donor",
                receipt_type_id=self.type_ids["OTHER"],
                received_on=self.today(),
                receiver=self.admin,
                created_by=created_by,
                created_at=created_at,
            )

        def in_flight(user):
            receipt_id = new_id()
            command = create_command_in_flight(
                organization=self.org,
                user=user,
                command_type="INVENTORY_RECEIPT_CREATE",
                response_body={"receipt_id": receipt_id},
            )
            return receipt_id, command

        # No command: the header is refused, after the draft and receipt type checks.
        with self.assertRaisesMessage(DatabaseError, refused), transaction.atomic():
            insert(new_id(), self.admin, timezone.now())
        # Under a running create command, another creator of the same agency, another time,
        # another id or another command type's receipt is refused.
        for label, change in (
            ("another creator", lambda r, c: (r, self.crew, c.recorded_at)),
            (
                "another time",
                lambda r, c: (r, self.admin, c.recorded_at + datetime.timedelta(seconds=1)),
            ),
            ("another id", lambda r, c: (new_id(), self.admin, c.recorded_at)),
        ):
            with (
                self.subTest(label),
                self.assertRaisesMessage(DatabaseError, refused),
                transaction.atomic(),
            ):
                receipt_id, command = in_flight(self.admin)
                insert(*change(receipt_id, command))
        with self.assertRaisesMessage(DatabaseError, refused), transaction.atomic():
            receipt_id = new_id()
            command = create_command_in_flight(
                organization=self.org,
                user=self.admin,
                command_type="INVENTORY_RECEIPT_UPDATE",
                response_body={"receipt_id": receipt_id},
            )
            insert(receipt_id, self.admin, command.recorded_at)
        # The command's own id, actor and time are accepted.
        with transaction.atomic():
            receipt_id, command = in_flight(self.crew)
            insert(receipt_id, self.crew, command.recorded_at)
        row = self.row(receipt_id)
        self.assertEqual((row.created_by_id, row.created_at), (self.crew.pk, command.recorded_at))
        # The create command still writes its header.
        created = self.create([self.line(self.shelf, 1)])
        row = self.row(created)
        command = CommandReceipt.objects.get(
            command_type="INVENTORY_RECEIPT_CREATE", response_body__receipt_id=created
        )
        self.assertEqual(
            (row.created_by_id, row.created_at), (command.actor_user_id, command.recorded_at)
        )

    def test_draft_lines_change_only_while_draft(self):
        receipt_id = self.create([self.line(self.shelf, 2)])
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE inventory_receipt_line SET quantity=3 WHERE receipt_id=%s", [receipt_id]
            )
        self.assertEqual(self.lines_of(receipt_id)[0].quantity, 3)
        self.assertEqual(self.stock_total(), 0)


class ReceivingPageTests(ReceivingCase):
    def call(self, view, user, method="get", data=None, **kwargs):
        factory = RequestFactory()
        path = "/inventory/receipts/"
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def form(self, rows, **header):
        data = {
            **{key: value or "" for key, value in self.header(**header).items()},
            "row_count": str(len(rows)),
        }
        for index, row in enumerate(rows):
            for field, value in row.items():
                data[f"line-{index}-{field}"] = value
        return data

    def test_human_item_labels_need_no_catalog_access(self):
        self.allow("manage_stock", self.shelf)

        page = self.call(receipt_new, self.supervisor)

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Synthetic exam glove")
        self.assertNotContains(page, "GLV-1")

    def test_a_saved_ambiguous_item_stays_selected_in_its_draft(self):
        self.allow("manage_stock", self.shelf)
        duplicate = self.create_item(internal_id="GLV-2")
        draft = self.create([self.line(self.shelf, 2)])
        [line] = self.lines_of(draft)

        page = self.call(receipt_detail, self.admin, receipt_id=draft)

        self.assertContains(page, "current draft item with an ambiguous label")
        self.assertContains(page, f'value="{self.item_id}" selected')
        self.assertNotContains(page, f'value="{duplicate}"')
        saved = self.call(
            receipt_detail,
            self.admin,
            "post",
            {
                **self.form(
                    [
                        {
                            "id": str(line.pk),
                            "target": self.item_id,
                            "quantity": "3",
                            "location": self.shelf,
                            "lot": "L1",
                            "expiry": LATER,
                        }
                    ]
                ),
                "action": "save",
                "revision": "1",
            },
            receipt_id=draft,
        )
        self.assertEqual(saved.status_code, 302)
        [line] = self.lines_of(draft)
        self.assertEqual((str(line.item_id), line.quantity), (self.item_id, 3))

    def test_the_list_and_pages_show_only_what_the_user_may_see(self):
        response = self.call(receipt_list, self.supervisor)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_RECEIPTS", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertEqual(self.call(receipt_new, self.supervisor).status_code, 403)
        draft = self.create([self.line(self.shelf, 1)])
        posted = self.create([self.line(self.shelf, 2, unit_cost="7.25")])
        self.post_receipt(posted)
        hidden = self.create([self.line(self.cabinet, 2)])
        self.post_receipt(hidden)
        # IAZ-5: without a right the receipt is absent, not redacted.
        for receipt_id in (draft, posted, hidden):
            with self.subTest(receipt_id=receipt_id), self.assertRaises(Http404):
                self.call(receipt_detail, self.supervisor, receipt_id=receipt_id)
        self.allow("view_stock", self.shelf)
        listed = self.call(receipt_list, self.supervisor, data={"show": "posted"})
        self.assertContains(listed, f"/inventory/receipts/{posted}/")
        self.assertNotContains(listed, hidden)
        self.assertNotContains(self.call(receipt_list, self.supervisor), draft)
        with self.assertRaises(Http404):
            self.call(receipt_detail, self.supervisor, receipt_id=draft)
        page = self.call(receipt_detail, self.supervisor, receipt_id=posted)
        self.assertContains(page, "Synthetic Medical Supply")
        # IAZ-2, CST-3: no cost and no sign of one without financial view.
        self.assertNotIn("7.25", page_text(page))
        self.assertNotContains(page, "Cost per unit")
        self.assertNotContains(page, "Post the receipt")
        self.allow("financial_view", self.shelf)
        self.assertContains(self.call(receipt_detail, self.supervisor, receipt_id=posted), "7.2500")
        self.allow("manage_stock", self.shelf)
        self.assertContains(
            self.call(receipt_list, self.supervisor), f"/inventory/receipts/{draft}/"
        )
        editor = self.call(receipt_detail, self.supervisor, receipt_id=draft)
        self.assertContains(editor, "Post the receipt")
        # Only catalog managers add suppliers; receivers never do (CAT-8, owner 2026-12-16).
        self.assertNotContains(editor, "Add a supplier")
        self.assertContains(
            self.call(receipt_detail, self.admin, receipt_id=draft), "Add a supplier"
        )

    def test_a_manage_only_receiver_sees_the_posted_receipt(self):
        # IAZ-1, IAZ-4 (issue #686): manage stock includes view stock at the same location.
        self.allow("manage_stock", self.shelf)
        posted = self.create([self.line(self.shelf, 2)], actor=self.supervisor)
        self.post_receipt(posted, actor=self.supervisor)
        hidden = self.create([self.line(self.cabinet, 2)])
        self.post_receipt(hidden)
        listed = self.call(receipt_list, self.supervisor, data={"show": "posted"})
        self.assertContains(listed, f"/inventory/receipts/{posted}/")
        self.assertNotContains(listed, hidden)
        page = self.call(receipt_detail, self.supervisor, receipt_id=posted)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Synthetic Medical Supply")
        with self.assertRaises(Http404):
            self.call(receipt_detail, self.supervisor, receipt_id=hidden)

    def test_a_view_deny_hides_a_receipt_from_a_manager_and_refuses_receiving_there(self):
        # Owner-decided 2026-12-16 (SPEC 18.3.0, #686): an explicit view-stock deny wins.
        self.allow("manage_stock")
        posted = self.create([self.line(self.shelf, 2)])
        self.post_receipt(posted)
        self.assertEqual(
            self.call(receipt_detail, self.supervisor, receipt_id=posted).status_code, 200
        )
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="view_stock",
                location_id=self.shelf,
                effect="DENY",
                **self.context(self.admin),
            )
        with self.assertRaises(Http404):
            self.call(receipt_detail, self.supervisor, receipt_id=posted)
        with self.assertRaises(CommandDenied):
            self.create([self.line(self.shelf, 1)], actor=self.supervisor)
        self.create([self.line(self.cabinet, 1)], actor=self.supervisor)

    def test_a_receiver_drafts_saves_and_posts_from_the_pages(self):
        new = self.call(receipt_new, self.admin)
        self.assertContains(new, 'name="row_count" value="5"')
        more = self.call(receipt_new, self.admin, "post", {**self.form([]), "action": "more"})
        self.assertContains(more, 'name="row_count" value="5"')
        row = {
            "target": self.item_id,
            "quantity": "4",
            "location": self.shelf,
            "lot": "L1",
            "expiry": LATER,
            "cost": "1.5",
            "cost_shown": "1",
        }
        blank = dict.fromkeys(row, "")
        created = self.call(
            receipt_new, self.admin, "post", {**self.form([row, blank]), "action": "save"}
        )
        self.assertEqual(created.status_code, 302)
        receipt = InventoryReceipt.objects.get()
        [line] = self.lines_of(receipt.pk)
        self.assertEqual((line.quantity, line.unit_cost), (4, Decimal("1.5000")))
        refused = self.call(
            receipt_detail,
            self.admin,
            "post",
            {
                **self.form([{**row, "id": str(line.pk), "quantity": "0"}]),
                "action": "save",
                "revision": "1",
            },
            receipt_id=str(receipt.pk),
        )
        self.assertContains(refused, "whole number greater than zero", status_code=409)
        posted = self.call(
            receipt_detail,
            self.admin,
            "post",
            {"action": "post", "revision": "1"},
            receipt_id=str(receipt.pk),
        )
        self.assertEqual(posted.status_code, 302)
        self.assertEqual(self.row(receipt.pk).status, "POSTED")
        self.assertEqual(self.balance(self.shelf), 4)
        again = self.call(
            receipt_detail,
            self.admin,
            "post",
            {"action": "discard", "revision": "2"},
            receipt_id=str(receipt.pk),
        )
        self.assertEqual(again.status_code, 403)

    def test_the_history_shows_costs_only_with_financial_view(self):
        receipt_id = self.create([self.line(self.shelf, 2, unit_cost="7.25")])
        self.update(receipt_id, [self.line(self.shelf, 2, unit_cost="8.37")])
        self.post_receipt(receipt_id)
        self.allow("view_stock", self.shelf)
        page = self.call(receipt_detail, self.supervisor, receipt_id=receipt_id)
        self.assertContains(page, "History")
        self.assertContains(page, "3. Posted")
        for hidden in ("7.25", "8.37", "Cost per unit", "<td>Unknown</td>"):
            self.assertNotIn(hidden, page_text(page))
        self.allow("financial_view", self.shelf)
        page = self.call(receipt_detail, self.supervisor, receipt_id=receipt_id)
        self.assertContains(page, "7.2500")
        self.assertContains(page, "8.3700")

    def test_a_financial_viewer_sees_a_draft_cost_read_only(self):
        self.allow("manage_stock", self.shelf)
        self.allow("financial_view", self.shelf)
        draft = self.create([self.line(self.shelf, 2, unit_cost="7.25")])
        page = self.call(receipt_detail, self.supervisor, receipt_id=draft)
        self.assertContains(page, "7.2500")
        self.assertNotContains(page, 'name="line-0-cost"')
        self.assertNotContains(page, "cost_shown")
        self.assertNotContains(page, "cost_was")
        # Saving the page's own form sends no cost, so the cost is kept.
        [line] = self.lines_of(draft)
        row = {
            "id": str(line.pk),
            "target": self.item_id,
            "quantity": "3",
            "location": self.shelf,
            "lot": "L1",
            "expiry": LATER,
        }
        saved = self.call(
            receipt_detail,
            self.supervisor,
            "post",
            {**self.form([row]), "action": "save", "revision": "1"},
            receipt_id=draft,
        )
        self.assertEqual(saved.status_code, 302)
        [line] = self.lines_of(draft)
        self.assertEqual((line.quantity, line.unit_cost), (3, Decimal("7.2500")))
        # A manager there too gets the field.
        self.allow("financial_manage", self.shelf)
        page = self.call(receipt_detail, self.supervisor, receipt_id=draft)
        self.assertContains(page, 'name="line-0-cost"')

    def test_a_denied_post_of_a_costed_draft_says_nothing_about_costs(self):
        self.allow("manage_stock", self.shelf)
        draft = self.create([self.line(self.shelf, 2, unit_cost="7.25")])
        # Finance's cost alone would let a stock-only receiver post (#667, option B); a changed
        # quantity makes it stale, so posting needs financial manage again.
        [line] = self.lines_of(draft)
        self.update(
            draft,
            [{**self.line(self.shelf, 3), "line_id": str(line.pk)}],
            actor=self.supervisor,
        )
        response = self.call(
            receipt_detail,
            self.supervisor,
            "post",
            {"action": "post", "revision": str(self.row(draft).revision)},
            receipt_id=draft,
        )
        self.assertContains(response, "post this receipt", status_code=403)
        self.assertNotIn("cost", response.content.decode().lower())
        self.assertNotIn("7.25", page_text(response))
        self.assertEqual(self.row(draft).status, "DRAFT")

    def test_a_matching_cost_from_the_page_is_denied_like_a_wrong_one(self):
        self.allow("manage_stock", self.shelf)
        draft = self.create([self.line(self.shelf, 2, unit_cost="7.25")])
        [line] = self.lines_of(draft)
        responses = []
        for cost in ("7.25", "9"):
            row = {
                "id": str(line.pk),
                "target": self.item_id,
                "quantity": "2",
                "location": self.shelf,
                "lot": "L1",
                "expiry": LATER,
                "cost": cost,
                "cost_shown": "1",
            }
            responses.append(
                self.call(
                    receipt_detail,
                    self.supervisor,
                    "post",
                    {**self.form([row]), "action": "save", "revision": "1"},
                    receipt_id=draft,
                )
            )
        self.assertEqual([response.status_code for response in responses], [403, 403])
        # The bodies match apart from the per-render masked CSRF token.
        bodies = [
            re.sub(rb'name="csrfmiddlewaretoken" value="[^"]+"', b"", response.content)
            for response in responses
        ]
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(self.row(draft).revision, 1)

    def test_an_unknown_action_changes_nothing(self):
        row = {
            "target": self.item_id,
            "quantity": "4",
            "location": self.shelf,
            "lot": "L1",
            "expiry": LATER,
        }
        for action in ("", "bogus", "post"):
            with self.subTest(action=action):
                data = {**self.form([row])}
                if action:
                    data["action"] = action
                response = self.call(receipt_new, self.admin, "post", data)
                self.assertEqual(response.status_code, 400)
        self.assertFalse(InventoryReceipt.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action="INVENTORY_RECEIPT_CREATE").exists())
        draft = self.create([self.line(self.shelf, 1)])
        for action in ("", "bogus"):
            with self.subTest(action=action):
                data = {**self.form([row]), "revision": "1"}
                if action:
                    data["action"] = action
                response = self.call(receipt_detail, self.admin, "post", data, receipt_id=draft)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.row(draft).revision, 1)
        self.assertEqual(InventoryReceiptEvent.objects.filter(receipt_id=draft).count(), 1)
