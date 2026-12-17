"""The inventory ledger (SPEC 10.7 LED-1 to LED-7, LOT-1 to LOT-3, LCR-2, LCR-3; issue #584)."""

import datetime
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import catalog, ledger
from cya.inventory.commands import create_location, retire_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import (
    CatalogItem,
    LedgerLine,
    LedgerTransaction,
    StockBalance,
    StorageLocation,
)
from cya.inventory.tests.test_catalog import GLOVES
from cya.inventory.tests.test_units import UnitCase
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.transfers import record_transit_location

LATER = "2030-01-31"
PLAIN = {"lot": "", "expiry": None}
NO_POLICIES = {"lot_policy": "NOT_TRACKED", "expiry_policy": "NOT_TRACKED"}
SERVICE = {"kind": "SERVICE", "tracking_mode": None, "lot_policy": None, "expiry_policy": None}


class LedgerCase(UnitCase):
    def setUp(self):
        super().setUp()
        self.item_id = self.create_item()
        self.shelf = self.location("Synthetic supply shelf")
        self.cabinet = self.location("Synthetic cabinet")

    def location(self, name, kind="ORDINARY"):
        return self.invoke(create_location, name=name, kind=kind).body["location_id"]

    def line(self, location_id, quantity, **extra):
        values = {
            "item_id": self.item_id,
            "location_id": location_id,
            "quantity": quantity,
            "lot": "L1",
            "expiry": LATER,
        }
        values.update(extra)
        return values

    def _kwargs(self, transaction_type, lines, extra):
        if transaction_type == "WITHDRAWAL":
            extra.setdefault("destination", "TRAINING")
        if transaction_type == "DISPOSITION":
            extra.setdefault("reason", "Synthetic damaged stock")
        return {"transaction_type": transaction_type, "lines": lines, **extra}

    def post(self, transaction_type, lines, actor=None, **extra):
        kwargs = self._kwargs(transaction_type, lines, extra)
        return self.invoke(ledger.post_transaction, actor, **kwargs).body["transaction_id"]

    def refused(self, transaction_type, lines, actor=None, **extra):
        kwargs = self._kwargs(transaction_type, lines, extra)
        return self.refusal(ledger.post_transaction, actor, **kwargs)

    def balance(self, location_id, lot="L1", expiry=LATER, item_id=None, variant_id=None):
        row = StockBalance.objects.filter(
            item_id=item_id or self.item_id,
            variant_id=variant_id,
            location_id=location_id,
            lot=lot,
            expiry=datetime.date.fromisoformat(expiry) if expiry else None,
        ).first()
        return None if row is None else row.quantity

    def direct_line(
        self, transaction_id, line_number, base_quantity, posted, *, at=None, other=None, lot="L1"
    ):
        """Write a ledger line directly, as a posting does before its transaction."""
        at = at or self.shelf
        expiry = datetime.date.fromisoformat(LATER)
        key = ledger.group_key(
            item_id=self.item_id, variant_id=None, location_id=at, lot=lot, expiry=expiry
        )
        balance = StockBalance.objects.filter(group_key=key).first() or StockBalance.objects.create(
            organization=self.org,
            item_id=self.item_id,
            location_id=at,
            lot=lot,
            expiry=expiry,
            group_key=key,
        )
        return LedgerLine.objects.create(
            organization=self.org,
            ledger_transaction_id=transaction_id,
            line_number=line_number,
            balance=balance,
            item_id=self.item_id,
            location_id=at,
            counterpart_location_id=other,
            lot=lot,
            expiry=datetime.date.fromisoformat(LATER),
            base_quantity=base_quantity,
            quantity=abs(base_quantity),
            unit="each",
            base_per_unit=1,
            effective_at=posted.recorded_at,
        )

    def direct_transaction(self, transaction_id, transaction_type, line_count, posted):
        """Write a transaction directly, attributed to an existing posting's receipt."""
        return LedgerTransaction.objects.create(
            id=transaction_id,
            organization=self.org,
            transaction_type=transaction_type,
            effective_at=posted.recorded_at,
            recorded_at=posted.recorded_at,
            command=posted.command,
            actor_user=self.admin,
            line_count=line_count,
            reason="Synthetic direct write",
        )

    def allow(self, permission, location_id=None, role="SUPERVISOR"):
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role=role,
                permission=permission,
                location_id=location_id,
                effect="ALLOW",
                **self.context(self.admin),
            )


class LedgerCommandTests(LedgerCase):
    def test_a_posting_keeps_what_was_entered_and_moves_the_balance(self):
        box = self.add_unit(self.item_id, "box", 100)
        transaction_id = self.post(
            "RECEIPT",
            [self.line(self.shelf, 3, unit_conversion_id=box), self.line(self.cabinet, 5)],
        )

        row = LedgerTransaction.objects.get(pk=transaction_id)
        receipt = row.command
        self.assertEqual(
            (row.transaction_type, row.line_count, row.destination, row.reason),
            ("RECEIPT", 2, None, ""),
        )
        self.assertEqual(
            (receipt.command_type, receipt.actor_user_id), ("LEDGER_POST", self.admin.pk)
        )
        self.assertEqual(row.effective_at, receipt.recorded_at)
        self.assertEqual(row.recorded_at, receipt.recorded_at)
        self.assertEqual(row.actor_user_id, self.admin.pk)
        self.assertIn("ADMINISTRATOR", row.actor_roles_at_time)
        lines = list(row.lines.order_by("line_number"))
        self.assertEqual(
            [
                (
                    str(line.location_id),
                    line.base_quantity,
                    line.quantity,
                    line.unit,
                    line.unit_conversion_id and str(line.unit_conversion_id),
                    line.base_per_unit,
                    line.lot,
                    line.expiry.isoformat(),
                    line.effective_at,
                )
                for line in lines
            ],
            [
                (self.shelf, 300, 3, "box", box, 100, "L1", LATER, row.effective_at),
                (self.cabinet, 5, 5, "each", None, 1, "L1", LATER, row.effective_at),
            ],
        )
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (300, 5))
        audit = AuditEvent.objects.get(command=receipt, outcome="SUCCEEDED")
        self.assertEqual(
            (audit.target_type, str(audit.target_id)), ("LEDGER_TRANSACTION", transaction_id)
        )

        # CAT-7: retiring the unit later never changes the posted line.
        self.retire_unit(self.item_id, box)
        self.assertEqual(LedgerLine.objects.get(pk=lines[0].pk).base_per_unit, 100)

    def test_withdrawals_transfers_and_disposals_move_stock_between_groups(self):
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        withdrawal = self.post(
            "WITHDRAWAL",
            [self.line(self.shelf, 4)],
            destination="OTHER",
            destination_text="Synthetic drill",
        )
        transfer = self.post(
            "TRANSFER", [self.line(self.shelf, 3, destination_location_id=self.cabinet)]
        )
        self.post("DISPOSITION", [self.line(self.cabinet, 1)])

        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (3, 2))
        row = LedgerTransaction.objects.get(pk=withdrawal)
        self.assertEqual((row.destination, row.destination_text), ("OTHER", "Synthetic drill"))
        self.assertEqual(row.lines.get().base_quantity, -4)
        moved = list(
            LedgerLine.objects.filter(ledger_transaction_id=transfer).order_by("line_number")
        )
        self.assertEqual(
            [
                (str(line.location_id), str(line.counterpart_location_id), line.base_quantity)
                for line in moved
            ],
            [(self.shelf, self.cabinet, -3), (self.cabinet, self.shelf, 3)],
        )
        self.assertEqual({(line.lot, line.expiry.isoformat()) for line in moved}, {("L1", LATER)})
        # LED-3: each balance is the sum of its group's lines. LED-6: the issued consumables and
        # the disposed unit have left the ledger's balances.
        for balance in StockBalance.objects.all():
            self.assertEqual(balance.quantity, ledger.balance_at(balance, timezone.now()))
        self.assertEqual(sum(StockBalance.objects.values_list("quantity", flat=True)), 5)

    def test_a_disposal_needs_a_reason(self):
        """MOV-11: refused without one, in the command and in the database."""
        self.post("RECEIPT", [self.line(self.shelf, 3)])
        for reason in ("", "   ", None):
            with self.subTest(reason=reason):
                self.assertEqual(
                    self.refused("DISPOSITION", [self.line(self.shelf, 1)], reason=reason),
                    "DISPOSITION_REASON_REQUIRED",
                )
        self.assertEqual(LedgerTransaction.objects.count(), 1)
        self.assertEqual(self.balance(self.shelf), 3)
        posted = LedgerTransaction.objects.get()
        with transaction.atomic(), self.assertRaises(DatabaseError):
            transaction_id = str(uuid4())
            self.direct_line(transaction_id, 1, -1, posted)
            LedgerTransaction.objects.create(
                id=transaction_id,
                organization=self.org,
                transaction_type="DISPOSITION",
                effective_at=posted.recorded_at,
                recorded_at=posted.recorded_at,
                command=posted.command,
                actor_user=self.admin,
                line_count=1,
                reason=" ",
            )
        transaction_id = self.post("DISPOSITION", [self.line(self.shelf, 1)], reason=" Broken ")
        self.assertEqual(LedgerTransaction.objects.get(pk=transaction_id).reason, "Broken")
        self.assertEqual(self.balance(self.shelf), 2)

    def test_no_posting_takes_a_group_below_zero(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        for transaction_type, lines in (
            ("WITHDRAWAL", [self.line(self.shelf, 6)]),
            ("WITHDRAWAL", [self.line(self.shelf, 1, lot="L2")]),
            ("TRANSFER", [self.line(self.shelf, 6, destination_location_id=self.cabinet)]),
        ):
            with self.subTest(transaction_type=transaction_type, lot=lines[0]["lot"]):
                self.assertEqual(self.refused(transaction_type, lines), "INSUFFICIENT_STOCK")
        # A refused posting changes nothing, and no group was created for it.
        self.assertEqual(LedgerTransaction.objects.count(), 1)
        self.assertEqual(StockBalance.objects.count(), 1)
        self.assertEqual(self.balance(self.shelf), 5)

        # The database refuses a posting that would leave a group negative.
        posted = LedgerTransaction.objects.get()
        with transaction.atomic(), self.assertRaises(DatabaseError):
            transaction_id = str(uuid4())
            self.direct_line(transaction_id, 1, -6, posted)
            self.direct_transaction(transaction_id, "DISPOSITION", 1, posted)
        self.assertEqual(self.balance(self.shelf), 5)

    def test_posted_transactions_and_lines_are_never_changed_or_deleted(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        posted = LedgerTransaction.objects.get()
        line = LedgerLine.objects.get()
        balance = StockBalance.objects.get()
        for queryset, change in (
            (LedgerTransaction.objects.filter(pk=posted.pk), {"reason": "Edited"}),
            (LedgerLine.objects.filter(pk=line.pk), {"quantity": 6, "base_quantity": 6}),
            (StockBalance.objects.filter(pk=balance.pk), {"quantity": 50}),
            (StockBalance.objects.filter(pk=balance.pk), {"lot": "L2"}),
        ):
            with (
                self.subTest(change=change),
                transaction.atomic(),
                self.assertRaises(DatabaseError),
            ):
                queryset.update(**change)
        for table, row_id in (
            ("ledger_line", line.pk),
            ("ledger_transaction", posted.pk),
            ("stock_balance", balance.pk),
        ):
            with (
                self.subTest(table=table),
                transaction.atomic(),
                connection.cursor() as cursor,
                self.assertRaises(DatabaseError),
            ):
                cursor.execute(f"DELETE FROM {table} WHERE id=%s", [str(row_id)])  # noqa: S608
        # A posted transaction takes no further line.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            self.direct_line(str(posted.pk), 2, 1, posted)
        self.assertEqual(self.balance(self.shelf), 5)

    def test_a_transaction_is_written_once_with_all_its_lines(self):
        """LED-1: writing the transaction seals exactly its lines; it cannot be completed later."""
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        posted = LedgerTransaction.objects.get()
        partial = str(uuid4())
        # Two lines declared, one written: the transaction is refused.
        self.direct_line(partial, 1, 2, posted)
        for line_count in (2, 0):
            with (
                self.subTest(line_count=line_count),
                transaction.atomic(),
                self.assertRaises(DatabaseError),
            ):
                self.direct_transaction(partial, "RECEIPT", line_count, posted)
        # A line no transaction sealed was never posted: it moves nothing and counts nowhere.
        self.assertEqual(self.balance(self.shelf), 5)
        balance = StockBalance.objects.get()
        self.assertEqual(ledger.balance_at(balance, timezone.now()), 5)
        self.assertEqual(ledger.posted_lines().count(), 1)
        # Once sealed, the set is closed: no line is added and none removed.
        self.direct_line(partial, 2, 3, posted)
        self.direct_transaction(partial, "RECEIPT", 2, posted)
        self.assertEqual(self.balance(self.shelf), 10)
        with transaction.atomic(), self.assertRaises(DatabaseError):
            self.direct_line(partial, 3, 1, posted)
        with (
            transaction.atomic(),
            connection.cursor() as cursor,
            self.assertRaises(DatabaseError),
        ):
            cursor.execute("DELETE FROM ledger_line WHERE ledger_transaction_id=%s", [partial])
        # A line of a type's wrong direction is refused when its transaction seals it.
        wrong = str(uuid4())
        self.direct_line(wrong, 1, -1, posted)
        with transaction.atomic(), self.assertRaises(DatabaseError):
            self.direct_transaction(wrong, "RECEIPT", 1, posted)
        # An unsealed line is kept like every line, but nothing was posted.
        with (
            transaction.atomic(),
            connection.cursor() as cursor,
            self.assertRaises(DatabaseError),
        ):
            cursor.execute("DELETE FROM ledger_line WHERE ledger_transaction_id=%s", [wrong])
        self.assertEqual(self.balance(self.shelf), 10)
        self.assertEqual(ledger.posted_lines().count(), 3)

    def test_a_transfer_moves_stock_and_never_creates_or_loses_it(self):
        """MOV-7: each transfer line has its opposite leg, and each group sums to zero."""
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        posted = LedgerTransaction.objects.get()
        shelf, cabinet = self.shelf, self.cabinet
        for label, legs in (
            ("unequal legs", [(shelf, cabinet, -5, "L1"), (cabinet, shelf, 3, "L1")]),
            ("one leg", [(shelf, cabinet, -5, "L1")]),
            ("another lot", [(shelf, cabinet, -5, "L1"), (cabinet, shelf, 5, "L2")]),
            ("lot differing in case", [(shelf, cabinet, -5, "L1"), (cabinet, shelf, 5, "l1")]),
            ("not swapped", [(shelf, cabinet, -5, "L1"), (cabinet, cabinet, 5, "L1")]),
            (
                "two outs, one in",
                [(shelf, cabinet, -2, "L1"), (shelf, cabinet, -2, "L1"), (cabinet, shelf, 2, "L1")],
            ),
        ):
            transaction_id = str(uuid4())
            with self.subTest(label), transaction.atomic(), self.assertRaises(DatabaseError):
                for number, (at, other, quantity, lot) in enumerate(legs, start=1):
                    self.direct_line(
                        transaction_id, number, quantity, posted, at=at, other=other, lot=lot
                    )
                self.direct_transaction(transaction_id, "TRANSFER", len(legs), posted)
        transaction_id = str(uuid4())
        self.direct_line(transaction_id, 1, -4, posted, at=shelf, other=cabinet)
        self.direct_line(transaction_id, 2, 4, posted, at=cabinet, other=shelf)
        self.direct_transaction(transaction_id, "TRANSFER", 2, posted)
        self.assertEqual((self.balance(shelf), self.balance(cabinet)), (6, 4))
        self.assertEqual(sum(StockBalance.objects.values_list("quantity", flat=True)), 10)

    def test_lots_differing_only_in_case_are_different_groups(self):
        """LOT-1: a lot is matched exactly, in the command and in the database."""
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        self.post("RECEIPT", [{**self.line(self.shelf, 2), "lot": "l1"}])
        upper = StockBalance.objects.get(lot="L1", location_id=self.shelf)
        lower = StockBalance.objects.exclude(pk=upper.pk).get(location_id=self.shelf)
        self.assertEqual((lower.lot, upper.quantity, lower.quantity), ("l1", 5, 2))
        posted = LedgerTransaction.objects.first()
        # A line naming lot l1 cannot be written against the L1 group.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            LedgerLine.objects.create(
                organization=self.org,
                ledger_transaction_id=str(uuid4()),
                line_number=1,
                balance=upper,
                item_id=self.item_id,
                location_id=self.shelf,
                lot="l1",
                expiry=upper.expiry,
                base_quantity=-1,
                quantity=1,
                unit="each",
                base_per_unit=1,
                effective_at=posted.recorded_at,
            )
        self.assertEqual(self.balance(self.shelf), 5)

    def test_the_database_creates_groups_empty_for_stockable_targets_only(self):
        expiry = datetime.date.fromisoformat(LATER)

        def group(item_id, variant_id=None, **extra):
            values = {
                "organization": self.org,
                "item_id": item_id,
                "variant_id": variant_id,
                "location_id": self.shelf,
                "lot": "",
                "expiry": expiry,
            }
            values.update(extra)
            values.setdefault(
                "group_key",
                ledger.group_key(
                    item_id=item_id,
                    variant_id=variant_id,
                    location_id=self.shelf,
                    lot=values["lot"],
                    expiry=values["expiry"],
                ),
            )
            return StockBalance.objects.create(**values)

        service = self.create_item(internal_id="SVC-1", **SERVICE)
        asset = self.create_item(internal_id="AED-1", tracking_mode="INDIVIDUAL")
        parent = self.create_item(internal_id="GWN-1")
        self.add_variant(parent, "GWN-1-L", {"Size": "L"})
        for label, kwargs in (
            ("not empty", {"item_id": self.item_id, "quantity": 3}),
            ("wrong key", {"item_id": self.item_id, "group_key": "0" * 64}),
            ("service", {"item_id": service}),
            ("asset", {"item_id": asset}),
            ("parent with variants", {"item_id": parent}),
        ):
            with self.subTest(label), transaction.atomic(), self.assertRaises(DatabaseError):
                group(**kwargs)
        # A lot may hold any text, the key's separator included.
        self.assertEqual(group(self.item_id, lot="Lot|2030-01-31").quantity, 0)

    def test_replaying_an_operation_id_returns_the_original_result(self):
        context = self.context(self.admin)
        lines = [self.line(self.shelf, 5)]
        with test_agency_modules({INVENTORY}):
            first = ledger.post_transaction(transaction_type="RECEIPT", lines=lines, **context)
            again = ledger.post_transaction(transaction_type="RECEIPT", lines=lines, **context)
        self.assertEqual(first.body, again.body)
        self.assertTrue(again.replayed)
        self.assertEqual(LedgerTransaction.objects.count(), 1)
        self.assertEqual(self.balance(self.shelf), 5)

    def test_each_posting_needs_its_permission_at_every_location(self):
        self.post("RECEIPT", [self.line(self.shelf, 10), self.line(self.cabinet, 10)])
        for transaction_type in ("RECEIPT", "WITHDRAWAL"):
            with self.subTest(transaction_type), self.assertRaises(CommandDenied):
                self.post(transaction_type, [self.line(self.shelf, 1)], actor=self.crew)
        self.allow("withdraw", self.shelf)
        self.post("WITHDRAWAL", [self.line(self.shelf, 1)], actor=self.supervisor)
        for transaction_type, lines in (
            ("WITHDRAWAL", [self.line(self.cabinet, 1)]),
            ("RECEIPT", [self.line(self.shelf, 1)]),
            ("DISPOSITION", [self.line(self.shelf, 1)]),
            ("TRANSFER", [self.line(self.shelf, 1, destination_location_id=self.cabinet)]),
        ):
            with self.subTest(transaction_type), self.assertRaises(CommandDenied):
                self.post(transaction_type, lines, actor=self.supervisor)
        # MOV-7: a transfer needs manage stock at both ends.
        self.allow("manage_stock", self.shelf)
        transfer = [self.line(self.shelf, 1, destination_location_id=self.cabinet)]
        with self.assertRaises(CommandDenied):
            self.post("TRANSFER", transfer, actor=self.supervisor)
        self.allow("manage_stock", self.cabinet)
        self.post("TRANSFER", transfer, actor=self.supervisor)
        self.allow("adjust", self.cabinet)
        self.post("DISPOSITION", [self.line(self.cabinet, 1)], actor=self.supervisor)
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (8, 10))
        denied = AuditEvent.objects.filter(action="LEDGER_POST", outcome="DENIED")
        self.assertEqual(denied.count(), 7)

    def test_stock_is_held_by_stockable_consumable_or_returnable_targets(self):
        parent = self.create_item(internal_id="GWN-1", **NO_POLICIES)
        large = self.add_variant(parent, "GWN-1-L", {"Size": "L"})
        other = self.create_item(internal_id="GWN-2")
        other_variant = self.add_variant(other, "GWN-2-L", {"Size": "L"})
        service = self.create_item(internal_id="SVC-1", **SERVICE)
        asset = self.create_item(internal_id="AED-1", tracking_mode="INDIVIDUAL")
        radio = self.create_item(internal_id="RAD-1", tracking_mode="RETURNABLE", **NO_POLICIES)
        for extra, reason in (
            ({"item_id": parent, **PLAIN}, "VARIANT_REQUIRED"),
            (
                {"item_id": parent, "variant_id": other_variant, **PLAIN},
                "CATALOG_VARIANT_NOT_FOUND",
            ),
            ({"item_id": service, **PLAIN}, "ITEM_NOT_STOCKED"),
            ({"item_id": asset}, "ITEM_IS_ASSET"),
        ):
            with self.subTest(reason):
                self.assertEqual(
                    self.refused("RECEIPT", [self.line(self.shelf, 1, **extra)]), reason
                )
        self.post("RECEIPT", [self.line(self.shelf, 2, item_id=parent, variant_id=large, **PLAIN)])
        self.assertEqual(self.balance(self.shelf, "", None, item_id=parent, variant_id=large), 2)
        # A returnable quantity is ledger stock, but issuing it is an assignment (PROP-5).
        self.post("RECEIPT", [self.line(self.shelf, 2, item_id=radio, **PLAIN)])
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.shelf, 1, item_id=radio, **PLAIN)]),
            "PROPERTY_ASSIGNMENT_REQUIRED",
        )
        self.post(
            "TRANSFER",
            [
                self.line(
                    self.shelf, 1, item_id=radio, destination_location_id=self.cabinet, **PLAIN
                )
            ],
        )
        # An inactive item is neither received nor issued (CAT-1, #610), but its stock can still
        # be moved.
        self.post("RECEIPT", [self.line(self.shelf, 3)])
        self.invoke(catalog.set_item_active, item_id=self.item_id, revision=1, active=False)
        self.assertEqual(
            self.refused("RECEIPT", [self.line(self.shelf, 1)]), "CATALOG_ITEM_INACTIVE"
        )
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.shelf, 1)]), "CATALOG_ITEM_INACTIVE"
        )
        self.post("TRANSFER", [self.line(self.shelf, 1, destination_location_id=self.cabinet)])
        self.assertEqual(self.balance(self.shelf), 2)

    def test_lot_and_expiry_follow_the_items_policies_and_expired_stock_is_not_used(self):
        tape = self.create_item(
            internal_id="TAPE-1", lot_policy="NOT_TRACKED", expiry_policy="OPTIONAL"
        )
        self.assertEqual(
            self.refused("RECEIPT", [self.line(self.shelf, 1, item_id=tape, expiry=None)]),
            "LOT_NOT_TRACKED",
        )
        self.assertEqual(
            self.refused("RECEIPT", [self.line(self.shelf, 1, expiry=None)]), "EXPIRY_REQUIRED"
        )
        # LOT-1: an optional value may be blank; blank stock is its own group (LOT-2).
        self.post("RECEIPT", [self.line(self.shelf, 1, item_id=tape, **PLAIN)])
        self.post("RECEIPT", [self.line(self.shelf, 1, lot=""), self.line(self.shelf, 2, lot="L2")])
        self.post("RECEIPT", [self.line(self.shelf, 4)])
        self.assertEqual(
            (
                self.balance(self.shelf, ""),
                self.balance(self.shelf, "L2"),
                self.balance(self.shelf),
                self.balance(self.shelf, "", None, item_id=tape),
            ),
            (1, 2, 4, 1),
        )

        # LOT-3: usable through the expiration date in the agency's time zone. Stock received two
        # days ago, before it expired yesterday, is still on the shelf but no longer usable.
        today = timezone.now().astimezone(ZoneInfo(self.org.station_zone)).date()
        yesterday = (today - datetime.timedelta(days=1)).isoformat()
        current = {"lot": "TODAY", "expiry": today.isoformat()}
        old = {"lot": "OLD", "expiry": yesterday}
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 3, **old)],
            effective_at=timezone.now() - datetime.timedelta(days=2),
            reason="Synthetic receipt entered late",
        )
        self.post("RECEIPT", [self.line(self.shelf, 3, **current)])
        self.post("WITHDRAWAL", [self.line(self.shelf, 1, **current)])
        quarantine = self.location("Synthetic quarantine bin", kind="QUARANTINE")
        # Stock arriving already expired goes only to a quarantine location.
        for transaction_type in ("RECEIPT", "OPENING_BALANCE", "RETURN"):
            with self.subTest(transaction_type):
                self.assertEqual(
                    self.refused(transaction_type, [self.line(self.cabinet, 1, **old)]),
                    "STOCK_EXPIRED",
                )
                self.post(transaction_type, [self.line(quarantine, 1, **old)])
        self.assertEqual(self.balance(quarantine, "OLD", yesterday), 3)
        self.assertIsNone(self.balance(self.cabinet, "OLD", yesterday))
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.shelf, 1, **old)]), "STOCK_EXPIRED"
        )
        self.assertEqual(
            self.refused(
                "TRANSFER", [self.line(self.shelf, 1, destination_location_id=self.cabinet, **old)]
            ),
            "STOCK_EXPIRED",
        )
        self.post("TRANSFER", [self.line(self.shelf, 2, destination_location_id=quarantine, **old)])
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(quarantine, 1, **old)]), "LOCATION_QUARANTINED"
        )
        # LOT-3: expired stock leaves quarantine only by disposition (issue #585).
        self.assertEqual(
            self.refused(
                "TRANSFER", [self.line(quarantine, 1, destination_location_id=self.shelf, **old)]
            ),
            "STOCK_EXPIRED",
        )
        self.post("DISPOSITION", [self.line(quarantine, 5, **old)])
        self.assertEqual(self.balance(quarantine, "OLD", yesterday), 0)
        self.assertEqual(self.balance(self.shelf, "OLD", yesterday), 1)

    def test_postings_name_active_locations_and_a_location_with_stock_stays_active(self):
        retired = self.location("Synthetic old shelf")
        self.invoke(retire_location, location_id=retired)
        in_transit = record_transit_location(
            organization=self.org, user=self.supervisor, name="Synthetic in transit"
        )
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = StorageLocation.objects.create(organization=other, name="Other shelf")
        for location_id, reason in (
            (retired, "LOCATION_RETIRED"),
            (str(in_transit.pk), "LOCATION_NOT_POSTABLE"),
            (str(foreign.pk), "LOCATION_NOT_FOUND"),
        ):
            with self.subTest(reason):
                self.assertEqual(self.refused("RECEIPT", [self.line(location_id, 1)]), reason)
        self.post("RECEIPT", [self.line(self.cabinet, 2)])
        self.assertEqual(
            self.refusal(retire_location, location_id=self.cabinet), "LOCATION_HAS_STOCK"
        )
        self.post("WITHDRAWAL", [self.line(self.cabinet, 2)])
        self.invoke(retire_location, location_id=self.cabinet)
        self.assertEqual(StorageLocation.objects.get(pk=self.cabinet).state, "RETIRED")

    def test_another_agencys_item_is_not_found_and_the_database_keeps_rows_in_their_agency(self):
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
        self.assertEqual(
            self.refused("RECEIPT", [self.line(self.shelf, 1, item_id=str(foreign.pk))]),
            "CATALOG_ITEM_NOT_FOUND",
        )
        with transaction.atomic(), self.assertRaises(DatabaseError):
            StockBalance.objects.create(
                organization=self.org,
                item=foreign,
                location_id=self.shelf,
                group_key=ledger.group_key(
                    item_id=foreign.pk, variant_id=None, location_id=self.shelf, lot="", expiry=None
                ),
            )
        self.assertFalse(StockBalance.objects.exists())

    def test_an_item_with_posted_stock_keeps_its_settings(self):
        self.assertFalse(ledger.has_posted_lines(item_id=self.item_id))
        self.post("RECEIPT", [self.line(self.shelf, 1)])
        self.assertTrue(ledger.has_posted_lines(item_id=self.item_id))
        self.assertEqual(
            self.refusal(
                catalog.update_item,
                item_id=self.item_id,
                revision=1,
                values={**GLOVES, "tracking_mode": "RETURNABLE"},
            ),
            "ITEM_HAS_POSTED_TRANSACTIONS",
        )
        self.assertEqual(
            self.refusal(
                catalog.create_variant,
                item_id=self.item_id,
                values={"internal_id": "GLV-1-S", "attributes": {"Size": "S"}},
            ),
            "ITEM_HAS_POSTED_TRANSACTIONS",
        )

    def test_invalid_input_is_refused_with_a_reason(self):
        good = self.line(self.shelf, 1)
        receipt = {"transaction_type": "RECEIPT"}
        cases = (
            ({"transaction_type": "ADJUSTMENT", "lines": [good]}, "INVALID_TRANSACTION_TYPE"),
            ({**receipt, "lines": []}, "INVALID_LINES"),
            ({**receipt, "lines": [good] * 201}, "INVALID_LINES"),
            ({**receipt, "lines": [{**good, "cost": 1}]}, "INVALID_LINE"),
            ({**receipt, "lines": [{**good, "quantity": 0}]}, "INVALID_QUANTITY"),
            ({**receipt, "lines": [{**good, "quantity": "2"}]}, "INVALID_QUANTITY"),
            ({**receipt, "lines": [{**good, "lot": "L\x07"}]}, "INVALID_LOT"),
            ({**receipt, "lines": [{**good, "lot": "L" * 101}]}, "INVALID_LOT"),
            ({**receipt, "lines": [{**good, "expiry": "2030-02-30"}]}, "INVALID_EXPIRY"),
            ({**receipt, "lines": [{**good, "item_id": "x"}]}, "CATALOG_ITEM_NOT_FOUND"),
            (
                {**receipt, "lines": [{**good, "unit_conversion_id": str(self.org.pk)}]},
                "UNIT_NOT_AVAILABLE",
            ),
            ({"transaction_type": "TRANSFER", "lines": [good]}, "INVALID_LINE"),
            (
                {
                    "transaction_type": "TRANSFER",
                    "lines": [{**good, "destination_location_id": self.shelf}],
                },
                "TRANSFER_SAME_LOCATION",
            ),
            (
                {**receipt, "lines": [{**good, "destination_location_id": self.cabinet}]},
                "INVALID_LINE",
            ),
            ({**receipt, "lines": [good], "destination": "TRAINING"}, "INVALID_DESTINATION"),
            (
                {"transaction_type": "WITHDRAWAL", "lines": [good], "destination": "MOON"},
                "INVALID_DESTINATION",
            ),
            (
                {"transaction_type": "WITHDRAWAL", "lines": [good], "destination": "OTHER"},
                "DESTINATION_EXPLANATION_REQUIRED",
            ),
            ({**receipt, "lines": [good, good]}, "DUPLICATE_STOCK_GROUP"),
            (
                {**receipt, "lines": [good], "effective_at": "2026-01-01", "reason": "Late"},
                "INVALID_EFFECTIVE_AT",
            ),
        )
        for kwargs, reason in cases:
            with self.subTest(reason=reason, case=str(kwargs)[:80]):
                self.assertEqual(self.refusal(ledger.post_transaction, **kwargs), reason)
        self.assertFalse(LedgerTransaction.objects.exists())
        self.assertFalse(StockBalance.objects.exists())

    def test_concurrent_withdrawals_of_the_last_stock_have_one_winner(self):
        self.grant(self.supervisor, "ADMINISTRATOR")
        self.post("RECEIPT", [self.line(self.shelf, 5)])

        def withdraw(actor):
            try:
                return self.post("WITHDRAWAL", [self.line(self.shelf, 4)], actor=actor)
            except Exception as error:  # noqa: BLE001 - the loser's refusal is the result
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(withdraw, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, str) for result in results), 1)
        losers = [result for result in results if not isinstance(result, str)]
        self.assertIsInstance(losers[0], CommandRefused)
        self.assertEqual(losers[0].reason_code, "INSUFFICIENT_STOCK")
        self.assertEqual(self.balance(self.shelf), 1)
        self.assertEqual(LedgerTransaction.objects.filter(transaction_type="WITHDRAWAL").count(), 1)


class LedgerBackdatingTests(LedgerCase):
    def test_a_backdated_posting_needs_the_permission_and_a_reason(self):
        earlier = timezone.now() - datetime.timedelta(hours=1)
        self.assertEqual(
            self.refused("RECEIPT", [self.line(self.shelf, 1)], effective_at=earlier),
            "BACKDATING_REASON_REQUIRED",
        )
        self.assertEqual(
            self.refused(
                "RECEIPT",
                [self.line(self.shelf, 1)],
                effective_at=timezone.now() + datetime.timedelta(hours=1),
                reason="Synthetic typo",
            ),
            "EFFECTIVE_AT_IN_FUTURE",
        )
        self.allow("manage_stock")
        why = {"effective_at": earlier, "reason": "Synthetic paper receipt"}
        with self.assertRaises(CommandDenied):
            self.post("RECEIPT", [self.line(self.shelf, 1)], actor=self.supervisor, **why)
        transaction_id = self.post("RECEIPT", [self.line(self.shelf, 1)], **why)
        row = LedgerTransaction.objects.get(pk=transaction_id)
        self.assertEqual(row.effective_at, earlier)
        self.assertGreater(row.recorded_at, earlier)
        self.assertEqual(row.reason, "Synthetic paper receipt")
        self.assertEqual(row.lines.get().effective_at, earlier)

    def test_no_backdated_posting_leaves_any_later_instant_negative(self):
        now = timezone.now()
        instants = [now - datetime.timedelta(minutes=minutes) for minutes in (150, 120, 90, 60)]
        why = {"reason": "Synthetic paper record entered late"}
        self.post("RECEIPT", [self.line(self.shelf, 10)], effective_at=instants[1], **why)
        self.post("WITHDRAWAL", [self.line(self.shelf, 8)], effective_at=instants[3], **why)
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        balance = StockBalance.objects.get()
        self.assertEqual(balance.quantity, 7)

        # Before the first receipt there was nothing to take.
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.shelf, 1)], effective_at=instants[0], **why),
            "INSUFFICIENT_STOCK",
        )
        # Taking 4 ninety minutes ago would leave -2 an hour ago, though 7 are there now.
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.shelf, 4)], effective_at=instants[2], **why),
            "INSUFFICIENT_STOCK",
        )
        self.post("WITHDRAWAL", [self.line(self.shelf, 2)], effective_at=instants[2], **why)
        # A further line at that instant comes after the one already recorded there.
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.shelf, 1)], effective_at=instants[2], **why),
            "INSUFFICIENT_STOCK",
        )
        balance.refresh_from_db()
        self.assertEqual(balance.quantity, 5)
        self.assertEqual(
            [ledger.balance_at(balance, instant) for instant in instants], [0, 10, 8, 0]
        )
        self.assertEqual(ledger.balance_at(balance, timezone.now()), 5)
        self.assertEqual(CommandReceipt.objects.filter(command_type="LEDGER_POST").count(), 4)

    def test_a_backdated_posting_counts_the_stock_already_there_at_its_instant(self):
        now = timezone.now()
        day = datetime.timedelta(days=1)
        why = {"reason": "Synthetic paper record entered late"}
        # Received 10 twenty days ago, withdrew 4 ten days ago, received 10 today.
        self.post("RECEIPT", [self.line(self.shelf, 10)], effective_at=now - 20 * day, **why)
        self.post("WITHDRAWAL", [self.line(self.shelf, 4)], effective_at=now - 10 * day, **why)
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        # Taking 6 fifteen days ago uses the 10 on hand then and leaves 0 ten days ago.
        self.post("WITHDRAWAL", [self.line(self.shelf, 6)], effective_at=now - 15 * day, **why)
        balance = StockBalance.objects.get()
        self.assertEqual(
            [ledger.balance_at(balance, now - days * day) for days in (20, 15, 10)], [10, 4, 0]
        )
        self.assertEqual(balance.quantity, 10)
        # One more, at any instant before today's receipt, would take ten days ago below zero.
        for days in (19, 12, 10):
            with self.subTest(days=days):
                self.assertEqual(
                    self.refused(
                        "WITHDRAWAL",
                        [self.line(self.shelf, 1)],
                        effective_at=now - days * day,
                        **why,
                    ),
                    "INSUFFICIENT_STOCK",
                )
        self.post("WITHDRAWAL", [self.line(self.shelf, 10)])
        self.assertEqual(StockBalance.objects.get().quantity, 0)
