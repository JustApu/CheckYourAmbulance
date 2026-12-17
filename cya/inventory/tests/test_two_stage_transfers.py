"""Two-stage transfers (SPEC 10.8 MOV-8, MOV-9; 10.5 IAZ-5; 18.4.1 OQ-108; issue #592)."""

import importlib
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.db.models import Sum
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse
from django.utils.html import escape

from cya.accounts.fields import new_id
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent
from cya.inventory import allocation, costs, returns, stock, transfers
from cya.inventory.commands import create_location, rename_location, retire_location
from cya.inventory.models import (
    InventoryReturnLine,
    InventoryTransfer,
    InventoryTransferPick,
    InventoryTransferReceipt,
    InventoryTransferReceiptLine,
    InventoryTransferShortfall,
    LedgerLine,
    LedgerTransaction,
    StockBalance,
    StorageLocation,
)
from cya.inventory.return_views import return_new
from cya.inventory.stock_views import stock_list
from cya.inventory.tests.test_ledger import LATER
from cya.inventory.tests.test_transfers import TransferCase
from cya.inventory.transfer_views import (
    DESTINATION_NOT_MANAGED,
    transfer_detail,
    transfer_list,
    transfer_new,
    transfer_receive,
)
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.shell.templatetags.station_time import utc_iso
from cya.testing.transfers import record_transfer

SOURCE_NAME = "Synthetic supply shelf"
DESTINATION_NAME = "Synthetic cabinet"
DISPATCH_NOTE = "Synthetic dispatch note"
STATUSES = ("DRAFT", "POSTED", "DISCARDED", "IN_TRANSIT", "RECEIVED", "CLOSED")


class TwoStageCase(TransferCase):
    """The admin manages everything. The supervisor manages and views stock at the shelf (the
    source) only; the receiver, a supply officer, at the cabinet (the destination) only."""

    def setUp(self):
        super().setUp()
        for permission in ("manage_stock", "view_stock"):
            self.allow(permission, self.shelf)
            self.allow(permission, self.cabinet, role="SUPPLY_OFFICER")
        self.receiver = self.make_user("receiver")
        self.grant(self.receiver, "SUPPLY_OFFICER")

    def two_stage(self, quantity=4, stock=None, actor=None, destination=None, **extra):
        """A two-stage draft of one line taking ``quantity`` from one group of the shelf."""
        group = self.stock(stock or quantity, **extra)
        transfer_id = self.tdraft(
            [self.tline(quantity, [self.pick(group, quantity)])],
            self.header(destination=destination, mode="TWO_STAGE", notes=DISPATCH_NOTE),
            actor,
        )
        return transfer_id

    def revision(self, transfer_id):
        return InventoryTransfer.objects.get(pk=transfer_id).revision

    def dispatch(self, transfer_id, actor=None):
        return self.invoke(
            transfers.dispatch_transfer,
            actor,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
        ).body

    def dispatched(self, quantity=4, stock=None, actor=None, **extra):
        transfer_id = self.two_stage(quantity, stock, actor or self.supervisor, **extra)
        self.dispatch(transfer_id, actor or self.supervisor)
        return transfer_id

    def picks_of(self, transfer_id):
        return list(
            InventoryTransferPick.objects.filter(line__transfer_id=transfer_id).order_by(
                "line__line_number", "pick_number"
            )
        )

    def receipt(self, transfer_id, quantities):
        return [
            {"pick_id": str(pick.pk), "quantity": quantity}
            for pick, quantity in zip(self.picks_of(transfer_id), quantities, strict=True)
        ]

    def receive(self, transfer_id, quantities, actor=None, notes=""):
        return self.invoke(
            transfers.receive_transfer,
            actor or self.receiver,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
            lines=self.receipt(transfer_id, quantities),
            notes=notes,
        ).body

    def close(self, transfer_id, actor=None, reason="Synthetic loss in transit"):
        return self.invoke(
            transfers.close_transfer,
            actor or self.receiver,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
            reason=reason,
        ).body

    def transit(self, transfer_id):
        return str(InventoryTransfer.objects.get(pk=transfer_id).transit_location_id)

    def agency_total(self):
        return StockBalance.objects.filter(item_id=self.item_id).aggregate(total=Sum("quantity"))[
            "total"
        ]


class TwoStageCommandTests(TwoStageCase):
    def test_dispatch_moves_the_stock_into_the_transfers_own_in_transit_location(self):
        transfer_id = self.two_stage(4, stock=10, actor=self.supervisor)
        body = self.dispatch(transfer_id, self.supervisor)
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual((row.mode, row.status, row.revision), ("TWO_STAGE", "IN_TRANSIT", 2))
        self.assertEqual(str(row.dispatch_transaction_id), body["transaction_id"])
        self.assertEqual(str(row.transit_location_id), body["transit_location_id"])
        self.assertIsNotNone(row.dispatched_at)
        transit = row.transit_location
        self.assertEqual(
            (transit.kind, transit.state, transit.parent_id, transit.name),
            ("IN_TRANSIT", "ACTIVE", None, transfers.transit_name(transfer_id)),
        )
        # LED-4: in transit the stock is the agency's, at neither end.
        self.assertEqual(
            (self.balance(self.shelf), self.balance(transit.pk), self.balance(self.cabinet)),
            (6, 4, None),
        )
        self.assertEqual(self.agency_total(), 10)
        txn = row.dispatch_transaction
        self.assertEqual(
            (txn.transaction_type, txn.command.command_type),
            ("TRANSFER", "INVENTORY_TRANSFER_DISPATCH"),
        )
        self.assertEqual(
            sorted(
                (str(line.location_id), str(line.counterpart_location_id), line.base_quantity)
                for line in LedgerLine.objects.filter(ledger_transaction=txn)
            ),
            sorted([(str(transit.pk), self.shelf, 4), (self.shelf, str(transit.pk), -4)]),
        )
        self.assertEqual(self.events(transfer_id), ["CREATED", "DISPATCHED"])

    def test_mov8_partial_receipts_then_the_rest_keep_lot_expiry_and_cost(self):
        transfer_id = self.dispatched(4, unit_cost="2.50")
        transit = self.transit(transfer_id)
        first = self.receive(transfer_id, [1], notes="Synthetic first box")
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual((row.status, row.revision), ("IN_TRANSIT", 3))
        (pick,) = self.picks_of(transfer_id)
        self.assertEqual(
            (transfers.received_quantity(pick), transfers.remaining_quantity(pick)), (1, 3)
        )
        self.assertEqual((self.balance(transit), self.balance(self.cabinet)), (3, 1))
        self.assertEqual(
            costs.group_value(self.group(location_id=self.cabinet)).rounded, Decimal("2.50")
        )
        self.receive(transfer_id, [3])
        row.refresh_from_db()
        self.assertEqual((row.status, row.revision), ("RECEIVED", 4))
        self.assertIsNotNone(row.closed_at)
        # The command that emptied the in-transit location retired it.
        self.assertEqual(StorageLocation.objects.get(pk=transit).state, "RETIRED")
        self.assertEqual((self.balance(transit), self.balance(self.cabinet)), (0, 4))
        self.assertEqual(
            costs.group_value(self.group(location_id=self.cabinet)).rounded, Decimal("10.00")
        )
        self.assertEqual(self.agency_total(), 4)
        receipts = list(
            InventoryTransferReceipt.objects.filter(transfer_id=transfer_id).order_by(
                "receipt_number"
            )
        )
        self.assertEqual([r.receipt_number for r in receipts], [1, 2])
        self.assertEqual(str(receipts[0].pk), first["receipt_id"])
        self.assertEqual(str(receipts[0].ledger_transaction_id), first["transaction_id"])
        self.assertEqual(receipts[0].notes, "Synthetic first box")
        self.assertEqual(
            [
                line.quantity
                for line in InventoryTransferReceiptLine.objects.filter(
                    receipt__transfer_id=transfer_id
                ).order_by("receipt__receipt_number")
            ],
            [1, 3],
        )
        for found in receipts:
            txn = found.ledger_transaction
            self.assertEqual(
                (txn.transaction_type, txn.command.command_type, txn.actor_user_id),
                ("TRANSFER", "INVENTORY_TRANSFER_RECEIVE", self.receiver.pk),
            )
        self.assertEqual(
            self.events(transfer_id), ["CREATED", "DISPATCHED", "RECEIVED", "RECEIVED"]
        )

    def test_mov8_closing_short_writes_off_the_rest_with_a_discrepancy_per_group(self):
        first = self.dated(20, "FIRST")
        later = self.dated(40, "LATER")
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 3, **first), self.line(self.shelf, 2, **later)],
        )
        picks = [self.pick(self.group(**first), 3), self.pick(self.group(**later), 2)]
        transfer_id = self.tdraft(
            [self.tline(5, picks)], self.header(mode="TWO_STAGE"), self.supervisor
        )
        self.dispatch(transfer_id, self.supervisor)
        transit = self.transit(transfer_id)
        # The first group arrives in part, the second not at all.
        self.receive(transfer_id, [1, 0])
        self.assertEqual(
            self.refusal(
                transfers.close_transfer,
                self.receiver,
                transfer_id=transfer_id,
                revision=self.revision(transfer_id),
                reason="  ",
            ),
            "CLOSE_REASON_REQUIRED",
        )
        body = self.close(transfer_id, reason="Synthetic box lost on the way")
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual(
            (row.status, row.close_reason), ("CLOSED", "Synthetic box lost on the way")
        )
        self.assertEqual(StorageLocation.objects.get(pk=transit).state, "RETIRED")
        txn = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(
            (txn.transaction_type, txn.command.command_type),
            ("TRANSIT_SHORTFALL", "INVENTORY_TRANSFER_CLOSE"),
        )
        self.assertEqual(
            sorted(
                (str(line.location_id), line.counterpart_location_id, line.base_quantity)
                for line in LedgerLine.objects.filter(ledger_transaction=txn)
            ),
            [(transit, None, -2), (transit, None, -2)],
        )
        shortfalls = {
            row.pick.balance.lot: row
            for row in InventoryTransferShortfall.objects.filter(
                transfer_id=transfer_id
            ).select_related("pick__balance", "discrepancy")
        }
        self.assertEqual(
            {lot: row.quantity for lot, row in shortfalls.items()}, {"FIRST": 2, "LATER": 2}
        )
        for lot, shortfall in shortfalls.items():
            with self.subTest(lot=lot):
                found = shortfall.discrepancy
                self.assertEqual(
                    (found.kind, str(found.location_id), found.quantity),
                    ("TRANSFER_SHORT", self.cabinet, 2),
                )
                self.assertEqual(found.source_transaction_id, txn.pk)
                self.assertNotIn(SOURCE_NAME, found.summary)
        self.assertEqual(self.balance(self.cabinet, **first), 1)
        self.assertEqual(self.agency_total(), 1)
        self.assertEqual(self.events(transfer_id), ["CREATED", "DISPATCHED", "RECEIVED", "CLOSED"])
        # Nothing more can happen to it.
        self.assertEqual(
            self.refusal(
                transfers.close_transfer,
                self.receiver,
                transfer_id=transfer_id,
                revision=self.revision(transfer_id),
                reason="Again",
            ),
            "TRANSFER_NOT_IN_TRANSIT",
        )

    def test_mov8_dispatch_needs_the_source_and_receipt_the_destination(self):
        group = self.stock(4)
        lines = [self.tline(1, [self.pick(group, 1)])]
        # A source-only user may move stock now only to a destination they manage, but may
        # dispatch in two stages to any active location of the agency.
        with self.assertRaises(CommandDenied):
            self.tdraft(lines, self.header(), self.supervisor)
        draft = self.tdraft(lines, self.header(mode="TWO_STAGE"), self.supervisor)
        # A destination-only user may neither draft nor dispatch from the source.
        with self.assertRaises(CommandDenied):
            self.tdraft(lines, self.header(mode="TWO_STAGE"), self.receiver)
        with self.assertRaises(CommandDenied):
            self.dispatch(draft, self.receiver)
        self.dispatch(draft, self.supervisor)
        # The dispatcher may not receive it: without view stock at both ends it is absent.
        self.assertEqual(
            self.refusal(
                transfers.receive_transfer,
                self.supervisor,
                transfer_id=draft,
                revision=2,
                lines=self.receipt(draft, [1]),
            ),
            "TRANSFER_NOT_FOUND",
        )
        # A user who may see it but not manage stock at the destination is denied.
        self.allow("view_stock", self.cabinet)
        with self.assertRaises(CommandDenied):
            self.receive(draft, [1], self.supervisor)
        self.receive(draft, [1])
        self.assertEqual(InventoryTransfer.objects.get(pk=draft).status, "RECEIVED")
        self.assertEqual(self.balance(self.cabinet), 1)

    def test_the_mode_decides_which_command_finishes_a_draft(self):
        group = self.stock(4)
        lines = [self.tline(1, [self.pick(group, 1)])]
        self.assertEqual(
            self.refusal(transfers.create_transfer, header=self.header(mode="LATER"), lines=lines),
            "INVALID_TRANSFER_MODE",
        )
        two_stage = self.tdraft(lines, self.header(mode="TWO_STAGE"))
        immediate = self.tdraft(lines)
        self.assertEqual(
            self.refusal(transfers.post_transfer, transfer_id=two_stage, revision=1),
            "TRANSFER_IS_TWO_STAGE",
        )
        self.assertEqual(
            self.refusal(transfers.dispatch_transfer, transfer_id=immediate, revision=1),
            "TRANSFER_NOT_TWO_STAGE",
        )
        self.assertEqual(
            self.refusal(
                transfers.receive_transfer,
                transfer_id=two_stage,
                revision=1,
                lines=self.receipt(two_stage, [1]),
            ),
            "TRANSFER_NOT_IN_TRANSIT",
        )
        self.assertEqual(
            self.refusal(transfers.dispatch_transfer, transfer_id=two_stage, revision=7),
            "STALE_REVISION",
        )
        # The destination must still be an active location when the draft is dispatched.
        self.invoke(retire_location, location_id=self.cabinet)
        self.assertEqual(
            self.refusal(transfers.dispatch_transfer, transfer_id=two_stage, revision=1),
            "LOCATION_RETIRED",
        )
        self.assertEqual(InventoryTransfer.objects.get(pk=two_stage).status, "DRAFT")

    def test_a_receipt_takes_0_up_to_what_is_still_in_transit_for_each_group(self):
        transfer_id = self.dispatched(4)
        (pick,) = self.picks_of(transfer_id)

        def refused(lines, revision=2):
            return self.refusal(
                transfers.receive_transfer,
                self.receiver,
                transfer_id=transfer_id,
                revision=revision,
                lines=lines,
            )

        cases = (
            ([{"pick_id": str(pick.pk), "quantity": 5}], "RECEIPT_EXCEEDS_TRANSIT"),
            ([{"pick_id": str(pick.pk), "quantity": 0}], "NOTHING_RECEIVED"),
            ([], "NOTHING_RECEIVED"),
            ([{"pick_id": str(pick.pk), "quantity": -1}], "INVALID_QUANTITY"),
            ([{"pick_id": str(pick.pk), "quantity": "2"}], "INVALID_QUANTITY"),
            ([{"pick_id": str(pick.pk), "quantity": True}], "INVALID_QUANTITY"),
            ([{"pick_id": str(uuid4()), "quantity": 1}], "STOCK_GROUP_NOT_FOUND"),
            (
                [
                    {"pick_id": str(pick.pk), "quantity": 1},
                    {"pick_id": str(pick.pk), "quantity": 1},
                ],
                "DUPLICATE_STOCK_GROUP",
            ),
            ([{"pick_id": str(pick.pk)}], "INVALID_RECEIPT"),
            ([{"pick_id": str(pick.pk), "quantity": 1, "lot": "X"}], "INVALID_RECEIPT"),
            ("not a list", "INVALID_RECEIPT"),
        )
        for lines, reason in cases:
            with self.subTest(lines=lines):
                self.assertEqual(refused(lines), reason)
        self.assertEqual(refused(self.receipt(transfer_id, [1]), revision=1), "STALE_REVISION")
        self.assertEqual(
            self.refusal(
                transfers.receive_transfer,
                self.receiver,
                transfer_id=str(uuid4()),
                revision=2,
                lines=[],
            ),
            "TRANSFER_NOT_FOUND",
        )
        self.assertFalse(InventoryTransferReceipt.objects.exists())
        self.assertEqual(self.revision(transfer_id), 2)

    def test_stock_in_transit_cannot_be_chosen_or_posted_at_either_end_or_in_transit(self):
        transfer_id = self.dispatched(4, stock=6)
        transit = self.transit(transfer_id)
        # Only what stayed at the source is offered there.
        self.assertEqual(
            [
                (found.balance_id, found.quantity)
                for found in allocation.choices(
                    self.admin,
                    operation="WITHDRAWAL",
                    item_id=self.item_id,
                    location_id=self.shelf,
                )
            ],
            [(str(self.group().pk), 2)],
        )
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(1, location_id=transit)
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_POSTABLE")
        with self.assertRaises(CommandRefused) as raised:
            self.post("WITHDRAWAL", [self.line(transit, 1)])
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_POSTABLE")
        with self.assertRaises(CommandRefused) as raised:
            self.tdraft([], self.header(transit, self.cabinet))
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_POSTABLE")
        # The storage commands leave an in-transit location alone.
        for command, values in (
            (rename_location, {"location_id": transit, "name": "Synthetic renamed"}),
            (retire_location, {"location_id": transit}),
            (create_location, {"name": "Synthetic inside", "parent_id": transit}),
        ):
            with self.subTest(command=command.__name__):
                self.assertEqual(self.refusal(command, **values), "LOCATION_IN_TRANSIT")
        self.assertEqual(self.balance(transit), 4)

    def test_replaying_an_operation_id_returns_the_original_receipt(self):
        transfer_id = self.dispatched(4)
        context = self.context(self.receiver)
        lines = self.receipt(transfer_id, [2])
        with test_agency_modules({INVENTORY}):
            first = transfers.receive_transfer(
                transfer_id=transfer_id, revision=2, lines=lines, **context
            )
            again = transfers.receive_transfer(
                transfer_id=transfer_id, revision=2, lines=lines, **context
            )
        self.assertEqual(first.body, again.body)
        self.assertEqual(InventoryTransferReceipt.objects.count(), 1)
        self.assertEqual(self.balance(self.cabinet), 2)

    def test_concurrent_receipt_and_close_finish_the_transfer_once(self):
        self.grant(self.supervisor, "ADMINISTRATOR")
        transfer_id = self.dispatched(4, actor=self.admin)
        lines = self.receipt(transfer_id, [4])

        def act(args):
            name, actor = args
            try:
                if name == "receive":
                    self.invoke(
                        transfers.receive_transfer,
                        actor,
                        transfer_id=transfer_id,
                        revision=2,
                        lines=lines,
                    )
                else:
                    self.invoke(
                        transfers.close_transfer,
                        actor,
                        transfer_id=transfer_id,
                        revision=2,
                        reason="Synthetic race",
                    )
                return None
            except CommandRefused as refused:
                return refused.reason_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(act, (("receive", self.admin), ("close", self.supervisor))))
        self.assertEqual(sorted(outcomes, key=str), [None, "TRANSFER_NOT_IN_TRANSIT"])
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertIn(row.status, {"RECEIVED", "CLOSED"})
        short = sum(InventoryTransferShortfall.objects.values_list("quantity", flat=True))
        self.assertEqual((self.balance(self.cabinet) or 0) + short, 4)
        self.assertEqual(self.balance(self.transit(transfer_id)), 0)
        self.assertEqual(row.revision, 3)


class TwoStageShortfallReturnTests(TwoStageCase):
    def closed_short(self, quantity=4):
        transfer_id = self.dispatched(quantity)
        self.close(transfer_id)
        return transfer_id, InventoryTransferShortfall.objects.get(transfer_id=transfer_id)

    def found(self, shortfall, quantity, actor=None, **extra):
        values = {
            "item_id": self.item_id,
            "location_id": self.cabinet,
            "quantity": quantity,
            "lot": "L1",
            "expiry": LATER,
            "transfer_shortfall_id": str(shortfall.pk),
        }
        values.update(extra)
        return self.invoke(
            returns.post_return,
            actor,
            header={"source": "OTHER", "source_text": "Synthetic found later"},
            lines=[values],
        ).body

    def refused_found(self, shortfall, quantity, actor=None, **extra):
        with self.assertRaises(CommandRefused) as raised:
            self.found(shortfall, quantity, actor, **extra)
        return raised.exception.reason_code

    def test_stock_found_later_comes_back_as_a_return_of_its_shortfall(self):
        _transfer_id, shortfall = self.closed_short(4)
        self.found(shortfall, 3)
        self.assertEqual(self.balance(self.cabinet), 3)
        self.assertEqual(self.refused_found(shortfall, 2), "RETURN_EXCEEDS_SHORTFALL")
        self.assertEqual(self.refused_found(shortfall, 1, lot="L2"), "RETURN_LOT_MISMATCH")
        self.assertEqual(
            self.refused_found(shortfall, 1, transfer_shortfall_id=str(uuid4())),
            "SHORTFALL_NOT_FOUND",
        )
        self.found(shortfall, 1)
        self.assertEqual(
            sum(
                InventoryReturnLine.objects.filter(transfer_shortfall=shortfall).values_list(
                    "base_quantity", flat=True
                )
            ),
            4,
        )
        self.assertEqual(self.refused_found(shortfall, 1), "RETURN_EXCEEDS_SHORTFALL")

    def test_iaz5_only_a_user_who_sees_the_transfer_may_name_its_shortfall(self):
        _transfer_id, shortfall = self.closed_short(4)
        # The receiver manages stock at the cabinet, so may return there, but cannot see the
        # transfer: its shortfall is absent.
        self.assertEqual(self.refused_found(shortfall, 1, self.receiver), "SHORTFALL_NOT_FOUND")
        self.allow("view_stock", self.shelf, role="SUPPLY_OFFICER")
        self.found(shortfall, 1, self.receiver)
        self.assertEqual(self.balance(self.cabinet), 1)

    def test_the_database_holds_a_return_to_its_shortfalls_stock_and_quantity(self):
        _transfer_id, shortfall = self.closed_short(4)
        with mock.patch("cya.inventory.returns._check_shortfalls"):
            for extra, quantity in (({"lot": "L2"}, 1), ({"expiry": "2031-06-30"}, 1), ({}, 5)):
                with self.subTest(extra=extra, quantity=quantity):
                    with self.assertRaises(DatabaseError):
                        self.found(shortfall, quantity, **extra)
        self.assertFalse(InventoryReturnLine.objects.filter(transfer_shortfall=shortfall).exists())


class TwoStageDatabaseTests(TwoStageCase):
    def assertRefused(self, sql, params=()):
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    def test_receipts_their_lines_and_shortfalls_are_never_changed(self):
        transfer_id = self.dispatched(4)
        self.receive(transfer_id, [1])
        self.close(transfer_id)
        (line,) = InventoryTransferReceiptLine.objects.filter(receipt__transfer_id=transfer_id)
        for sql, params in (
            ("UPDATE inventory_transfer_receipt SET notes='x' WHERE transfer_id=%s", [transfer_id]),
            ("DELETE FROM inventory_transfer_receipt WHERE transfer_id=%s", [transfer_id]),
            ("UPDATE inventory_transfer_receipt_line SET quantity=2 WHERE id=%s", [line.pk]),
            ("DELETE FROM inventory_transfer_receipt_line WHERE id=%s", [line.pk]),
            (
                "UPDATE inventory_transfer_shortfall SET quantity=1 WHERE transfer_id=%s",
                [transfer_id],
            ),
            ("DELETE FROM inventory_transfer_shortfall WHERE transfer_id=%s", [transfer_id]),
            (
                "UPDATE inventory_transfer SET status='IN_TRANSIT', revision=revision+1 "
                "WHERE id=%s",
                [transfer_id],
            ),
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, params)

    def test_a_transfer_in_transit_changes_only_through_its_commands(self):
        transfer_id = self.dispatched(4)
        transit = self.transit(transfer_id)
        for sql, params in (
            (
                "UPDATE inventory_transfer SET status='RECEIVED', revision=revision+1 WHERE id=%s",
                [transfer_id],
            ),
            (
                "UPDATE inventory_transfer SET status='CLOSED', close_reason='x', "
                "revision=revision+1 WHERE id=%s",
                [transfer_id],
            ),
            ("UPDATE inventory_transfer SET transit_location_id=NULL WHERE id=%s", [transfer_id]),
            ("UPDATE inventory_transfer SET notes='x' WHERE id=%s", [transfer_id]),
            ("UPDATE storage_location SET name='Synthetic renamed' WHERE id=%s", [transit]),
            ("UPDATE storage_location SET state='RETIRED' WHERE id=%s", [transit]),
            ("UPDATE storage_location SET kind='ORDINARY' WHERE id=%s", [transit]),
            ("UPDATE storage_location SET kind='IN_TRANSIT' WHERE id=%s", [self.cabinet]),
            ("UPDATE storage_location SET parent_id=%s WHERE id=%s", [transit, self.cabinet]),
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, params)
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual((row.status, str(row.transit_location_id)), ("IN_TRANSIT", transit))

    def test_an_in_transit_location_is_made_only_by_a_dispatch(self):
        for parent in (None, self.shelf):
            with self.subTest(parent=parent), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    StorageLocation.objects.create(
                        id=new_id(),
                        organization=self.org,
                        parent_id=parent,
                        name="Synthetic fake transit",
                        kind="IN_TRANSIT",
                    )
        self.assertFalse(StorageLocation.objects.filter(kind="IN_TRANSIT").exists())

    def forge_transit(self, receipt_transfer_id, location_transfer_id, name):
        """A dispatch receipt alone, with no dispatch behind it, naming a new in-transit location
        and ``receipt_transfer_id``, then that location naming ``location_transfer_id``, in one
        committed transaction; returns the location's id."""
        location_id = new_id()
        body = {"transit_location_id": location_id}
        if receipt_transfer_id is not None:
            body["transfer_id"] = receipt_transfer_id
        with transaction.atomic():
            append_receipt(
                organization=self.org,
                operation_id=new_id(),
                actor_user=self.supervisor,
                command_type="INVENTORY_TRANSFER_DISPATCH",
                request_digest="0" * 64,
                response_status=200,
                response_body=body,
                correlation_id=new_id(),
            )
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO storage_location "
                    "(id, organization_id, parent_id, name, kind, state, transfer_id) "
                    "VALUES (%s, %s, NULL, %s, 'IN_TRANSIT', 'ACTIVE', %s)",
                    [location_id, str(self.org.pk), name, location_transfer_id],
                )
        return location_id

    def test_a_dispatch_receipt_alone_does_not_admit_an_in_transit_location(self):
        """The dispatch receipt and the location must both name a two-stage draft of the agency
        with no in-transit location yet; anything else leaves no location."""
        one_step = str(
            record_transfer(
                organization=self.org,
                user=self.supervisor,
                source=StorageLocation.objects.get(pk=self.shelf),
                destination=StorageLocation.objects.get(pk=self.cabinet),
            ).pk
        )
        dispatched = self.dispatched(4)
        draft = self.two_stage(1)
        other_draft = self.two_stage(1)
        cases = {
            "no transfer": (None, None),
            "unknown transfer": (new_id(), None),
            "one-step draft": (one_step, one_step),
            "transfer already in transit": (dispatched, dispatched),
            "the location names another draft": (draft, other_draft),
            "the receipt names no transfer": (None, draft),
        }
        for name, (receipt_transfer, location_transfer) in cases.items():
            with self.subTest(name), self.assertRaises(DatabaseError):
                self.forge_transit(
                    receipt_transfer, location_transfer or receipt_transfer, f"Synthetic {name}"
                )
        self.assertEqual(
            list(StorageLocation.objects.filter(kind="IN_TRANSIT").values_list("pk", flat=True)),
            [InventoryTransfer.objects.get(pk=dispatched).transit_location_id],
        )

    def test_a_receipt_alone_for_a_valid_draft_leaves_the_draft_unable_to_move(self):
        """What holds at commit. A forged dispatch receipt naming a valid two-stage draft can
        still add a location (no trigger sees the end of the transaction). That location names
        its draft, so it is found, and the draft refuses every later write that does not make it
        the draft's in-transit location: it can be neither dispatched again nor discarded."""
        draft = self.two_stage(1)
        orphan = self.forge_transit(draft, draft, "Synthetic forged transit")
        self.assertEqual(
            list(
                StorageLocation.objects.filter(
                    kind="IN_TRANSIT", transfer__transit_location__isnull=True
                ).values_list("pk", flat=True)
            ),
            [orphan],
        )
        for command in (transfers.dispatch_transfer, transfers.discard_transfer):
            with self.subTest(command=command.__name__), self.assertRaises(DatabaseError):
                self.invoke(command, transfer_id=draft, revision=self.revision(draft))
        row = InventoryTransfer.objects.get(pk=draft)
        self.assertEqual((row.status, row.transit_location_id), ("DRAFT", None))

    def test_no_other_transaction_posts_at_an_in_transit_location(self):
        transfer_id = self.dispatched(4)
        transit = self.transit(transfer_id)
        posted = InventoryTransfer.objects.get(pk=transfer_id).dispatch_transaction
        transaction_id = new_id()
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.direct_line(transaction_id, 1, -1, posted, at=transit)
            self.direct_transaction(transaction_id, "ADJUSTMENT", 1, posted)
        self.assertEqual(self.balance(transit), 4)


class TwoStageReverseGuardTests(TwoStageCase):
    def test_the_rules_migration_refuses_to_reverse_while_two_stage_history_exists(self):
        rules = importlib.import_module("cya.inventory.migrations.0051_two_stage_transfer_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_two_stage_rows(live_apps, editor)
        # Even a two-stage draft: reversing would leave it a one-step draft.
        self.tdraft([], self.header(mode="TWO_STAGE"))
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_two_stage_rows(live_apps, editor)


class TwoStagePageCase(TwoStageCase):
    def setUp(self):
        super().setUp()
        # Both ends: a user holding both roles. Neither: the crew member, with no grants.
        self.both = self.make_user("both-ends")
        self.grant(self.both, "SUPERVISOR")
        self.grant(self.both, "SUPPLY_OFFICER")
        self.classes = {
            "source only": self.supervisor,
            "destination only": self.receiver,
            "both ends": self.both,
            "neither": self.crew,
        }

    def call(self, view, user, method="get", data=None, path="/inventory/transfers/", **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def receive_url(self, transfer_id):
        return reverse("inventory-transfer-receive", args=[transfer_id])

    def detail_visible(self, user, transfer_id):
        try:
            response = self.call(transfer_detail, user, transfer_id=transfer_id)
        except Http404:
            return False
        self.assertEqual(response.status_code, 200)
        return True

    def listed(self, user, transfer_id, show):
        response = self.call(transfer_list, user, data={"show": show})
        if response.status_code == 403:
            return False
        self.assertEqual(response.status_code, 200)
        return f'/inventory/transfers/{transfer_id}/"' in response.content.decode()

    def delivery_visible(self, user, transfer_id):
        try:
            response = self.call(transfer_receive, user, transfer_id=transfer_id)
        except Http404:
            return False
        self.assertEqual(response.status_code, 200)
        return True


class TwoStageVisibilityTests(TwoStagePageCase):
    """IAZ-5 with the owner's option B (OQ-108), for the four classes of user."""

    def read_paths(self, transfer_id, show):
        """Which reads of the transfer each class gets, as (list, detail and its history,
        service list, incoming delivery, incoming list)."""
        found = {}
        for name, user in self.classes.items():
            rows, _more = transfers.visible_transfers(user, show.upper())
            deliveries, _more = transfers.incoming_transfers(user)
            found[name] = (
                self.listed(user, transfer_id, show.lower()),
                self.detail_visible(user, transfer_id),
                transfer_id in {str(row.pk) for row in rows},
                transfers.incoming(user, transfer_id) is not None,
                transfer_id in {delivery["transfer_id"] for delivery in deliveries},
            )
        return found

    def test_iaz5_in_transit_only_both_ends_read_it_and_the_receiver_gets_the_delivery(self):
        transfer_id = self.dispatched(4)
        self.assertEqual(
            self.read_paths(transfer_id, "IN_TRANSIT"),
            {
                "source only": (False, False, False, False, False),
                "destination only": (False, False, False, True, True),
                "both ends": (True, True, True, True, True),
                "neither": (False, False, False, False, False),
            },
        )

    def test_iaz5_once_received_or_closed_only_both_ends_read_it_and_no_delivery_is_left(self):
        received = self.dispatched(2)
        self.receive(received, [2])
        closed = self.dispatched(2)
        self.close(closed)
        for transfer_id, show in ((received, "RECEIVED"), (closed, "CLOSED")):
            with self.subTest(show=show):
                self.assertEqual(
                    self.read_paths(transfer_id, show),
                    {
                        "source only": (False, False, False, False, False),
                        "destination only": (False, False, False, False, False),
                        "both ends": (True, True, True, False, False),
                        "neither": (False, False, False, False, False),
                    },
                )
                for name, user in self.classes.items():
                    with self.subTest(user=name):
                        self.assertFalse(self.delivery_visible(user, transfer_id))

    def test_iaz5_the_receive_page_is_shown_only_to_a_receiver_at_the_destination(self):
        transfer_id = self.dispatched(4)
        self.assertEqual(
            {name: self.delivery_visible(user, transfer_id) for name, user in self.classes.items()},
            {
                "source only": False,
                "destination only": True,
                "both ends": True,
                "neither": False,
            },
        )
        with self.assertRaises(Http404):
            self.call(transfer_receive, self.receiver, transfer_id="not-an-id")
        with self.assertRaises(Http404):
            self.call(transfer_receive, self.receiver, transfer_id=str(uuid4()))

    def test_oq107_the_incoming_delivery_holds_exactly_what_option_b_allows(self):
        transfer_id = self.dispatched(4, unit_cost="7.13")
        delivery = transfers.incoming(self.receiver, transfer_id)
        self.assertEqual(
            set(delivery),
            {
                "transfer_id",
                "reference",
                "dispatched_at",
                "dispatched_by",
                "source_location_id",
                "source_name",
                "destination_location_id",
                "destination_name",
                "revision",
                "groups",
            },
        )
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual(
            (
                delivery["reference"],
                delivery["dispatched_at"],
                delivery["dispatched_by"],
                delivery["source_location_id"],
                delivery["source_name"],
                delivery["destination_location_id"],
                delivery["destination_name"],
            ),
            (
                transfers.reference(transfer_id),
                row.dispatched_at,
                self.supervisor.display_name,
                self.shelf,
                SOURCE_NAME,
                self.cabinet,
                DESTINATION_NAME,
            ),
        )
        (group,) = delivery["groups"]
        self.assertEqual(set(group), {"pick_id", "item", "variant", "lot", "expiry", "remaining"})
        self.assertEqual(
            (str(group["item"].pk), group["variant"], group["lot"], group["expiry"].isoformat()),
            (self.item_id, None, "L1", LATER),
        )
        self.assertEqual(group["remaining"], 4)
        # After a partial receipt only what remains is shown, not what others received.
        self.receive(transfer_id, [3], notes="Synthetic receiver note")
        (group,) = transfers.incoming(self.receiver, transfer_id)["groups"]
        self.assertEqual(group["remaining"], 1)
        # The page shows the delivery, with its origin, and nothing else of the transfer: not
        # notes, history, other receipts or costs.
        page = self.call(transfer_receive, self.receiver, transfer_id=transfer_id)
        content = page.content.decode()
        for shown in (
            transfers.reference(transfer_id),
            SOURCE_NAME,
            self.supervisor.display_name,
            DESTINATION_NAME,
            "Synthetic exam glove",
        ):
            with self.subTest(shown=shown):
                self.assertIn(shown, content)
        for absent in (
            DISPATCH_NOTE,
            "Synthetic receiver note",
            "7.13",
            "28.52",
            'id="transfer-history"',
            f'/inventory/transfers/{transfer_id}/"',
        ):
            with self.subTest(absent=absent):
                self.assertNotIn(absent, content)

    def test_oq107_the_transfer_list_shows_exactly_four_fields_of_an_incoming_delivery(self):
        """The owner's decision lets a destination-only receiver see, on /inventory/transfers/,
        each incoming delivery's reference, dispatch time, source and destination, linking to its
        receive page, and nothing from the both-ends view."""
        transfer_id = self.dispatched(4, unit_cost="7.13")
        self.receive(transfer_id, [1], notes="Synthetic receiver note")
        row = InventoryTransfer.objects.get(pk=transfer_id)
        (delivery,) = transfers.incoming_transfers(self.receiver)[0]
        self.assertEqual(
            delivery,
            {
                "transfer_id": transfer_id,
                "reference": transfers.reference(transfer_id),
                "dispatched_at": row.dispatched_at,
                "source_name": SOURCE_NAME,
                "destination_name": DESTINATION_NAME,
            },
        )
        page = self.call(transfer_list, self.receiver)
        self.assertEqual(page.status_code, 200)
        content = page.content.decode()
        start = content.index('id="incoming-deliveries"')
        section = content[start : content.index("</section>", start)]
        for present in (
            self.receive_url(transfer_id),
            transfers.reference(transfer_id),
            SOURCE_NAME,
            DESTINATION_NAME,
            escape(utc_iso(row.dispatched_at)),
        ):
            with self.subTest(present=present):
                self.assertIn(present, section)
        # Nothing from the both-ends view, on the delivery's row or anywhere on the page: not the
        # dispatcher, notes, items, quantities, costs, receipts, history or the transfer's page.
        for absent in (
            self.supervisor.display_name,
            DISPATCH_NOTE,
            "Synthetic receiver note",
            "Synthetic exam glove",
            "7.13",
            "28.52",
            'id="transfer-history"',
            f'/inventory/transfers/{transfer_id}/"',
        ):
            with self.subTest(absent=absent):
                self.assertNotIn(absent, content)
        # Each row has four cells, and its one link is the receive page.
        self.assertEqual(section.count("<td>"), 4)
        self.assertEqual(section.count("<a "), 1)
        # The transfer itself is still absent from every list filter.
        for show in ("drafts", "in_transit", "posted", "received", "closed", "discarded"):
            with self.subTest(show=show):
                self.assertFalse(self.listed(self.receiver, transfer_id, show))

    def test_lot4_stock_in_transit_counts_at_the_root_and_nowhere_else_and_is_unusable(self):
        """The in-transit location has no parent, so only a view-stock grant at the agency root
        reaches it: root viewers see the in-transit group and agency totals include it, while
        grants at the source, the destination or both do not expose it. It is never usable."""
        transfer_id = self.dispatched(4, stock=10)
        transit = self.transit(transfer_id)
        transit_name = transfers.transit_name(transfer_id)
        self.assertIsNone(StorageLocation.objects.get(pk=transit).parent_id)
        # Every user holds CREW, so the root grant goes to a role no endpoint class holds.
        root_viewer = self.make_user("root-viewer")
        self.grant(root_viewer, "VEHICLE_OFFICER")
        self.allow("view_stock", None, role="VEHICLE_OFFICER")
        self.assertEqual(self.agency_total(), 10)

        def at_transit(user):
            groups, _more = stock.stock_groups(user, item_id=self.item_id)
            return [group for group in groups if str(group.location.pk) == transit]

        # The root viewer sees the in-transit group, counted in the item's total, not usable.
        (group,) = at_transit(root_viewer)
        self.assertEqual((group.quantity, group.reasons), (4, (stock.IN_TRANSIT,)))
        self.assertFalse(group.usable)
        groups, _more = stock.stock_groups(root_viewer, item_id=self.item_id)
        self.assertEqual(sum(found.quantity for found in groups), self.agency_total())
        self.assertIn(transit, {str(pk) for pk in stock.viewable_location_ids(root_viewer)})
        page = self.call(stock_list, root_viewer, data={"item": self.item_id})
        self.assertContains(page, escape(transit_name))
        self.assertContains(page, "In transit")
        # Grants at either end, or both, do not reach the parentless in-transit location.
        for name in ("source only", "destination only", "both ends"):
            user = self.classes[name]
            with self.subTest(user=name):
                self.assertEqual(at_transit(user), [])
                self.assertNotIn(transit, {str(pk) for pk in stock.viewable_location_ids(user)})
                self.assertNotContains(
                    self.call(stock_list, user, data={"item": self.item_id}), escape(transit_name)
                )
        # Usable stock is only what is left at the source: in transit counts at neither end.
        self.assertEqual(
            stock.usable_quantity(self.admin.organization, item_id=self.item_id),
            self.balance(self.shelf),
        )
        self.assertEqual(self.balance(self.shelf), 6)
        # Allocation refuses the in-transit location even to someone who manages stock at the
        # root, and finds it absent to grants at either end.
        self.allow("manage_stock", None, role="VEHICLE_OFFICER")
        with self.assertRaises(CommandRefused) as raised:
            allocation._location(root_viewer, transit, "manage_stock")
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_POSTABLE")
        with self.assertRaises(CommandRefused) as raised:
            allocation.choices(
                root_viewer,
                operation="TRANSFER_DISPATCH",
                item_id=self.item_id,
                location_id=transit,
                destination_location_id=self.cabinet,
            )
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_POSTABLE")
        for name in ("source only", "destination only", "both ends"):
            with self.subTest(user=name), self.assertRaises(CommandRefused) as raised:
                allocation._location(self.classes[name], transit, "manage_stock")
            self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_FOUND")

    def test_iaz5_the_source_only_dispatcher_sees_no_audit_of_the_transfer_in_transit(self):
        transfer_id = self.dispatched(4)
        # The audit was written, attributed to the dispatcher...
        self.assertTrue(
            AuditEvent.objects.filter(
                target_type="INVENTORY_TRANSFER", target_id=transfer_id, actor_user=self.supervisor
            ).exists()
        )
        # ...but the app reads a transfer's events and audit only as the history on its page,
        # which is absent to the source-only dispatcher, as is every other read of it.
        self.assertFalse(self.detail_visible(self.supervisor, transfer_id))
        for show in ("drafts", "in_transit", "posted", "received", "closed", "discarded"):
            with self.subTest(show=show):
                self.assertFalse(self.listed(self.supervisor, transfer_id, show))
        for status in STATUSES:
            rows, _more = transfers.visible_transfers(self.supervisor, status)
            self.assertNotIn(transfer_id, {str(row.pk) for row in rows})
        self.assertIsNone(transfers.incoming(self.supervisor, transfer_id))
        listed = self.call(transfer_list, self.supervisor, data={"show": "drafts"})
        self.assertNotContains(listed, transfers.reference(transfer_id))
        self.assertNotContains(listed, DISPATCH_NOTE)
        # A viewer of both ends reads the whole history, dispatch and receipts included.
        self.receive(transfer_id, [1])
        page = self.call(transfer_detail, self.both, transfer_id=transfer_id)
        self.assertContains(page, "Dispatched")
        self.assertContains(page, "Received")
        self.assertContains(page, SOURCE_NAME)
        self.assertContains(page, DISPATCH_NOTE)
        # The receiver, who received it, still reads no history of it.
        self.assertFalse(self.detail_visible(self.receiver, transfer_id))

    def test_iaz5_a_returns_shortfall_prefill_needs_both_ends(self):
        transfer_id = self.dispatched(4)
        self.close(transfer_id)
        shortfall = InventoryTransferShortfall.objects.get(transfer_id=transfer_id)
        outcomes = {}
        for name, user in self.classes.items():
            try:
                response = self.call(
                    return_new, user, data={"shortfall": str(shortfall.pk)}, path="/x/"
                )
                outcomes[name] = response.status_code
            except Http404:
                outcomes[name] = 404
        self.assertEqual(
            outcomes,
            {"source only": 404, "destination only": 404, "both ends": 200, "neither": 403},
        )
        page = self.call(return_new, self.both, data={"shortfall": str(shortfall.pk)})
        self.assertContains(page, f'value="{shortfall.pk}"')
        self.assertContains(page, f"transfer {transfers.reference(transfer_id)} was closed short")


class TwoStagePageTests(TwoStagePageCase):
    def new_draft(self, user, mode):
        data = {
            "source_location_id": self.shelf,
            "destination_location_id": self.cabinet,
            "notes": DISPATCH_NOTE,
            "mode": mode,
            "row_count": "1",
            "line-0-target": self.item_id,
            "line-0-quantity": "3",
            "action": "save",
        }
        return self.call(transfer_new, user, "post", data)

    def test_a_source_only_user_drafts_in_two_stages_and_dispatches_from_the_pages(self):
        self.stock(6)
        page = self.call(transfer_new, self.supervisor)
        self.assertContains(page, "Send it in two stages")
        self.assertContains(page, f"{DESTINATION_NAME} (two stages only)")
        refused = self.new_draft(self.supervisor, "IMMEDIATE")
        self.assertContains(refused, escape(DESTINATION_NOT_MANAGED), status_code=400)
        self.assertFalse(InventoryTransfer.objects.exists())
        created = self.new_draft(self.supervisor, "TWO_STAGE")
        self.assertEqual(created.status_code, 302)
        row = InventoryTransfer.objects.get()
        self.assertEqual((row.mode, row.status), ("TWO_STAGE", "DRAFT"))
        draft = self.call(transfer_detail, self.supervisor, transfer_id=str(row.pk))
        self.assertContains(draft, 'value="dispatch"')
        sent = self.call(
            transfer_detail,
            self.supervisor,
            "post",
            {"action": "dispatch", "revision": "1"},
            transfer_id=str(row.pk),
        )
        # The dispatcher no longer sees it, so goes back to the list, told it was sent.
        self.assertEqual(sent.status_code, 302)
        self.assertEqual(
            sent["Location"], reverse("inventory-transfers") + "?show=drafts&dispatched=1"
        )
        row.refresh_from_db()
        self.assertEqual(row.status, "IN_TRANSIT")
        self.assertEqual(self.balance(self.shelf), 3)
        # A viewer of both ends goes to the transfer.
        self.stock(3)
        self.assertEqual(self.new_draft(self.both, "TWO_STAGE").status_code, 302)
        other = InventoryTransfer.objects.get(status="DRAFT")
        sent = self.call(
            transfer_detail,
            self.both,
            "post",
            {"action": "dispatch", "revision": "1"},
            transfer_id=str(other.pk),
        )
        self.assertEqual(
            sent["Location"], reverse("inventory-transfer", args=[other.pk]) + "?saved=dispatched"
        )

    def test_the_receiver_receives_in_parts_and_closes_from_the_receive_page(self):
        transfer_id = self.dispatched(4)
        (pick,) = self.picks_of(transfer_id)
        listed = self.call(transfer_list, self.receiver)
        self.assertContains(listed, self.receive_url(transfer_id))
        # The list names the delivery's origin (OQ-108), but not its dispatcher or note.
        self.assertContains(listed, SOURCE_NAME)
        self.assertNotContains(listed, self.supervisor.display_name)
        self.assertNotContains(listed, DISPATCH_NOTE)

        def post(data, revision):
            return self.call(
                transfer_receive,
                self.receiver,
                "post",
                {"revision": str(revision), **data},
                transfer_id=transfer_id,
            )

        receipt = {
            "action": "receive",
            "group_count": "1",
            "group-0-pick": str(pick.pk),
            "group-0-quantity": "1",
            "notes": "",
        }
        # Too much, a stale form, and an unknown action change nothing. A wrong entry is 400; a
        # stale form is 409.
        too_much = post({**receipt, "group-0-quantity": "9"}, 2)
        self.assertEqual(too_much.status_code, 400)
        self.assertContains(too_much, 'value="9"', status_code=400)
        self.assertEqual(post({**receipt, "group_count": "2"}, 2).status_code, 409)
        self.assertEqual(post(receipt, 1).status_code, 409)
        self.assertEqual(post({**receipt, "action": "explode"}, 2).status_code, 400)
        self.assertFalse(InventoryTransferReceipt.objects.exists())
        first = post(receipt, 2)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(first["Location"], self.receive_url(transfer_id) + "?saved=1")
        self.assertEqual(self.balance(self.cabinet), 1)
        # Closing needs a reason.
        self.assertEqual(post({"action": "close", "reason": ""}, 3).status_code, 400)
        closed = post({"action": "close", "reason": "Synthetic rest lost"}, 3)
        self.assertEqual(closed.status_code, 302)
        self.assertEqual(
            closed["Location"], reverse("inventory-transfers") + "?show=drafts&received=1"
        )
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual((row.status, row.close_reason), ("CLOSED", "Synthetic rest lost"))
        self.assertFalse(self.delivery_visible(self.receiver, transfer_id))

    def test_a_viewer_of_both_ends_reads_receipts_and_write_offs_on_the_transfer(self):
        transfer_id = self.dispatched(4)
        self.receive(transfer_id, [1], notes="Synthetic first box")
        self.close(transfer_id)
        shortfall = InventoryTransferShortfall.objects.get(transfer_id=transfer_id)
        page = self.call(transfer_detail, self.both, transfer_id=transfer_id)
        self.assertContains(page, "Closed short")
        self.assertContains(page, "Synthetic loss in transit")
        self.assertContains(page, "Synthetic first box")
        self.assertContains(page, f"?shortfall={shortfall.pk}")
