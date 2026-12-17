"""Immediate transfers between locations (SPEC 10.8 MOV-2, MOV-3, MOV-7, LED-4, LED-5; issue #591)."""

import datetime
import importlib
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent
from cya.inventory import allocation, costs, transfers
from cya.inventory.commands import retire_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import (
    CatalogItem,
    InventoryTransfer,
    InventoryTransferEvent,
    InventoryTransferLine,
    InventoryTransferPick,
    LedgerLine,
    LedgerTransaction,
    StorageLocation,
)
from cya.inventory.tests.test_allocation import AllocationCase
from cya.inventory.transfer_views import transfer_detail, transfer_list, transfer_new
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.transfers import record_transfer


class TransferCase(AllocationCase):
    def stock(self, quantity, location_id=None, **extra):
        self.post("RECEIPT", [self.line(location_id or self.shelf, quantity, **extra)])
        lot = extra.get("lot", "L1")
        expiry = extra.get("expiry", "2030-01-31")
        return self.group(location_id=location_id, lot=lot, expiry=expiry)

    def tline(self, quantity, picks=None, **extra):
        values = {"item_id": self.item_id, "quantity": quantity}
        if picks is not None:
            values["picks"] = picks
        values.update(extra)
        return values

    def pick(self, group, quantity):
        return {"balance_id": str(group.pk), "quantity": quantity}

    def header(self, source=None, destination=None, **extra):
        return {
            "source_location_id": source or self.shelf,
            "destination_location_id": destination or self.cabinet,
            **extra,
        }

    def tdraft(self, lines, header=None, actor=None):
        return self.invoke(
            transfers.create_transfer, actor, header=header or self.header(), lines=lines
        ).body["transfer_id"]

    def submit(self, transfer_id, actor=None):
        row = InventoryTransfer.objects.get(pk=transfer_id)
        return self.invoke(
            transfers.post_transfer, actor, transfer_id=transfer_id, revision=row.revision
        ).body

    def lines_of(self, transfer_id):
        return list(
            InventoryTransferLine.objects.filter(transfer_id=transfer_id).order_by("line_number")
        )

    def events(self, transfer_id):
        return list(
            InventoryTransferEvent.objects.filter(transfer_id=transfer_id)
            .order_by("sequence")
            .values_list("event_type", flat=True)
        )


class TransferCommandTests(TransferCase):
    def test_a_draft_holds_nothing_and_posting_moves_the_confirmed_groups(self):
        group = self.stock(10)
        transfer_id = self.tdraft([self.tline(4, [self.pick(group, 4)])])
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual((row.status, row.revision), ("DRAFT", 1))
        # LED-5: a draft holds nothing.
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (10, None))
        self.assertFalse(LedgerTransaction.objects.filter(transaction_type="TRANSFER").exists())

        body = self.submit(transfer_id)
        row.refresh_from_db()
        self.assertEqual((row.status, row.revision), ("POSTED", 2))
        self.assertEqual(str(row.posted_transaction_id), body["transaction_id"])
        self.assertEqual(body["transfer_id"], transfer_id)
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (6, 4))
        txn = row.posted_transaction
        self.assertEqual((txn.transaction_type, txn.line_count), ("TRANSFER", 2))
        self.assertEqual(txn.recorded_at, row.posted_at)
        self.assertEqual(txn.command.command_type, "INVENTORY_TRANSFER_POST")
        moved = sorted(
            (str(line.location_id), str(line.counterpart_location_id), line.base_quantity)
            for line in LedgerLine.objects.filter(ledger_transaction=txn)
        )
        self.assertEqual(
            moved,
            sorted([(self.cabinet, self.shelf, 4), (self.shelf, self.cabinet, -4)]),
        )
        self.assertEqual(self.events(transfer_id), ["CREATED", "POSTED"])
        self.assertTrue(
            AuditEvent.objects.filter(
                target_type="INVENTORY_TRANSFER", target_id=transfer_id
            ).exists()
        )

    def test_mov7_the_stock_keeps_its_lot_expiry_and_cost(self):
        first = self.dated(20, "FIRST")
        later = self.dated(40, "LATER")
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 5, unit_cost="2.50", **first),
                self.line(self.shelf, 5, unit_cost="4", **later),
            ],
        )
        picks = [self.pick(self.group(**first), 5), self.pick(self.group(**later), 1)]
        transfer_id = self.tdraft([self.tline(6, picks)])
        self.submit(transfer_id)
        self.assertEqual(self.balance(self.cabinet, **first), 5)
        self.assertEqual(self.balance(self.cabinet, **later), 1)
        self.assertEqual(self.balance(self.shelf, **later), 4)
        moved_first = costs.group_value(self.group(location_id=self.cabinet, **first))
        moved_later = costs.group_value(self.group(location_id=self.cabinet, **later))
        self.assertEqual(
            (moved_first.rounded, moved_later.rounded), (Decimal("12.50"), Decimal("4.00"))
        )
        # Two groups make two request lines, so the posting writes four movements.
        txn = InventoryTransfer.objects.get(pk=transfer_id).posted_transaction
        self.assertEqual(txn.line_count, 4)

    def test_a_line_needs_confirmed_groups_and_the_suggestion_can_be_kept(self):
        group = self.stock(10)
        self.assertEqual(
            self.refusal(transfers.create_transfer, header=self.header(), lines=[self.tline(3)]),
            "SELECTION_REQUIRED",
        )
        suggested = self.picks(
            self.suggest(3, operation="TRANSFER", destination_location_id=self.cabinet)
        )
        transfer_id = self.tdraft([self.tline(3, suggested)])
        (line,) = self.lines_of(transfer_id)
        self.assertFalse(line.physical_override)
        (pick,) = InventoryTransferPick.objects.filter(line=line)
        self.assertEqual((pick.balance_id, pick.quantity), (group.pk, 3))

    def test_a_physical_choice_other_than_the_suggestion_is_recorded_as_an_override(self):
        first = self.dated(20, "FIRST")
        later = self.dated(40, "LATER")
        self.post("RECEIPT", [self.line(self.shelf, 5, **first), self.line(self.shelf, 5, **later)])
        transfer_id = self.tdraft([self.tline(2, [self.pick(self.group(**later), 2)])])
        (line,) = self.lines_of(transfer_id)
        self.assertTrue(line.physical_override)
        # An override is only recorded: the chosen groups must still cover the line exactly.
        self.assertEqual(
            self.refusal(
                transfers.create_transfer,
                header=self.header(),
                lines=[self.tline(3, [self.pick(self.group(**later), 2)])],
            ),
            "SELECTION_SHORT",
        )
        # And posting still revalidates the overriding pick against the stock now.
        self.post("WITHDRAWAL", [self.line(self.shelf, 4, **later)])
        self.assertEqual(
            self.refusal(transfers.post_transfer, transfer_id=transfer_id, revision=1),
            "INSUFFICIENT_STOCK",
        )
        self.assertEqual(InventoryTransfer.objects.get(pk=transfer_id).status, "DRAFT")

    def test_picks_must_cover_the_line_and_never_name_a_group_twice(self):
        group = self.stock(10)
        for lines, reasons in (
            ([self.tline(5, [self.pick(group, 3)])], {"SELECTION_SHORT"}),
            (
                [self.tline(2, [self.pick(group, 2)]), self.tline(1, [self.pick(group, 1)])],
                {"DUPLICATE_STOCK_GROUP"},
            ),
            (
                [self.tline(2, [self.pick(group, 20)])],
                {"INSUFFICIENT_STOCK", "SELECTION_EXCEEDS_REQUEST"},
            ),
        ):
            with self.subTest(reasons=reasons):
                self.assertIn(
                    self.refusal(transfers.create_transfer, header=self.header(), lines=lines),
                    reasons,
                )
        self.assertFalse(InventoryTransfer.objects.exists())

    def test_a_posting_never_carries_more_groups_than_the_ledger_takes(self):
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 1, lot="A"), self.line(self.shelf, 1, lot="B")],
        )
        first = [self.pick(self.group(lot="A"), 1)]
        second = [self.pick(self.group(lot="B"), 1)]
        with mock.patch("cya.inventory.ledger.MAX_LINES", 1):
            # One line may confirm at most the ledger's limit of groups; that is a form check.
            self.assertEqual(
                self.refusal(
                    transfers.create_transfer,
                    header=self.header(),
                    lines=[self.tline(2, first + second)],
                ),
                "INVALID_PICKS",
            )
            # Lines within the limit that together exceed it would post too many request lines.
            self.assertEqual(
                self.refusal(
                    transfers.create_transfer,
                    header=self.header(),
                    lines=[self.tline(1, first), self.tline(1, second)],
                ),
                "TOO_MANY_STOCK_GROUPS",
            )
        self.assertFalse(InventoryTransfer.objects.exists())

    def test_a_draft_at_the_group_limit_posts_two_ledger_lines_per_group(self):
        # The ledger's limit counts request lines, one per group; a TRANSFER request line then
        # writes two ledger lines (out of the source, into the destination). So a draft with as
        # many groups as the ledger takes still posts, with twice that many ledger lines.
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 1, lot="A"), self.line(self.shelf, 1, lot="B")],
        )
        picks = [self.pick(self.group(lot="A"), 1), self.pick(self.group(lot="B"), 1)]
        with mock.patch("cya.inventory.ledger.MAX_LINES", 2):
            transfer_id = self.tdraft([self.tline(2, picks)])
            self.submit(transfer_id)
        txn = InventoryTransfer.objects.get(pk=transfer_id).posted_transaction
        self.assertEqual((txn.transaction_type, txn.line_count), ("TRANSFER", 4))
        self.assertEqual(LedgerLine.objects.filter(ledger_transaction=txn).count(), 4)
        for lot in ("A", "B"):
            with self.subTest(lot=lot):
                self.assertEqual(
                    (self.balance(self.shelf, lot=lot), self.balance(self.cabinet, lot=lot)), (0, 1)
                )

    def test_the_two_ends_follow_their_rules(self):
        unknown = str(uuid4())
        cases = (
            ([], "INVALID_TRANSFER"),
            ({"destination_location_id": self.cabinet}, "SOURCE_REQUIRED"),
            ({"source_location_id": self.shelf}, "DESTINATION_REQUIRED"),
            (self.header(destination=self.shelf), "TRANSFER_SAME_LOCATION"),
            (self.header(destination=unknown), "LOCATION_NOT_FOUND"),
            (self.header(notes="x" * 2001), "INVALID_NOTES"),
        )
        for header, reason in cases:
            with self.subTest(reason=reason):
                self.assertEqual(
                    self.refusal(transfers.create_transfer, header=header, lines=[]), reason
                )
        retired = self.location("Synthetic old cabinet")
        self.invoke(retire_location, location_id=retired)
        self.assertEqual(
            self.refusal(
                transfers.create_transfer, header=self.header(destination=retired), lines=[]
            ),
            "LOCATION_RETIRED",
        )
        self.assertFalse(InventoryTransfer.objects.exists())

    def test_mov3_posting_revalidates_against_the_stock_now(self):
        group = self.stock(10)
        draft = self.tdraft([self.tline(4, [self.pick(group, 4)])])
        self.post("WITHDRAWAL", [self.line(self.shelf, 8)])
        self.assertEqual(
            self.refusal(transfers.post_transfer, transfer_id=draft, revision=1),
            "INSUFFICIENT_STOCK",
        )
        self.post("RECEIPT", [self.line(self.shelf, 8)])
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("HELD",)):
            self.assertEqual(
                self.refusal(transfers.post_transfer, transfer_id=draft, revision=1),
                "STOCK_HELD",
            )
        row = InventoryTransfer.objects.get(pk=draft)
        self.assertEqual((row.status, row.revision), ("DRAFT", 1))
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (10, None))
        self.submit(draft)
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (6, 4))

    def test_a_retired_end_or_a_draft_without_lines_refuses_the_posting(self):
        empty = self.tdraft([])
        self.assertEqual(
            self.refusal(transfers.post_transfer, transfer_id=empty, revision=1),
            "TRANSFER_HAS_NO_LINES",
        )
        group = self.stock(3)
        draft = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        self.invoke(retire_location, location_id=self.cabinet)
        self.assertEqual(
            self.refusal(transfers.post_transfer, transfer_id=draft, revision=1),
            "LOCATION_RETIRED",
        )
        self.assertEqual(InventoryTransfer.objects.get(pk=draft).status, "DRAFT")
        self.assertEqual(self.balance(self.shelf), 3)

    def test_drafts_are_edited_and_discarded_by_revision(self):
        group = self.stock(10)
        cabinet = self.stock(5, self.cabinet)
        third = self.location("Synthetic third shelf")
        draft = self.tdraft([self.tline(2, [self.pick(group, 2)])])
        # A new source replaces the lines with groups at that source.
        self.invoke(
            transfers.update_transfer,
            transfer_id=draft,
            revision=1,
            header=self.header(self.cabinet, third, notes="Synthetic restock"),
            lines=[self.tline(3, [self.pick(cabinet, 3)])],
        )
        row = InventoryTransfer.objects.get(pk=draft)
        self.assertEqual(
            (str(row.source_location_id), str(row.destination_location_id), row.revision),
            (self.cabinet, third, 2),
        )
        self.assertEqual(row.notes, "Synthetic restock")
        (line,) = self.lines_of(draft)
        self.assertEqual(
            list(InventoryTransferPick.objects.filter(line=line).values_list("balance_id")),
            [(cabinet.pk,)],
        )
        # A group of the old source no longer fits the new one.
        self.assertEqual(
            self.refusal(
                transfers.update_transfer,
                transfer_id=draft,
                revision=2,
                header=self.header(self.cabinet, third),
                lines=[self.tline(1, [self.pick(group, 1)])],
            ),
            "STOCK_GROUP_NOT_FOUND",
        )
        self.assertEqual(
            self.refusal(transfers.discard_transfer, transfer_id=draft, revision=1),
            "STALE_REVISION",
        )
        self.invoke(transfers.discard_transfer, transfer_id=draft, revision=2)
        row.refresh_from_db()
        self.assertEqual((row.status, row.revision), ("DISCARDED", 3))
        self.assertEqual(
            self.refusal(transfers.post_transfer, transfer_id=draft, revision=3),
            "TRANSFER_NOT_DRAFT",
        )
        self.assertEqual(self.events(draft), ["CREATED", "UPDATED", "DISCARDED"])
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (10, 5))

    def test_mov7_transferring_needs_manage_stock_at_both_ends_and_view_stock_at_the_source(self):
        group = self.stock(4)
        lines = [self.tline(1, [self.pick(group, 1)])]

        def attempt():
            return self.tdraft(lines, actor=self.supervisor)

        for permission, location in (
            ("manage_stock", self.shelf),
            ("view_stock", self.shelf),
        ):
            with self.subTest(missing_after=permission), self.assertRaises(CommandDenied):
                attempt()
            self.allow(permission, location)
        with self.assertRaises(CommandDenied):
            attempt()
        self.allow("manage_stock", self.cabinet)
        draft = attempt()
        self.submit(draft, self.supervisor)
        self.assertEqual(self.balance(self.cabinet), 1)

    def test_an_editor_needs_rights_at_the_ends_named_before_and_after(self):
        group = self.stock(4)
        draft = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        third = self.location("Synthetic third shelf")
        for permission, location in (
            ("manage_stock", self.shelf),
            ("view_stock", self.shelf),
            ("manage_stock", third),
        ):
            self.allow(permission, location)
        # The draft's saved destination is the cabinet, which the supervisor may not manage.
        with self.assertRaises(CommandDenied):
            self.invoke(
                transfers.update_transfer,
                self.supervisor,
                transfer_id=draft,
                revision=1,
                header=self.header(destination=third),
                lines=[self.tline(1, [self.pick(group, 1)])],
            )
        with self.assertRaises(CommandDenied):
            self.invoke(transfers.discard_transfer, self.supervisor, transfer_id=draft, revision=1)
        self.assertEqual(InventoryTransfer.objects.get(pk=draft).revision, 1)

    def test_lot3_expired_stock_moves_only_into_quarantine(self):
        expired = self.expired_on_shelf()
        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        group = self.group(**expired)
        lines = [self.tline(2, [self.pick(group, 2)])]
        self.assertEqual(
            self.refusal(transfers.create_transfer, header=self.header(), lines=lines),
            "STOCK_EXPIRED",
        )
        draft = self.tdraft(lines, self.header(destination=quarantine))
        (line,) = self.lines_of(draft)
        self.assertTrue(line.physical_override)
        self.submit(draft)
        self.assertEqual(self.balance(quarantine, **expired), 2)
        self.assertEqual(self.balance(self.shelf, **expired), 1)

    def test_lot3_the_choices_offer_what_each_direction_allows(self):
        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        usable = self.stock(2)
        expired = self.group(**self.expired_on_shelf())
        self.post("RECEIPT", [self.line(quarantine, 4, lot="Q")])
        held = self.group(location_id=quarantine, lot="Q")

        def offered(source, destination, actor=None):
            return [
                (found.balance_id, found.quantity, found.unusable_reasons)
                for found in allocation.choices(
                    actor or self.admin,
                    operation="TRANSFER",
                    item_id=self.item_id,
                    location_id=source,
                    destination_location_id=destination,
                )
            ]

        # Between ordinary locations only usable stock; into quarantine expired stock too, first
        # expiring first; out of quarantine only its unexpired stock.
        self.assertEqual(offered(self.shelf, self.cabinet), [(str(usable.pk), 2, ())])
        self.assertEqual(
            offered(self.shelf, quarantine),
            [(str(expired.pk), 3, ("EXPIRED",)), (str(usable.pk), 2, ())],
        )
        self.assertEqual(offered(quarantine, self.shelf), [(str(held.pk), 4, ("QUARANTINED",))])
        # The same rights as a suggestion: nothing for a user without them.
        with self.assertRaises((CommandDenied, CommandRefused)):
            offered(self.shelf, self.cabinet, self.supervisor)

    def test_lot3_leaving_quarantine_needs_adjust_there(self):
        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        self.post("RECEIPT", [self.line(quarantine, 4, lot="Q")])
        group = self.group(location_id=quarantine, lot="Q")
        header = self.header(quarantine, self.shelf)
        lines = [self.tline(1, [self.pick(group, 1)])]
        for permission, location in (
            ("manage_stock", quarantine),
            ("view_stock", quarantine),
            ("manage_stock", self.shelf),
        ):
            self.allow(permission, location)
        with self.assertRaises(CommandDenied):
            self.tdraft(lines, header, actor=self.supervisor)
        self.allow("adjust", quarantine)
        draft = self.tdraft(lines, header, actor=self.supervisor)
        self.submit(draft, self.supervisor)
        self.assertEqual(self.balance(self.shelf, lot="Q"), 1)

    def test_replaying_an_operation_id_returns_the_original_result(self):
        group = self.stock(4)
        draft = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            first = transfers.post_transfer(transfer_id=draft, revision=1, **context)
            again = transfers.post_transfer(transfer_id=draft, revision=1, **context)
        self.assertEqual(first.body, again.body)
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (3, 1))
        self.assertEqual(LedgerTransaction.objects.filter(transaction_type="TRANSFER").count(), 1)

    def test_another_agencys_item_location_or_transfer_is_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = CatalogItem.objects.create(
            organization=other,
            internal_id="GLV-1",
            name="Other glove",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="OPTIONAL",
            expiry_policy="OPTIONAL",
        )
        self.assertIn(
            self.refusal(
                transfers.create_transfer,
                header=self.header(),
                lines=[self.tline(1, item_id=str(foreign.pk))],
            ),
            {"CATALOG_ITEM_NOT_FOUND", "ITEM_NOT_FOUND"},
        )
        self.assertEqual(
            self.refusal(transfers.post_transfer, transfer_id=str(uuid4()), revision=1),
            "TRANSFER_NOT_FOUND",
        )
        self.assertFalse(InventoryTransfer.objects.exists())

    def test_concurrent_posts_of_the_same_stock_move_it_once(self):
        self.grant(self.supervisor, "ADMINISTRATOR")
        group = self.stock(10)
        first = self.tdraft([self.tline(8, [self.pick(group, 8)])])
        second = self.tdraft([self.tline(8, [self.pick(group, 8)])])

        def submit(args):
            transfer_id, actor = args
            try:
                return self.submit(transfer_id, actor)["transaction_id"]
            except CommandRefused as refused:
                return refused.reason_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, ((first, self.admin), (second, self.supervisor))))
        self.assertIn("INSUFFICIENT_STOCK", results)
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (2, 8))
        self.assertEqual(
            sorted(InventoryTransfer.objects.values_list("status", flat=True)),
            ["DRAFT", "POSTED"],
        )


class TransferDatabaseTests(TransferCase):
    def assertRefused(self, sql, params=()):
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    def test_the_database_keeps_posted_transfers_lines_picks_and_history_unchanged(self):
        group = self.stock(4)
        draft = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        self.submit(draft)
        (line,) = self.lines_of(draft)
        for sql, params in (
            ("UPDATE inventory_transfer SET notes='x', revision=revision+1 WHERE id=%s", [draft]),
            ("DELETE FROM inventory_transfer WHERE id=%s", [draft]),
            ("UPDATE inventory_transfer_line SET quantity=2 WHERE id=%s", [line.pk]),
            ("DELETE FROM inventory_transfer_line WHERE id=%s", [line.pk]),
            ("UPDATE inventory_transfer_pick SET quantity=2 WHERE line_id=%s", [line.pk]),
            ("DELETE FROM inventory_transfer_pick WHERE line_id=%s", [line.pk]),
            ("UPDATE inventory_transfer_event SET sequence=9 WHERE transfer_id=%s", [draft]),
            ("DELETE FROM inventory_transfer_event WHERE transfer_id=%s", [draft]),
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, params)

    def test_rows_change_only_through_their_commands(self):
        group = self.stock(4)
        draft = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        (line,) = self.lines_of(draft)
        for sql, params in (
            ("UPDATE inventory_transfer SET notes='x', revision=revision+1 WHERE id=%s", [draft]),
            (
                "UPDATE inventory_transfer SET status='DISCARDED', revision=revision+1 WHERE id=%s",
                [draft],
            ),
            (
                "UPDATE inventory_transfer SET status='POSTED', posted_at=NOW(6), "
                "revision=revision+1 WHERE id=%s",
                [draft],
            ),
            ("DELETE FROM inventory_transfer_pick WHERE line_id=%s", [line.pk]),
            ("DELETE FROM inventory_transfer_line WHERE id=%s", [line.pk]),
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, params)
        row = InventoryTransfer.objects.get(pk=draft)
        self.assertEqual((row.status, row.revision, row.notes), ("DRAFT", 1, ""))

    def test_a_transfer_is_inserted_only_by_its_create_command(self):
        # INVM-4 (Codex finding on 22b843b8): a raw insert, even of an empty draft between two
        # locations, is refused, so no transfer exists without its CREATED event.
        draft = InventoryTransfer.objects.get(pk=self.tdraft([]))
        insert = (
            "INSERT INTO inventory_transfer (id, organization_id, status, source_location_id,"
            " destination_location_id, notes, revision, created_by_id, created_at)"
            " VALUES (%s, %s, %s, %s, %s, '', 1, %s, %s)"
        )
        for status, destination in (
            ("DRAFT", self.cabinet),
            ("POSTED", self.cabinet),
            ("DRAFT", self.shelf),
        ):
            with self.subTest(status=status, destination=destination):
                self.assertRefused(
                    insert,
                    [
                        new_id(),
                        self.org.pk,
                        status,
                        self.shelf,
                        destination,
                        draft.created_by_id,
                        draft.created_at,
                    ],
                )
        with self.assertRaisesMessage(DatabaseError, "a new transfer needs its create command"):
            with transaction.atomic():
                InventoryTransfer.objects.create(
                    organization=self.org,
                    source_location_id=self.shelf,
                    destination_location_id=self.cabinet,
                    created_by_id=draft.created_by_id,
                    created_at=draft.created_at,
                )
        # A receipt that already has its event admits nothing either.
        with self.assertRaisesMessage(DatabaseError, "a new transfer needs its create command"):
            with transaction.atomic():
                InventoryTransfer.objects.create(
                    id=draft.pk,
                    organization=self.org,
                    source_location_id=self.shelf,
                    destination_location_id=self.cabinet,
                    created_by_id=draft.created_by_id,
                    created_at=draft.created_at,
                )
        self.assertEqual(InventoryTransfer.objects.count(), 1)

    def test_a_transfer_names_its_create_commands_actor_and_time(self):
        # Codex finding on 0065e646: under a running create receipt, the header must still record
        # that command's actor and recorded time, which never change afterwards.
        other = self.supervisor

        class RolledBack(Exception):
            pass

        def insert(transfer_id, created_by, created_at):
            InventoryTransfer.objects.create(
                id=transfer_id,
                organization=self.org,
                source_location_id=self.shelf,
                destination_location_id=self.cabinet,
                created_by=created_by,
                created_at=created_at,
            )

        with self.assertRaises(RolledBack), transaction.atomic():
            transfer_id = new_id()
            receipt = append_receipt(
                organization=self.org,
                operation_id=new_id(),
                actor_user=self.admin,
                command_type="INVENTORY_TRANSFER_CREATE",
                request_digest="0" * 64,
                response_status=200,
                response_body={"transfer_id": transfer_id},
                correlation_id=new_id(),
            )
            later = receipt.recorded_at + datetime.timedelta(seconds=1)
            for created_by, created_at in (
                (other, receipt.recorded_at),
                (self.admin, later),
            ):
                with (
                    self.subTest(created_by=created_by.pk, created_at=created_at),
                    self.assertRaisesMessage(
                        DatabaseError, "a transfer is created by its command actor at its time"
                    ),
                    transaction.atomic(),
                ):
                    insert(transfer_id, created_by, created_at)
            # The command's own actor and time are admitted.
            insert(transfer_id, self.admin, receipt.recorded_at)
            raise RolledBack
        self.assertFalse(InventoryTransfer.objects.exists())

    def test_the_route_fixture_records_a_transfer_as_its_command_does(self):
        row = record_transfer(
            organization=self.org,
            user=self.admin,
            source=StorageLocation.objects.get(pk=self.shelf),
            destination=StorageLocation.objects.get(pk=self.cabinet),
        )
        self.assertEqual((row.status, row.revision), ("DRAFT", 1))
        self.assertEqual(self.events(row.pk), ["CREATED"])
        # The draft it records is an ordinary draft: its command can discard it.
        self.invoke(transfers.discard_transfer, transfer_id=str(row.pk), revision=1)
        self.assertEqual(self.events(row.pk), ["CREATED", "DISCARDED"])

    def test_a_pick_must_be_a_group_of_its_lines_item_at_the_source(self):
        group = self.stock(4)
        cabinet = self.stock(3, self.cabinet)
        draft = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        (line,) = self.lines_of(draft)
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryTransferPick.objects.create(
                organization=self.org, line=line, pick_number=2, balance=cabinet, quantity=1
            )

    def test_events_are_written_only_by_their_commands(self):
        draft = self.tdraft([])
        event = InventoryTransferEvent.objects.get(transfer_id=draft)
        event.pk = new_id()
        event.sequence = 2
        event.event_type = "UPDATED"
        with self.assertRaises(DatabaseError), transaction.atomic():
            event.save(force_insert=True)

    def test_a_posting_must_match_its_picks(self):
        # Inside the real posting command (so the command guards admit the write), a posted
        # header whose transaction does not match its picks is refused and all of it rolls back.
        group = self.stock(4)
        draft = self.tdraft([self.tline(2, [self.pick(group, 2)])])
        real = transfers.ledger.prepare_posting

        def halved(actor, org_id, transaction_id, **kwargs):
            for line in kwargs["lines"]:
                line["quantity"] = 1
            return real(actor, org_id, transaction_id, **kwargs)

        with (
            mock.patch("cya.inventory.transfers.ledger.prepare_posting", side_effect=halved),
            self.assertRaises(DatabaseError),
        ):
            self.submit(draft)
        self.assertEqual(InventoryTransfer.objects.get(pk=draft).status, "DRAFT")
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (4, None))
        self.submit(draft)
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (2, 2))


class TransferReverseGuardTests(TransferCase):
    def test_the_rules_migration_refuses_to_reverse_while_transfer_history_exists(self):
        rules = importlib.import_module("cya.inventory.migrations.0038_transfer_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_transfer_rows(live_apps, editor)
        self.tdraft([])
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_transfer_rows(live_apps, editor)


class TransferPageTests(TransferCase):
    def call(self, view, user, method="get", data=None, **kwargs):
        factory = RequestFactory()
        path = "/inventory/transfers/"
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_the_list_and_pages_show_only_what_the_user_may_see(self):
        response = self.call(transfer_list, self.supervisor)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_TRANSFERS", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertEqual(self.call(transfer_new, self.supervisor).status_code, 403)
        group = self.stock(4)
        draft = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        posted = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        self.submit(posted)
        # IAZ-5: without a right the transfer is absent, not redacted.
        for transfer_id in (draft, posted):
            with self.subTest(transfer_id=transfer_id), self.assertRaises(Http404):
                self.call(transfer_detail, self.supervisor, transfer_id=transfer_id)
        # IAZ-5: viewing stock at only one end is not enough; both ends show a posted transfer.
        self.allow("view_stock", self.cabinet)
        self.allow("view_stock", self.shelf)
        listed = self.call(transfer_list, self.supervisor, data={"show": "posted"})
        self.assertContains(listed, f"/inventory/transfers/{posted}/")
        self.assertEqual(
            self.call(transfer_detail, self.supervisor, transfer_id=posted).status_code, 200
        )
        # A draft is seen only by those who may edit it.
        with self.assertRaises(Http404):
            self.call(transfer_detail, self.supervisor, transfer_id=draft)
        for permission, location in (
            ("manage_stock", self.shelf),
            ("manage_stock", self.cabinet),
        ):
            self.allow(permission, location)
        self.assertEqual(
            self.call(transfer_detail, self.supervisor, transfer_id=draft).status_code, 200
        )
        with self.assertRaises(Http404):
            self.call(transfer_detail, self.supervisor, transfer_id="not-an-id")

    def test_a_user_drafts_with_the_suggested_groups_and_posts_from_the_pages(self):
        group = self.stock(6)
        self.assertEqual(self.call(transfer_new, self.admin).status_code, 200)
        data = {
            "source_location_id": self.shelf,
            "destination_location_id": self.cabinet,
            "notes": "",
            "row_count": "1",
            "line-0-target": self.item_id,
            "line-0-quantity": "4",
            "action": "save",
        }
        created = self.call(transfer_new, self.admin, "post", data)
        self.assertEqual(created.status_code, 302)
        row = InventoryTransfer.objects.get()
        (line,) = self.lines_of(row.pk)
        (pick,) = InventoryTransferPick.objects.filter(line=line)
        self.assertEqual((pick.balance_id, pick.quantity), (group.pk, 4))
        self.assertFalse(line.physical_override)
        page = self.call(transfer_detail, self.admin, transfer_id=str(row.pk))
        self.assertContains(page, "L1")
        posted = self.call(
            transfer_detail,
            self.admin,
            "post",
            {"action": "post", "revision": "1"},
            transfer_id=str(row.pk),
        )
        self.assertEqual(posted.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.status, "POSTED")
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (2, 4))
        again = self.call(
            transfer_detail,
            self.admin,
            "post",
            {"action": "discard", "revision": "2"},
            transfer_id=str(row.pk),
        )
        self.assertEqual(again.status_code, 403)
        listed = self.call(transfer_list, self.admin, data={"show": "posted"})
        self.assertContains(listed, f"/inventory/transfers/{row.pk}/")

    def page_save(self, source, destination, quantity):
        data = {
            "source_location_id": source,
            "destination_location_id": destination,
            "notes": "",
            "row_count": "1",
            "line-0-target": self.item_id,
            "line-0-quantity": str(quantity),
            "action": "save",
        }
        self.assertEqual(self.call(transfer_new, self.admin, "post", data).status_code, 302)
        return InventoryTransfer.objects.get(status="DRAFT")

    def page_post(self, row):
        response = self.call(
            transfer_detail,
            self.admin,
            "post",
            {"action": "post", "revision": str(row.revision)},
            transfer_id=str(row.pk),
        )
        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.status, "POSTED")

    def test_lot3_the_pages_move_expired_stock_in_and_quarantined_stock_out(self):
        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        # Only expired stock on the shelf: a suggestion holds none (LOT-4), so the page takes
        # the expired group this move allows, into quarantine.
        expired = self.expired_on_shelf()
        row = self.page_save(self.shelf, quarantine, 2)
        ((line, picks),) = [
            (line, list(InventoryTransferPick.objects.filter(line=line)))
            for line in self.lines_of(row.pk)
        ]
        self.assertEqual(
            [(pick.balance_id, pick.quantity) for pick in picks],
            [(self.group(**expired).pk, 2)],
        )
        self.assertTrue(line.physical_override)
        self.page_post(row)
        self.assertEqual(self.balance(quarantine, **expired), 2)
        # Out of quarantine: its stock is never suggested, and the expired stock stays there.
        self.post("RECEIPT", [self.line(quarantine, 4, lot="Q")])
        row = self.page_save(quarantine, self.shelf, 3)
        (line,) = self.lines_of(row.pk)
        self.assertEqual(
            [
                (pick.balance_id, pick.quantity)
                for pick in InventoryTransferPick.objects.filter(line=line)
            ],
            [(self.group(location_id=quarantine, lot="Q").pk, 3)],
        )
        self.page_post(row)
        self.assertEqual(
            (self.balance(quarantine, lot="Q"), self.balance(self.shelf, lot="Q")), (1, 3)
        )
        # With usable stock the suggestion comes first, and the expired group is offered by name.
        row = self.page_save(self.shelf, quarantine, 1)
        (line,) = self.lines_of(row.pk)
        (pick,) = InventoryTransferPick.objects.filter(line=line)
        self.assertEqual(pick.balance_id, self.group(lot="Q").pk)
        page = self.call(transfer_detail, self.admin, transfer_id=str(row.pk))
        self.assertContains(page, f'<option value="{self.group(**expired).pk}">')
        self.assertContains(page, "(expired)")

    def test_iaz5_one_end_is_not_enough_to_see_a_posted_or_discarded_transfer(self):
        group = self.stock(4)
        posted = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        self.submit(posted)
        discarded = self.tdraft([self.tline(1, [self.pick(group, 1)])])
        self.invoke(transfers.discard_transfer, self.admin, transfer_id=discarded, revision=1)

        def absent(end):
            for show, transfer_id in (("posted", posted), ("discarded", discarded)):
                with self.subTest(end=end, show=show):
                    listed = self.call(transfer_list, self.supervisor, data={"show": show})
                    self.assertEqual(listed.status_code, 200)
                    self.assertNotContains(listed, f"/inventory/transfers/{transfer_id}/")
                    with self.assertRaises(Http404):
                        self.call(transfer_detail, self.supervisor, transfer_id=transfer_id)
                    found, _more = transfers.visible_transfers(self.supervisor, show.upper())
                    self.assertEqual(found, [])

        self.allow("view_stock", self.shelf)
        absent("source only")
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="view_stock",
                location_id=self.shelf,
                effect="NONE",
                **self.context(self.admin),
            )
        self.allow("view_stock", self.cabinet)
        absent("destination only")
        self.allow("view_stock", self.shelf)
        for transfer_id in (posted, discarded):
            page = self.call(transfer_detail, self.supervisor, transfer_id=transfer_id)
            self.assertEqual(page.status_code, 200)

    def test_iaz5_the_history_leaves_out_versions_the_viewer_cannot_see(self):
        group = self.stock(4)
        lines = [self.tline(1, [self.pick(group, 1)])]
        draft = self.tdraft(lines)
        later = self.location("Synthetic later destination")
        self.invoke(
            transfers.update_transfer,
            self.admin,
            transfer_id=draft,
            revision=1,
            header=self.header(destination=later),
            lines=lines,
        )
        self.submit(draft)
        # A viewer who may view stock at both final ends sees the transfer, but the first
        # version, whose destination they cannot view, is absent from its history, not redacted.
        self.allow("view_stock", self.shelf)
        self.allow("view_stock", later)
        page = self.call(transfer_detail, self.supervisor, transfer_id=draft)
        self.assertContains(page, "Synthetic later destination")
        self.assertNotContains(page, StorageLocation.objects.get(pk=self.cabinet).name)
        self.assertEqual(
            re.findall(r"<summary>(\d+)\. (Created|Saved|Posted)\b", page.content.decode()),
            [("1", "Saved"), ("2", "Posted")],
        )
        # A viewer of every end sees all three versions.
        self.allow("view_stock", self.cabinet)
        page = self.call(transfer_detail, self.supervisor, transfer_id=draft)
        self.assertEqual(
            re.findall(r"<summary>(\d+)\. (Created|Saved|Posted)\b", page.content.decode()),
            [("1", "Created"), ("2", "Saved"), ("3", "Posted")],
        )

    def test_a_refused_save_keeps_what_was_entered(self):
        self.stock(2)
        data = {
            "source_location_id": self.shelf,
            "destination_location_id": self.shelf,
            "notes": "Synthetic note kept",
            "row_count": "0",
            "action": "save",
        }
        response = self.call(transfer_new, self.admin, "post", data)
        self.assertContains(response, "Synthetic note kept", status_code=409)
        self.assertContains(response, "Choose two different locations.", status_code=409)
        self.assertFalse(InventoryTransfer.objects.exists())

    def test_an_unknown_action_or_malformed_revision_changes_nothing(self):
        draft = self.tdraft([])
        for data in ({"action": "explode"}, {"action": "post", "revision": "x"}):
            with self.subTest(data=data):
                response = self.call(transfer_detail, self.admin, "post", data, transfer_id=draft)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(
            self.call(transfer_new, self.admin, "post", {"action": "explode"}).status_code, 400
        )
        self.assertEqual(InventoryTransfer.objects.get(pk=draft).status, "DRAFT")
