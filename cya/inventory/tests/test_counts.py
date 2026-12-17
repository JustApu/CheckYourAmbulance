"""Spot counts and count sessions (SPEC 10.10 CNT-1 to CNT-3, STO-2, IAZ-5; issue #598).

Expected quantities and count differences (CNT-4) are issue #599; nothing here computes them.
"""

import datetime
import importlib
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import catalog, counts
from cya.inventory.commands import (
    create_location,
    move_location,
    restore_location,
    retire_location,
)
from cya.inventory.count_views import count_detail, count_list, count_new, spot_new
from cya.inventory.home_views import home as inventory_home
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    InventoryCount,
    InventoryCountEvent,
    InventoryCountGroup,
    InventoryCountLine,
    LedgerTransaction,
    StockBalance,
    StorageLocation,
)
from cya.inventory.tests.test_allocation import AllocationCase
from cya.inventory.tests.test_catalog import GLOVES
from cya.inventory.tests.test_ledger import LATER
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.pages import page_text

# A quantity on hand no count page may show: valid to receive (at most 1,000,000), and six
# digits, so it is very unlikely to appear inside an id on the page by chance.
BLIND = 987653


class CountCase(AllocationCase):
    def stock(self, quantity, location_id=None, **extra):
        self.post("RECEIPT", [self.line(location_id or self.shelf, quantity, **extra)])
        return self.group(location_id=location_id, lot=extra.get("lot", "L1"))

    def open(self, actor=None, **scope):
        scope.setdefault("location_id", self.shelf)
        return self.invoke(counts.open_count, actor, scope=scope).body

    def record(self, count_id, lines, actor=None):
        return self.invoke(counts.record_lines, actor, count_id=count_id, lines=lines).body

    def finish(self, count_id, actor=None):
        row = InventoryCount.objects.get(pk=count_id)
        return self.invoke(
            counts.finish_count, actor, count_id=count_id, revision=row.revision
        ).body

    def worklist(self, count_id):
        return list(InventoryCountGroup.objects.filter(count_id=count_id).order_by("group_number"))

    def lines_of(self, count_id):
        return list(InventoryCountLine.objects.filter(count_id=count_id).order_by("line_number"))

    def identity(self, quantity, location_id=None, lot="L1", expiry=LATER, **extra):
        return {
            "location_id": location_id or self.shelf,
            "item_id": self.item_id,
            "lot": lot,
            "expiry": expiry,
            "quantity": quantity,
            **extra,
        }

    def assertRefused(self, sql, params):
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    def set_grant(self, permission, location_id, effect, role="SUPERVISOR"):
        """Set an ALLOW, DENY or NONE revision of one grant."""
        from cya.inventory.grants import set_inventory_grant

        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role=role,
                permission=permission,
                location_id=location_id,
                effect=effect,
                **self.context(self.admin),
            )


class OpeningTests(CountCase):
    def test_opening_captures_a_blind_worklist_of_the_groups_in_scope(self):
        bin_id = self.invoke(
            create_location, name="Synthetic shelf bin", parent_id=self.shelf
        ).body["location_id"]
        first = self.stock(5)
        second = self.stock(2, lot="L2")
        below = self.stock(3, bin_id)
        self.stock(4, self.cabinet)
        self.post("WITHDRAWAL", [self.line(self.shelf, 2, lot="L2")])
        body = self.open(title="Synthetic quarterly count")
        groups = self.worklist(body["count_id"])
        # The emptied group is not listed; the bin beneath the shelf is; the cabinet is not.
        self.assertEqual({group.balance_id for group in groups}, {first.pk, below.pk})
        self.assertNotIn(second.pk, {group.balance_id for group in groups})
        self.assertEqual(body["group_count"], 2)
        self.assertEqual([group.group_number for group in groups], [1, 2])
        # No quantity is stored with the worklist (CNT-1, blind).
        fields = {field.name for field in InventoryCountGroup._meta.get_fields()}
        self.assertFalse({"quantity", "expected_quantity", "counted_quantity"} & fields)
        row = InventoryCount.objects.get(pk=body["count_id"])
        self.assertEqual((row.kind, row.status, row.revision), ("SESSION", "OPEN", 1))
        (event,) = InventoryCountEvent.objects.filter(count=row)
        self.assertEqual((event.event_type, event.sequence), ("OPENED", 1))
        self.assertEqual(len(event.snapshot["groups"]), 2)
        self.assertEqual(event.snapshot["lines"], [])
        self.assertNotIn(str(BLIND), page_text(event.snapshot))
        self.assertTrue(
            AuditEvent.objects.filter(
                target_type="INVENTORY_COUNT", target_id=body["count_id"]
            ).exists()
        )

    def test_the_scope_narrows_to_one_category_or_one_item(self):
        self.stock(5)
        masks = self.create_item(internal_id="MSK-1", name="Synthetic mask", category="Airway")
        self.post("RECEIPT", [self.line(self.shelf, 3, item_id=masks)])
        by_category = self.open(category="Airway")["count_id"]
        self.assertEqual({str(group.item_id) for group in self.worklist(by_category)}, {str(masks)})
        self.assertEqual(self.open(category="airway")["group_count"], 0)
        by_item = self.open(item_id=self.item_id)["count_id"]
        self.assertEqual(
            {str(group.item_id) for group in self.worklist(by_item)}, {str(self.item_id)}
        )
        for scope, reason in (
            ({"location_id": self.shelf, "category": "Airway", "item_id": masks}, "INVALID_SCOPE"),
            ({"location_id": self.shelf, "variant_id": str(uuid4())}, "INVALID_SCOPE"),
            ({"category": "Airway"}, "LOCATION_REQUIRED"),
            ({"location_id": self.shelf, "bogus": 1}, "INVALID_COUNT"),
            ({"location_id": self.shelf, "title": "x" * 201}, "INVALID_TITLE"),
            ({"location_id": str(uuid4())}, "LOCATION_NOT_FOUND"),
            ({"location_id": self.shelf, "item_id": str(uuid4())}, "CATALOG_ITEM_NOT_FOUND"),
        ):
            with self.subTest(scope=scope):
                self.assertEqual(self.refusal(counts.open_count, scope=scope), reason)

    def test_a_category_scope_is_exact_before_the_worklist_cap(self):
        # Codex finding on #679: case variants of the category, ordered first, must neither fill
        # the bounded query nor hide an exact match (the column's collation ignores case).
        variant = self.create_item(internal_id="AWY-1", name="Synthetic airway", category="airway")
        for lot in ("L1", "L2", "L3"):
            self.post("RECEIPT", [self.line(self.shelf, 2, item_id=variant, lot=lot)])
        masks = self.create_item(internal_id="MSK-1", name="Synthetic mask", category="Airway")
        self.post("RECEIPT", [self.line(self.shelf, 3, item_id=masks)])
        with mock.patch.object(counts, "MAX_GROUPS", 2):
            body = self.open(category="Airway")
            self.assertEqual(body["group_count"], 1)
            self.assertEqual(
                {str(group.item_id) for group in self.worklist(body["count_id"])}, {str(masks)}
            )
            # Three exact groups of the other spelling are over the cap and refused.
            self.assertEqual(
                self.refusal(
                    counts.open_count, scope={"location_id": self.shelf, "category": "airway"}
                ),
                "COUNT_SCOPE_TOO_LARGE",
            )

    def test_opening_needs_manage_stock_and_view_stock_at_the_scope_location(self):
        self.stock(5)
        with self.assertRaises(CommandDenied):
            self.open(self.supervisor)
        # The sheet lists the location's stock groups, which only view stock shows (CNT-1,
        # IAZ-1). Manage stock includes view stock (#686), but a view-stock deny at the location
        # takes both away, so manage stock there is not enough.
        self.set_grant("view_stock", self.cabinet, "DENY")
        self.allow("manage_stock", self.cabinet)
        with self.assertRaises(CommandDenied):
            self.open(self.supervisor, location_id=self.cabinet)
        self.assertFalse(InventoryCount.objects.exists())
        # View stock alone is not enough either.
        self.allow("view_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.open(self.supervisor)
        self.allow("manage_stock", self.shelf)
        body = self.open(self.supervisor)
        self.assertEqual(body["group_count"], 1)
        # Once the deny is cleared, manage stock alone at the cabinet opens a count there.
        self.set_grant("view_stock", self.cabinet, "NONE")
        self.assertIn("count_id", self.open(self.supervisor, location_id=self.cabinet))

    def test_another_agencys_location_item_and_count_are_not_found(self):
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
            self.refusal(
                counts.open_count, scope={"location_id": self.shelf, "item_id": str(foreign.pk)}
            ),
            "CATALOG_ITEM_NOT_FOUND",
        )
        self.assertEqual(
            self.refusal(counts.spot_count, line=self.identity(1, item_id=str(foreign.pk))),
            "CATALOG_ITEM_NOT_FOUND",
        )
        self.assertEqual(
            self.refusal(counts.record_lines, count_id=str(uuid4()), lines=[self.identity(1)]),
            "COUNT_NOT_FOUND",
        )
        self.assertFalse(InventoryCount.objects.exists())


class RecordingTests(CountCase):
    def setUp(self):
        super().setUp()
        self.first = self.stock(5)
        self.second = self.stock(2, lot="L2")
        self.count_id = self.open()["count_id"]
        self.groups = self.worklist(self.count_id)

    def test_counts_not_found_and_unexpected_stock_are_recorded_as_lines(self):
        first, second = self.groups
        body = self.record(
            self.count_id,
            [
                {"group_id": str(first.pk), "quantity": 4},
                {"group_id": str(second.pk), "not_found": True},
                self.identity(7, lot="FOUND"),
            ],
        )
        lines = self.lines_of(self.count_id)
        self.assertEqual([str(line.pk) for line in lines], body["line_ids"])
        self.assertEqual(
            [(line.finding, line.counted_quantity, line.group_id) for line in lines],
            [("COUNTED", 4, first.pk), ("NOT_FOUND", 0, second.pk), ("UNEXPECTED", 7, None)],
        )
        # ``first`` is the worklist row; its stock group is the line's balance.
        self.assertEqual(lines[0].balance_id, first.balance_id)
        self.assertIsNone(lines[2].balance_id)
        self.assertEqual({line.counter_id for line in lines}, {self.admin.pk})
        # UNEXPECTED stock is a line and never joins the worklist.
        self.assertEqual(self.worklist(self.count_id), self.groups)
        events = list(
            InventoryCountEvent.objects.filter(count_id=self.count_id).order_by("sequence")
        )
        self.assertEqual([event.event_type for event in events], ["OPENED", "LINES_RECORDED"])
        self.assertEqual(len(events[1].snapshot["lines"]), 3)
        self.assertEqual(events[1].snapshot["groups"], [])

    def test_a_worklist_group_named_by_its_identity_is_counted_against_it(self):
        self.record(self.count_id, [self.identity(5)])
        (line,) = self.lines_of(self.count_id)
        self.assertEqual((line.finding, line.group_id), ("COUNTED", self.groups[0].pk))

    def test_invalid_lines_are_refused(self):
        first = self.groups[0]
        for lines, reason in (
            ([], "NO_LINES"),
            ([{"group_id": str(first.pk), "not_found": True, "quantity": 3}], "NOT_FOUND_QUANTITY"),
            ([{"group_id": str(first.pk), "quantity": -1}], "INVALID_QUANTITY"),
            ([{"group_id": str(first.pk), "quantity": True}], "INVALID_QUANTITY"),
            ([{"group_id": str(first.pk)}], "INVALID_QUANTITY"),
            ([{**self.identity(1), "not_found": True, "quantity": None}], "INVALID_LINE"),
            ([{"group_id": str(first.pk), "quantity": 1, "lot": "L1"}], "INVALID_LINE"),
            ([{"group_id": str(uuid4()), "quantity": 1}], "COUNT_GROUP_NOT_FOUND"),
            ([self.identity(1, location_id=self.cabinet)], "OUT_OF_SCOPE_LOCATION"),
            ([{"group_id": str(first.pk), "quantity": 1}] * 101, "INVALID_LINES"),
        ):
            with self.subTest(lines=lines[:1], reason=reason):
                self.assertEqual(
                    self.refusal(counts.record_lines, count_id=self.count_id, lines=lines), reason
                )
        self.assertFalse(InventoryCountLine.objects.exists())

    def test_a_correction_keeps_the_stock_group_it_corrects(self):
        first, second = self.groups
        (original,) = self.record(self.count_id, [{"group_id": str(first.pk), "quantity": 4}])[
            "line_ids"
        ]
        for line in (
            {"group_id": str(second.pk), "quantity": 2, "replaces_line_id": original},
            self.identity(4, lot="OTHER", replaces_line_id=original),
            self.identity(4, expiry="2031-01-31", replaces_line_id=original),
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    self.refusal(counts.record_lines, count_id=self.count_id, lines=[line]),
                    "CORRECTION_IDENTITY_MISMATCH",
                )
        # The finding may change on a worklist group: counted, then not found.
        self.record(
            self.count_id,
            [{"group_id": str(first.pk), "not_found": True, "replaces_line_id": original}],
        )
        self.assertEqual(
            [line.finding for line in self.lines_of(self.count_id)], ["COUNTED", "NOT_FOUND"]
        )

    def test_a_miscounted_lot_is_corrected_to_zero_and_recorded_again(self):
        (wrong,) = self.record(self.count_id, [self.identity(7, lot="WRONG")])["line_ids"]
        self.record(
            self.count_id,
            [
                self.identity(0, lot="WRONG", replaces_line_id=wrong),
                self.identity(7, lot="RIGHT"),
            ],
        )
        current = counts.current_lines(self.lines_of(self.count_id))
        self.assertEqual(
            sorted((line.lot, line.finding, line.counted_quantity) for line in current),
            [("RIGHT", "UNEXPECTED", 7), ("WRONG", "UNEXPECTED", 0)],
        )

    def test_a_correction_replaces_a_line_once_and_lines_are_never_edited(self):
        first = self.groups[0]
        (original,) = self.record(self.count_id, [{"group_id": str(first.pk), "quantity": 4}])[
            "line_ids"
        ]
        # A recount of a counted group must name the line it replaces.
        self.assertEqual(
            self.refusal(
                counts.record_lines,
                count_id=self.count_id,
                lines=[{"group_id": str(first.pk), "quantity": 5}],
            ),
            "DUPLICATE_COUNT_LINE",
        )
        (correction,) = self.record(
            self.count_id,
            [{"group_id": str(first.pk), "quantity": 5, "replaces_line_id": original}],
        )["line_ids"]
        self.assertEqual(
            self.refusal(
                counts.record_lines,
                count_id=self.count_id,
                lines=[{"group_id": str(first.pk), "quantity": 6, "replaces_line_id": original}],
            ),
            "LINE_ALREADY_REPLACED",
        )
        self.assertEqual(
            self.refusal(
                counts.record_lines,
                count_id=self.count_id,
                lines=[
                    {"group_id": str(first.pk), "quantity": 6, "replaces_line_id": str(uuid4())}
                ],
            ),
            "LINE_NOT_FOUND",
        )
        lines = self.lines_of(self.count_id)
        self.assertEqual([line.counted_quantity for line in lines], [4, 5])
        self.assertEqual(str(lines[1].replaces_id), original)
        self.assertEqual([str(line.pk) for line in counts.current_lines(lines)], [correction])

    def test_two_people_count_the_same_session_without_a_revision(self):
        self.allow("manage_stock", self.shelf)
        self.allow("view_stock", self.shelf)
        first, second = self.groups
        self.record(self.count_id, [{"group_id": str(first.pk), "quantity": 5}])
        self.record(
            self.count_id, [{"group_id": str(second.pk), "quantity": 2}], actor=self.supervisor
        )
        lines = self.lines_of(self.count_id)
        self.assertEqual([line.counter_id for line in lines], [self.admin.pk, self.supervisor.pk])
        self.assertEqual(InventoryCount.objects.get(pk=self.count_id).revision, 1)

    def test_recording_needs_manage_stock_at_each_line_location(self):
        self.allow("view_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.record(
                self.count_id,
                [{"group_id": str(self.groups[0].pk), "quantity": 5}],
                actor=self.supervisor,
            )
        self.assertFalse(InventoryCountLine.objects.exists())

    def test_stock_keeps_moving_and_the_worklist_stays_as_opened(self):
        before = [(group.pk, group.balance_id) for group in self.groups]
        transactions = LedgerTransaction.objects.count()
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.post("RECEIPT", [self.line(self.shelf, 1, lot="LATE")])
        self.post("WITHDRAWAL", [self.line(self.shelf, 2, lot="L2")])
        self.assertEqual(LedgerTransaction.objects.count(), transactions + 3)
        self.assertEqual(
            [(group.pk, group.balance_id) for group in self.worklist(self.count_id)], before
        )
        # A group that arrived after opening is UNEXPECTED; one emptied is still on the sheet.
        self.record(
            self.count_id,
            [
                {"group_id": str(self.groups[0].pk), "quantity": 15},
                {"group_id": str(self.groups[1].pk), "not_found": True},
                self.identity(1, lot="LATE"),
            ],
        )
        self.assertEqual(
            [line.finding for line in self.lines_of(self.count_id)],
            ["COUNTED", "NOT_FOUND", "UNEXPECTED"],
        )
        quantities = dict(StockBalance.objects.values_list("pk", "quantity"))
        self.finish(self.count_id)
        # Counting and finishing post nothing and move no balance (CNT-3).
        self.assertEqual(LedgerTransaction.objects.count(), transactions + 3)
        self.assertEqual(dict(StockBalance.objects.values_list("pk", "quantity")), quantities)
        self.assertEqual(self.balance(self.shelf), 15)


class ClosingTests(CountCase):
    def setUp(self):
        super().setUp()
        self.first = self.stock(5)
        self.count_id = self.open()["count_id"]

    def test_finishing_needs_a_line_and_the_current_revision(self):
        self.assertEqual(
            self.refusal(counts.finish_count, count_id=self.count_id, revision=1),
            "COUNT_HAS_NO_LINES",
        )
        self.record(self.count_id, [self.identity(5)])
        self.assertEqual(
            self.refusal(counts.finish_count, count_id=self.count_id, revision=2),
            "STALE_REVISION",
        )
        self.finish(self.count_id)
        row = InventoryCount.objects.get(pk=self.count_id)
        self.assertEqual(
            (row.status, row.revision, row.finished_by_id), ("FINISHED", 2, self.admin.pk)
        )
        for command, kwargs in (
            (counts.record_lines, {"lines": [self.identity(1, lot="X")]}),
            (counts.finish_count, {"revision": 2}),
            (counts.cancel_count, {"revision": 2, "reason": "Too late"}),
        ):
            with self.subTest(command=command.__name__):
                self.assertEqual(
                    self.refusal(command, count_id=self.count_id, **kwargs), "COUNT_NOT_OPEN"
                )

    def test_cancelling_needs_a_reason_and_keeps_the_lines(self):
        self.record(self.count_id, [self.identity(5)])
        self.assertEqual(
            self.refusal(counts.cancel_count, count_id=self.count_id, revision=1, reason=""),
            "CANCEL_REASON_REQUIRED",
        )
        self.invoke(
            counts.cancel_count, count_id=self.count_id, revision=1, reason="Synthetic recount"
        )
        row = InventoryCount.objects.get(pk=self.count_id)
        self.assertEqual((row.status, row.cancel_reason), ("CANCELLED", "Synthetic recount"))
        self.assertEqual(len(self.lines_of(self.count_id)), 1)
        self.assertEqual(
            list(
                InventoryCountEvent.objects.filter(count=row)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["OPENED", "LINES_RECORDED", "CANCELLED"],
        )

    def test_finishing_and_cancelling_need_manage_stock_at_the_scope(self):
        self.record(self.count_id, [self.identity(5)])
        self.allow("view_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.invoke(counts.finish_count, self.supervisor, count_id=self.count_id, revision=1)
        with self.assertRaises(CommandDenied):
            self.invoke(
                counts.cancel_count,
                self.supervisor,
                count_id=self.count_id,
                revision=1,
                reason="No",
            )

    def test_a_location_with_open_count_work_is_not_retired(self):
        empty = self.location("Synthetic empty bay")
        bay_count = self.open(location_id=empty)["count_id"]
        self.assertEqual(
            self.refusal(retire_location, location_id=empty), "LOCATION_HAS_OPEN_COUNT"
        )
        self.invoke(counts.cancel_count, count_id=bay_count, revision=1, reason="Synthetic")
        self.invoke(retire_location, location_id=empty)

    def test_an_empty_location_within_an_open_scope_is_neither_retired_nor_restored(self):
        # No location joins an open scope, so the setUp session is cancelled first; the spare is
        # retired before a new session covers it.
        self.invoke(counts.cancel_count, count_id=self.count_id, revision=1, reason="Synthetic")
        bin_id = self.invoke(create_location, name="Synthetic bin", parent_id=self.shelf).body[
            "location_id"
        ]
        drawer = self.invoke(create_location, name="Synthetic drawer", parent_id=bin_id).body[
            "location_id"
        ]
        spare = self.invoke(create_location, name="Synthetic spare", parent_id=bin_id).body[
            "location_id"
        ]
        self.invoke(retire_location, location_id=spare)
        self.count_id = self.open()["count_id"]
        self.record(self.count_id, [self.identity(5)])
        # Both are empty and beneath the open session's scope location (the shelf).
        self.assertEqual(
            self.refusal(retire_location, location_id=drawer), "LOCATION_HAS_OPEN_COUNT"
        )
        self.assertEqual(
            self.refusal(restore_location, location_id=spare), "LOCATION_HAS_OPEN_COUNT"
        )
        with connection.cursor() as cursor:
            for sql in (
                "UPDATE storage_location SET state='RETIRED' WHERE id=%s",
                "UPDATE storage_location SET state='ACTIVE' WHERE id=%s",
            ):
                target = drawer if "RETIRED" in sql else spare
                with self.subTest(sql=sql), self.assertRaises(DatabaseError), transaction.atomic():
                    cursor.execute(sql, [target])
        self.finish(self.count_id)
        self.invoke(retire_location, location_id=drawer)
        self.invoke(restore_location, location_id=spare)


class SpotCountTests(CountCase):
    def test_a_spot_count_is_one_finished_line_and_moves_nothing(self):
        group = self.stock(5)
        transactions = LedgerTransaction.objects.count()
        body = self.invoke(counts.spot_count, line=self.identity(3, note="Shelf check")).body
        row = InventoryCount.objects.get(pk=body["count_id"])
        self.assertEqual(
            (row.kind, row.status, row.finished_by_id), ("SPOT", "FINISHED", self.admin.pk)
        )
        (line,) = self.lines_of(row.pk)
        self.assertEqual(str(line.pk), body["line_id"])
        self.assertEqual(
            (line.finding, line.balance_id, line.counted_quantity), ("COUNTED", group.pk, 3)
        )
        (event,) = InventoryCountEvent.objects.filter(count=row)
        self.assertEqual((event.event_type, event.sequence), ("FINISHED", 1))
        self.assertFalse(InventoryCountGroup.objects.filter(count=row).exists())
        self.assertEqual(self.balance(self.shelf), 5)
        self.assertEqual(LedgerTransaction.objects.count(), transactions)

    def test_a_spot_count_of_unknown_stock_is_unexpected(self):
        body = self.invoke(counts.spot_count, line=self.identity(2, lot="NEW")).body
        (line,) = self.lines_of(body["count_id"])
        self.assertEqual((line.finding, line.balance_id), ("UNEXPECTED", None))

    def test_a_spot_count_needs_manage_stock_and_a_valid_line(self):
        with self.assertRaises(CommandDenied):
            self.invoke(counts.spot_count, self.supervisor, line=self.identity(1))
        # Manage stock where view stock is denied is refused too (CNT-1, IAZ-1, #686).
        self.set_grant("view_stock", self.shelf, "DENY")
        self.allow("manage_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.invoke(counts.spot_count, self.supervisor, line=self.identity(1))
        for line, reason in (
            (self.identity(None), "INVALID_QUANTITY"),
            ({**self.identity(1), "group_id": str(uuid4())}, "INVALID_LINE"),
            ({"item_id": self.item_id, "quantity": 1}, "INVALID_LINE"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self.refusal(counts.spot_count, line=line), reason)
        self.assertFalse(InventoryCount.objects.exists())


class CountDatabaseTests(CountCase):
    def setUp(self):
        super().setUp()
        self.stock(5)
        self.stock(2, lot="L2")
        # An empty bin in the scope, created before the session opens (none joins it after).
        self.bin = self.invoke(create_location, name="Synthetic bin", parent_id=self.shelf).body[
            "location_id"
        ]
        # An item without stock, created before the session opens (none joins it after).
        self.masks = self.create_item(internal_id="MSK-1", name="Synthetic mask")
        # An item with two variants, created before the session opens (no variant joins it
        # after).
        self.sized = self.create_item(internal_id="SZD-1", name="Synthetic sized item")
        self.small = self.add_variant(self.sized, "SZD-1-S", {"Size": "S"})
        self.medium = self.add_variant(self.sized, "SZD-1-M", {"Size": "M"})
        self.count_id = self.open()["count_id"]
        self.groups = self.worklist(self.count_id)
        self.record(self.count_id, [{"group_id": str(self.groups[0].pk), "quantity": 5}])

    def test_a_correction_for_another_stock_group_is_refused(self):
        self.record(self.count_id, [self.identity(1, item_id=self.sized, variant_id=self.small)])
        original, sized = self.lines_of(self.count_id)
        # The other variant of the same item is countable and in scope and has no line, so only
        # the correction rule refuses a correction that moves the line to it.
        self.assertEqual(
            self.refusal(
                counts.record_lines,
                count_id=self.count_id,
                lines=[
                    self.identity(
                        1,
                        item_id=self.sized,
                        variant_id=self.medium,
                        replaces_line_id=str(sized.pk),
                    )
                ],
            ),
            "CORRECTION_IDENTITY_MISMATCH",
        )
        bin_id = self.bin
        masks = self.masks
        later = datetime.date(2031, 1, 31)
        with transaction.atomic():
            receipt = append_receipt(
                organization=self.org,
                operation_id=new_id(),
                actor_user=self.admin,
                command_type="INVENTORY_COUNT_RECORD",
                request_digest="0" * 64,
                response_status=200,
                response_body={"count_id": self.count_id},
                correlation_id=new_id(),
            )
            keeps = "a correction keeps the stock group of the line it replaces"
            # An item has variants or none, and no variant is created while the session is open,
            # so a correction that adds or drops a variant is not countable stock; that rule runs
            # before the correction rule and refuses it first.
            countable = "a count line is countable stock in scope"
            # Each differs from the replaced line in one field; none names a worklist group or
            # an existing stock group, so each is otherwise a valid UNEXPECTED line.
            for field, replaced, changes, message in (
                ("item", original, {"item_id": masks}, keeps),
                ("lot", original, {"lot": "OTHER"}, keeps),
                ("location", original, {"location_id": bin_id}, keeps),
                ("expiry", original, {"expiry": later}, keeps),
                ("variant changed", sized, {"variant_id": self.medium}, keeps),
                ("variant added", original, {"variant_id": self.small}, countable),
                ("variant dropped", sized, {"variant_id": None}, countable),
            ):
                values = {
                    "location_id": replaced.location_id,
                    "item_id": replaced.item_id,
                    "variant_id": replaced.variant_id,
                    "lot": replaced.lot,
                    "expiry": replaced.expiry,
                    **changes,
                }
                line = InventoryCountLine(
                    id=new_id(),
                    organization=self.org,
                    count_id=self.count_id,
                    line_number=3,
                    command=receipt,
                    counted_quantity=1,
                    finding="UNEXPECTED",
                    counter=self.admin,
                    counted_at=receipt.recorded_at,
                    replaces=replaced,
                    **values,
                )
                with (
                    self.subTest(field=field),
                    self.assertRaisesMessage(DatabaseError, message),
                    transaction.atomic(),
                ):
                    line.save(force_insert=True)
        self.assertEqual(len(self.lines_of(self.count_id)), 2)

    def test_the_worklist_is_inserted_only_by_its_open_command_and_never_changed(self):
        group = self.groups[0]
        # A direct insert has no in-flight open command.
        copy = InventoryCountGroup(
            id=new_id(),
            organization=self.org,
            count_id=self.count_id,
            group_number=3,
            balance_id=group.balance_id,
            location_id=group.location_id,
            item_id=group.item_id,
            lot=group.lot,
            expiry=group.expiry,
        )
        with self.assertRaises(DatabaseError), transaction.atomic():
            copy.save(force_insert=True)
        for sql in (
            "UPDATE inventory_count_group SET lot='X' WHERE id=%s",
            "UPDATE inventory_count_group SET group_number=9 WHERE id=%s",
            "DELETE FROM inventory_count_group WHERE id=%s",
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, [group.pk])
        self.assertEqual(self.worklist(self.count_id), self.groups)

    def test_lines_events_and_the_header_change_only_through_their_commands(self):
        (line,) = self.lines_of(self.count_id)
        event = InventoryCountEvent.objects.filter(count_id=self.count_id).first()
        for sql, params in (
            ("UPDATE inventory_count_line SET counted_quantity=9 WHERE id=%s", [line.pk]),
            ("DELETE FROM inventory_count_line WHERE id=%s", [line.pk]),
            ("UPDATE inventory_count_event SET sequence=9 WHERE id=%s", [event.pk]),
            ("DELETE FROM inventory_count_event WHERE id=%s", [event.pk]),
            (
                "UPDATE inventory_count SET status='FINISHED', revision=revision+1 WHERE id=%s",
                [self.count_id],
            ),
            ("UPDATE inventory_count SET title='x' WHERE id=%s", [self.count_id]),
            ("DELETE FROM inventory_count WHERE id=%s", [self.count_id]),
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, params)
        row = InventoryCount.objects.get(pk=self.count_id)
        self.assertEqual((row.status, row.revision, row.title), ("OPEN", 1, ""))

    def test_a_line_or_count_without_its_command_is_refused(self):
        (line,) = self.lines_of(self.count_id)
        line.pk = new_id()
        line.line_number = 2
        line.replaces = None
        with self.assertRaises(DatabaseError), transaction.atomic():
            line.save(force_insert=True)
        row = InventoryCount.objects.get(pk=self.count_id)
        row.pk = new_id()
        with self.assertRaises(DatabaseError), transaction.atomic():
            row.save(force_insert=True)
        self.assertEqual(InventoryCount.objects.count(), 1)

    def test_events_are_bound_to_their_command_and_the_live_count(self):
        # A finish receipt naming the count, but the count was never finished: the event's
        # header would not match the live row.
        with transaction.atomic():
            receipt = append_receipt(
                organization=self.org,
                operation_id=new_id(),
                actor_user=self.admin,
                command_type="INVENTORY_COUNT_FINISH",
                request_digest="0" * 64,
                response_status=200,
                response_body={"count_id": self.count_id},
                correlation_id=new_id(),
            )
            event = InventoryCountEvent.objects.get(count_id=self.count_id, sequence=2)
            forged = InventoryCountEvent(
                id=new_id(),
                organization=self.org,
                count_id=self.count_id,
                command=receipt,
                actor_user=self.admin,
                actor_roles_at_time=event.actor_roles_at_time,
                actor_custom_roles_at_time=event.actor_custom_roles_at_time,
                sequence=3,
                event_type="FINISHED",
                snapshot={**event.snapshot, "lines": []},
                recorded_at=receipt.recorded_at,
            )
            with self.assertRaises(DatabaseError), transaction.atomic():
                forged.save(force_insert=True)
            # A recording event under the wrong command type is refused too.
            forged.event_type = "LINES_RECORDED"
            with self.assertRaises(DatabaseError), transaction.atomic():
                forged.save(force_insert=True)
        self.assertEqual(InventoryCountEvent.objects.filter(count_id=self.count_id).count(), 2)


class ScopeFreezeTests(CountCase):
    """An open session's scope stays as opened: no move or category change alters it (STO-2,
    CNT-1). With these refusals the scope rules checked when recording see the opening data."""

    def move(self, location_id, parent_id):
        return self.invoke(move_location, location_id=location_id, parent_id=parent_id)

    def moved(self, location_id, parent_id):
        return self.refusal(move_location, location_id=location_id, parent_id=parent_id)

    def cancel(self, count_id):
        self.invoke(counts.cancel_count, count_id=count_id, revision=1, reason="Synthetic")

    def recategorize(self, item_id, category, internal_id, name):
        row = CatalogItem.objects.get(pk=item_id)
        values = {**GLOVES, "internal_id": internal_id, "name": name, "category": category}
        return catalog.update_item, {"item_id": item_id, "revision": row.revision, "values": values}

    def test_moving_a_location_into_or_out_of_an_open_scope_is_refused(self):
        bin_id = self.invoke(create_location, name="Synthetic bin", parent_id=self.shelf).body[
            "location_id"
        ]
        bay = self.invoke(create_location, name="Synthetic bay", parent_id=self.shelf).body[
            "location_id"
        ]
        count_id = self.open()["count_id"]
        for location_id, parent_id in (
            (bin_id, None),  # out of the scope
            (bin_id, self.cabinet),  # out of the scope, under another root
            (self.cabinet, self.shelf),  # into the scope
            (self.cabinet, bay),  # into the scope, deeper
        ):
            with self.subTest(location=location_id, parent=parent_id):
                self.assertEqual(self.moved(location_id, parent_id), "LOCATION_HAS_OPEN_COUNT")
        # Within the subtree: allowed unless it enters or leaves a nested open scope.
        self.move(bin_id, bay)
        nested = self.open(location_id=bay)["count_id"]
        self.assertEqual(self.moved(bin_id, self.shelf), "LOCATION_HAS_OPEN_COUNT")
        # Once the outer session is cancelled, the nested scope location may move with its
        # subtree (its own scope is unchanged), but the bin still may not leave it.
        self.cancel(count_id)
        self.move(bay, None)
        self.assertEqual(self.moved(bin_id, self.shelf), "LOCATION_HAS_OPEN_COUNT")
        self.cancel(nested)
        self.move(bay, self.shelf)
        self.move(self.cabinet, self.shelf)
        self.move(bin_id, None)

    def test_no_location_is_created_inside_an_open_scope(self):
        bin_id = self.invoke(create_location, name="Synthetic bin", parent_id=self.shelf).body[
            "location_id"
        ]
        self.stock(5)
        count_id = self.open()["count_id"]
        for parent_id in (self.shelf, bin_id):
            with self.subTest(parent=parent_id):
                self.assertEqual(
                    self.refusal(create_location, name="Synthetic drawer", parent_id=parent_id),
                    "LOCATION_HAS_OPEN_COUNT",
                )
        with (
            self.assertRaisesMessage(DatabaseError, "no location joins an open count scope"),
            transaction.atomic(),
        ):
            StorageLocation.objects.create(
                id=new_id(), organization=self.org, parent_id=bin_id, name="Synthetic direct"
            )
        # Outside the scope, and at the root, locations are created as usual.
        self.invoke(create_location, name="Synthetic drawer", parent_id=self.cabinet)
        self.location("Synthetic annex")
        self.record(count_id, [self.identity(5)])
        self.finish(count_id)
        self.invoke(create_location, name="Synthetic drawer", parent_id=bin_id)

    def test_a_move_is_allowed_again_once_the_session_is_finished(self):
        self.stock(5)
        count_id = self.open()["count_id"]
        self.assertEqual(self.moved(self.cabinet, self.shelf), "LOCATION_HAS_OPEN_COUNT")
        self.record(count_id, [self.identity(5)])
        self.finish(count_id)
        self.move(self.cabinet, self.shelf)

    def test_a_category_change_into_or_out_of_an_open_category_scope_is_refused(self):
        masks = self.create_item(internal_id="MSK-1", name="Synthetic mask", category="Airway")
        tubes = self.create_item(internal_id="TUB-1", name="Synthetic tube", category="Other")
        count_id = self.open(category="Airway")["count_id"]
        for item_id, category, internal_id, name in (
            (masks, "Breathing", "MSK-1", "Synthetic mask"),  # out of the scope
            (tubes, "Airway", "TUB-1", "Synthetic tube"),  # into the scope
            (self.item_id, "Airway", GLOVES["internal_id"], GLOVES["name"]),
        ):
            with self.subTest(item=name, category=category):
                command, kwargs = self.recategorize(item_id, category, internal_id, name)
                self.assertEqual(self.refusal(command, **kwargs), "ITEM_IN_OPEN_COUNT")
        # A change between categories the session does not scope is allowed.
        command, kwargs = self.recategorize(tubes, "Suction", "TUB-1", "Synthetic tube")
        self.invoke(command, **kwargs)
        self.record(count_id, [self.identity(2, lot="SPARE", item_id=masks)])
        self.finish(count_id)
        command, kwargs = self.recategorize(masks, "Breathing", "MSK-1", "Synthetic mask")
        self.invoke(command, **kwargs)
        self.assertEqual(CatalogItem.objects.get(pk=masks).category, "Breathing")

    def test_a_covered_item_keeps_its_countability_while_the_session_is_open(self):
        # Zero-stock items, so no posted transaction already fixes their kind or tracking.
        tube = self.create_item(internal_id="TUB-1", name="Synthetic tube")
        service = self.create_item(
            internal_id="SVC-1",
            name="Synthetic service",
            kind="SERVICE",
            tracking_mode=None,
            lot_policy=None,
            expiry_policy=None,
        )
        inventory = {**GLOVES, "internal_id": "SVC-1", "name": "Synthetic service"}
        changes = (
            (
                "out, by kind",
                tube,
                {
                    **GLOVES,
                    "internal_id": "TUB-1",
                    "name": "Synthetic tube",
                    "kind": "SERVICE",
                    "tracking_mode": None,
                    "lot_policy": None,
                    "expiry_policy": None,
                },
            ),
            (
                "out, by tracking",
                tube,
                {
                    **GLOVES,
                    "internal_id": "TUB-1",
                    "name": "Synthetic tube",
                    "tracking_mode": "INDIVIDUAL",
                    "lot_policy": "NOT_TRACKED",
                    "expiry_policy": "NOT_TRACKED",
                },
            ),
            ("in, by kind", service, inventory),
        )
        count_id = self.open()["count_id"]
        for label, item_id, values in changes:
            revision = CatalogItem.objects.get(pk=item_id).revision
            with self.subTest(change=label):
                self.assertEqual(
                    self.refusal(
                        catalog.update_item, item_id=item_id, revision=revision, values=values
                    ),
                    "ITEM_IN_OPEN_COUNT",
                )
        for sql, item_id in (
            ("UPDATE catalog_item SET kind='SERVICE' WHERE id=%s", tube),
            ("UPDATE catalog_item SET tracking_mode='INDIVIDUAL' WHERE id=%s", tube),
            ("UPDATE catalog_item SET kind='INVENTORY' WHERE id=%s", service),
        ):
            with (
                self.subTest(sql=sql),
                self.assertRaisesMessage(DatabaseError, "an open count covers this item"),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(sql, [item_id])
        self.record(count_id, [self.identity(1, item_id=tube)])
        self.finish(count_id)
        for label, item_id, values in changes[::2]:
            revision = CatalogItem.objects.get(pk=item_id).revision
            with self.subTest(after=label):
                self.invoke(catalog.update_item, item_id=item_id, revision=revision, values=values)
        self.assertEqual(CatalogItem.objects.get(pk=tube).kind, "SERVICE")
        self.assertEqual(CatalogItem.objects.get(pk=service).kind, "INVENTORY")

    def test_an_item_outside_every_open_scope_may_change_its_kind(self):
        tube = self.create_item(internal_id="TUB-1", name="Synthetic tube", category="Other")
        self.open(category="Airway")
        self.open(item_id=self.item_id)
        values = {
            **GLOVES,
            "internal_id": "TUB-1",
            "name": "Synthetic tube",
            "category": "Other",
            "kind": "SERVICE",
            "tracking_mode": None,
            "lot_policy": None,
            "expiry_policy": None,
        }
        self.invoke(catalog.update_item, item_id=tube, revision=1, values=values)
        self.assertEqual(CatalogItem.objects.get(pk=tube).kind, "SERVICE")

    def test_no_variant_is_created_for_a_covered_item(self):
        tube = self.create_item(internal_id="TUB-1", name="Synthetic tube")
        sized = self.create_item(internal_id="SZD-1", name="Synthetic sized")
        self.add_variant(sized, "SZD-1-S", {"Size": "S"})
        other = self.create_item(internal_id="OTH-1", name="Synthetic other", category="Other")
        # A broad session covers every item; a category session covers only its category.
        count_id = self.open()["count_id"]
        for label, item_id, internal_id in (
            ("first variant", tube, "TUB-1-S"),
            ("further variant", sized, "SZD-1-M"),
        ):
            with self.subTest(case=label):
                self.assertEqual(
                    self.refusal(
                        catalog.create_variant,
                        item_id=item_id,
                        values={"internal_id": internal_id, "attributes": {"Size": "M"}},
                    ),
                    "ITEM_IN_OPEN_COUNT",
                )
        with (
            self.assertRaisesMessage(DatabaseError, "no variant joins an open count scope"),
            transaction.atomic(),
        ):
            CatalogVariant(
                id=new_id(),
                organization=self.org,
                item_id=tube,
                internal_id="TUB-1-D",
                attributes={"Size": "D"},
            ).save(force_insert=True)
        self.record(count_id, [self.identity(1, item_id=tube)])
        self.finish(count_id)
        self.open(location_id=self.cabinet, category="Airway")
        self.add_variant(other, "OTH-1-S", {"Size": "S"})
        self.open(location_id=self.cabinet, category="")
        self.assertEqual(
            self.refusal(
                catalog.create_variant,
                item_id=other,
                values={"internal_id": "OTH-1-M", "attributes": {"Size": "M"}},
            ),
            "ITEM_IN_OPEN_COUNT",
        )
        self.assertEqual(CatalogVariant.objects.filter(item_id=tube).count(), 0)

    def test_no_countable_item_is_created_into_an_open_scope(self):
        count_id = self.open()["count_id"]
        # A broad session counts all items: a countable item may not join it.
        self.assertEqual(
            self.refusal(
                catalog.create_item,
                values={**GLOVES, "internal_id": "NEW-1", "name": "Synthetic new item"},
            ),
            "ITEM_IN_OPEN_COUNT",
        )
        with (
            self.assertRaisesMessage(DatabaseError, "no countable item joins an open count scope"),
            transaction.atomic(),
        ):
            CatalogItem.objects.create(
                organization=self.org,
                internal_id="NEW-2",
                name="Synthetic direct item",
                base_unit="each",
                kind="INVENTORY",
                tracking_mode="CONSUMABLE",
                lot_policy="OPTIONAL",
                expiry_policy="OPTIONAL",
            )
        # Items that are not countable are created as usual.
        self.create_item(
            internal_id="SVC-1",
            name="Synthetic service",
            kind="SERVICE",
            tracking_mode=None,
            lot_policy=None,
            expiry_policy=None,
        )
        self.create_item(
            internal_id="AST-1",
            name="Synthetic asset",
            tracking_mode="INDIVIDUAL",
            lot_policy="NOT_TRACKED",
            expiry_policy="NOT_TRACKED",
        )
        self.record(count_id, [self.identity(1)])
        self.finish(count_id)
        # A category session covers only its category; an item session no new item.
        self.open(location_id=self.cabinet, category="Airway")
        self.open(location_id=self.cabinet, item_id=self.item_id)
        self.assertEqual(
            self.refusal(
                catalog.create_item,
                values={
                    **GLOVES,
                    "internal_id": "AIR-1",
                    "name": "Synthetic airway",
                    "category": "Airway",
                },
            ),
            "ITEM_IN_OPEN_COUNT",
        )
        other = self.create_item(internal_id="OTH-1", name="Synthetic other", category="Other")
        self.assertTrue(CatalogItem.objects.filter(pk=other).exists())
        self.assertFalse(CatalogItem.objects.filter(internal_id__in=["NEW-1", "NEW-2"]).exists())

    def test_worklist_lines_stay_recordable_after_unrelated_changes(self):
        annex = self.location("Synthetic annex")
        self.stock(5)
        tubes = self.create_item(internal_id="TUB-1", name="Synthetic tube", category="Other")
        count_id = self.open()["count_id"]
        (group,) = self.worklist(count_id)
        self.move(self.cabinet, annex)
        command, kwargs = self.recategorize(tubes, "Suction", "TUB-1", "Synthetic tube")
        self.invoke(command, **kwargs)
        command, kwargs = self.recategorize(
            self.item_id, "PPE", GLOVES["internal_id"], GLOVES["name"]
        )
        # The session scopes a location, not a category: the glove may change category.
        self.invoke(command, **kwargs)
        self.record(count_id, [{"group_id": str(group.pk), "quantity": 5}])
        self.assertEqual(self.lines_of(count_id)[0].finding, "COUNTED")

    def test_the_database_refuses_a_scope_change_while_a_session_is_open(self):
        bin_id = self.invoke(create_location, name="Synthetic bin", parent_id=self.shelf).body[
            "location_id"
        ]
        masks = self.create_item(internal_id="MSK-1", name="Synthetic mask", category="Airway")
        self.open()
        self.open(location_id=self.cabinet, category="Airway")
        moved = "a move would change an open count scope"
        recategorised = "an open count scopes this category"
        for sql, params, message in (
            ("UPDATE storage_location SET parent_id=NULL WHERE id=%s", [bin_id], moved),
            (
                "UPDATE storage_location SET parent_id=%s WHERE id=%s",
                [bin_id, self.cabinet],
                moved,
            ),
            ("UPDATE catalog_item SET category='Breathing' WHERE id=%s", [masks], recategorised),
            (
                "UPDATE catalog_item SET category='Airway' WHERE id=%s",
                [self.item_id],
                recategorised,
            ),
        ):
            with self.subTest(sql=sql):
                # The count trigger's own message, so no other rule can satisfy the test.
                with self.assertRaisesMessage(DatabaseError, message):
                    with transaction.atomic(), connection.cursor() as cursor:
                        cursor.execute(sql, params)


class CountReverseGuardTests(CountCase):
    def test_the_rules_migration_refuses_to_reverse_while_count_history_exists(self):
        rules = importlib.import_module("cya.inventory.migrations.0034_count_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_count_rows(live_apps, editor)
        self.open()
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_count_rows(live_apps, editor)
        self.assertTrue(CommandReceipt.objects.filter(command_type="INVENTORY_COUNT_OPEN").exists())


class CountPageTests(CountCase):
    def call(self, view, user, method="get", data=None, **kwargs):
        factory = RequestFactory()
        path = "/inventory/counts/"
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_the_list_and_a_count_show_only_what_the_user_may_see(self):
        response = self.call(count_list, self.supervisor)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_COUNTS", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertEqual(self.call(count_new, self.supervisor).status_code, 403)
        self.assertEqual(self.call(spot_new, self.supervisor).status_code, 403)
        self.stock(5)
        count_id = self.open(title="Synthetic visible count")["count_id"]
        # IAZ-5: without view stock at the scope, the count is absent.
        with self.assertRaises(Http404):
            self.call(count_detail, self.supervisor, count_id=count_id)
        with self.assertRaises(Http404):
            self.call(count_detail, self.admin, count_id="not-an-id")
        self.allow("view_stock", self.shelf)
        listed = self.call(count_list, self.supervisor)
        self.assertContains(listed, f"/inventory/counts/{count_id}/")
        page = self.call(count_detail, self.supervisor, count_id=count_id)
        self.assertContains(page, "Synthetic visible count")
        # View stock alone gives no entry fields.
        self.assertNotContains(page, "-quantity")
        self.assertNotContains(page, "extra_count")

    def test_stock_at_locations_the_viewer_may_not_see_is_neither_shown_nor_counted(self):
        # IAZ-5: view stock at the scope location, denied at a child location holding a group.
        from cya.inventory.grants import set_inventory_grant

        hidden_bin = self.invoke(
            create_location, name="Synthetic locked bin", parent_id=self.shelf
        ).body["location_id"]
        splint = self.create_item(internal_id="SPL-1", name="Synthetic hidden splint")
        self.stock(5)
        self.post("RECEIPT", [self.line(hidden_bin, 3, item_id=splint)])
        self.allow("view_stock", self.shelf)
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="view_stock",
                location_id=hidden_bin,
                effect="DENY",
                **self.context(self.admin),
            )
        count_id = self.open()["count_id"]
        hidden, visible = sorted(
            self.worklist(count_id), key=lambda g: str(g.location_id) != hidden_bin
        )
        self.assertEqual(str(hidden.location_id), hidden_bin)
        # The admin records the hidden group first, so stored line numbers would show a gap.
        self.record(count_id, [{"group_id": str(hidden.pk), "quantity": 3}])
        self.record(count_id, [{"group_id": str(visible.pk), "quantity": 5}])
        admin_page = self.call(count_detail, self.admin, count_id=count_id)
        self.assertContains(admin_page, "2 stock groups listed on the sheet")
        page = self.call(count_detail, self.supervisor, count_id=count_id)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Synthetic exam glove")
        self.assertContains(page, "1 stock group listed on the sheet")
        self.assertNotContains(page, "2 stock groups")
        for hidden_text in ("Synthetic hidden splint", "Synthetic locked bin", "SPL-1"):
            self.assertNotContains(page, hidden_text)
        # Only the visible recording appears, numbered 1 among what the viewer sees.
        self.assertNotContains(page, "Replaced by line")
        self.assertContains(page, '<th scope="row">1</th>', html=False)
        self.assertNotContains(page, '<th scope="row">2</th>', html=False)
        self.assertNotContains(page, "3. Counts recorded")
        listed = self.call(count_list, self.supervisor)
        self.assertNotContains(listed, "Synthetic hidden splint")

    def test_the_count_sheet_is_blind(self):
        self.stock(BLIND)
        count_id = self.open()["count_id"]
        page = self.call(count_detail, self.admin, count_id=count_id)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Synthetic exam glove")
        self.assertNotIn(str(BLIND), page_text(page))
        self.assertNotContains(page, f"{BLIND:,}")

    def test_a_session_is_opened_counted_and_finished_from_the_pages(self):
        self.stock(5)
        self.assertEqual(self.call(count_new, self.admin).status_code, 200)
        created = self.call(
            count_new,
            self.admin,
            "post",
            {"action": "open", "location_id": self.shelf, "scope": "all", "title": "Synthetic"},
        )
        self.assertEqual(created.status_code, 302)
        row = InventoryCount.objects.get()
        (group,) = self.worklist(row.pk)
        recorded = self.call(
            count_detail,
            self.admin,
            "post",
            {
                "action": "record",
                f"group-{group.pk}-quantity": "4",
                "extra_count": "1",
                "extra-0-target": self.item_id,
                "extra-0-location": self.shelf,
                "extra-0-lot": "EXTRA",
                "extra-0-expiry": LATER,
                "extra-0-quantity": "2",
            },
            count_id=str(row.pk),
        )
        self.assertEqual(recorded.status_code, 302)
        self.assertEqual(
            [(line.finding, line.counted_quantity) for line in self.lines_of(row.pk)],
            [("COUNTED", 4), ("UNEXPECTED", 2)],
        )
        first = self.lines_of(row.pk)[0]
        corrected = self.call(
            count_detail,
            self.admin,
            "post",
            {
                "action": "record",
                f"group-{group.pk}-quantity": "5",
                f"group-{group.pk}-replaces": str(first.pk),
                "extra_count": "0",
            },
            count_id=str(row.pk),
        )
        self.assertEqual(corrected.status_code, 302)
        self.assertEqual(self.lines_of(row.pk)[2].replaces_id, first.pk)
        finished = self.call(
            count_detail,
            self.admin,
            "post",
            {"action": "finish", "revision": "1"},
            count_id=str(row.pk),
        )
        self.assertEqual(finished.status_code, 302)
        self.assertEqual(InventoryCount.objects.get(pk=row.pk).status, "FINISHED")
        self.assertEqual(self.balance(self.shelf), 5)

    def home(self, user):
        request = RequestFactory().get("/inventory/")
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return inventory_home(request)

    def test_a_manager_denied_view_stock_gets_no_count_entry_point_and_cannot_open_one(self):
        # Codex finding on #679: a manager who cannot see a location's stock once opened a count
        # there that the detail page (which needs view stock) never showed, so it could never be
        # recorded or finished. Every count action needs manage stock and view stock at its
        # location (CNT-1, IAZ-1). Manage stock includes view stock (#686), so this manager has
        # view stock explicitly denied.
        self.stock(5)
        self.set_grant("view_stock", self.shelf, "DENY")
        self.allow("manage_stock", self.shelf)
        self.assertNotContains(self.home(self.supervisor), "/inventory/counts/")
        self.assertEqual(self.call(count_list, self.supervisor).status_code, 403)
        self.assertEqual(self.call(count_new, self.supervisor).status_code, 403)
        self.assertEqual(self.call(spot_new, self.supervisor).status_code, 403)
        opening = {"action": "open", "location_id": self.shelf, "scope": "all"}
        refused = self.call(count_new, self.supervisor, "post", opening)
        self.assertEqual(refused.status_code, 403)
        with self.assertRaises(CommandDenied):
            self.open(self.supervisor)
        with self.assertRaises(CommandDenied):
            self.invoke(counts.spot_count, self.supervisor, line=self.identity(1))
        self.assertFalse(InventoryCount.objects.exists())
        # A session someone else opened is neither seen nor worked by the manager.
        other = self.open()["count_id"]
        (group,) = self.worklist(other)
        with self.assertRaises(Http404):
            self.call(count_detail, self.supervisor, count_id=other)
        with self.assertRaises(CommandDenied):
            self.record(other, [{"group_id": str(group.pk), "quantity": 5}], self.supervisor)
        for command, kwargs in (
            (counts.finish_count, {}),
            (counts.cancel_count, {"reason": "Synthetic"}),
        ):
            with self.subTest(command=command.__name__), self.assertRaises(CommandDenied):
                self.invoke(command, self.supervisor, count_id=other, revision=1, **kwargs)
        self.assertFalse(InventoryCountLine.objects.exists())
        self.invoke(counts.cancel_count, count_id=other, revision=1, reason="Synthetic")
        # Once the deny is cleared, manage stock alone gives view stock (#686), and the whole
        # session works from the pages.
        self.set_grant("view_stock", self.shelf, "NONE")
        self.assertContains(self.home(self.supervisor), "/inventory/counts/")
        self.assertContains(self.call(count_list, self.supervisor), "/inventory/counts/new/")
        self.assertContains(self.call(count_new, self.supervisor), f'value="{self.shelf}"')
        created = self.call(count_new, self.supervisor, "post", opening)
        self.assertEqual(created.status_code, 302)
        row = InventoryCount.objects.get(opened_by=self.supervisor)
        self.assertEqual(
            self.call(count_detail, self.supervisor, count_id=str(row.pk)).status_code, 200
        )
        (group,) = self.worklist(row.pk)
        recorded = self.call(
            count_detail,
            self.supervisor,
            "post",
            {"action": "record", f"group-{group.pk}-quantity": "5", "extra_count": "0"},
            count_id=str(row.pk),
        )
        self.assertEqual(recorded.status_code, 302)
        self.assertEqual(
            [(line.finding, line.counter_id) for line in self.lines_of(row.pk)],
            [("COUNTED", self.supervisor.pk)],
        )
        finished = self.call(
            count_detail,
            self.supervisor,
            "post",
            {"action": "finish", "revision": "1"},
            count_id=str(row.pk),
        )
        self.assertEqual(finished.status_code, 302)
        row.refresh_from_db()
        self.assertEqual((row.status, row.finished_by_id), ("FINISHED", self.supervisor.pk))

    def test_no_line_is_offered_or_written_where_the_counter_may_not_view_stock(self):
        # Codex finding on #679: view stock and manage stock at the scope, view stock DENIED at a
        # child bin where manage stock is still inherited. The bin's stock is hidden (IAZ-5), so
        # it is not offered for unexpected stock and no line is written there (CNT-1, IAZ-1).
        from cya.inventory.grants import set_inventory_grant

        hidden_bin = self.invoke(
            create_location, name="Synthetic locked bin", parent_id=self.shelf
        ).body["location_id"]
        self.stock(5)
        self.allow("manage_stock", self.shelf)
        self.allow("view_stock", self.shelf)
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="view_stock",
                location_id=hidden_bin,
                effect="DENY",
                **self.context(self.admin),
            )
        count_id = self.open()["count_id"]
        page = self.call(count_detail, self.supervisor, count_id=count_id)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "extra_count")
        self.assertContains(page, f'<option value="{self.shelf}">', html=False)
        self.assertNotContains(page, hidden_bin)
        self.assertNotContains(page, "Synthetic locked bin")
        with self.assertRaises(CommandDenied):
            self.record(count_id, [self.identity(2, hidden_bin, lot="FOUND")], self.supervisor)
        posted = self.call(
            count_detail,
            self.supervisor,
            "post",
            {
                "action": "record",
                "extra_count": "1",
                "extra-0-target": self.item_id,
                "extra-0-location": hidden_bin,
                "extra-0-lot": "FOUND",
                "extra-0-expiry": LATER,
                "extra-0-quantity": "2",
            },
            count_id=count_id,
        )
        self.assertEqual(posted.status_code, 403)
        self.assertFalse(InventoryCountLine.objects.exists())

    def test_an_unknown_action_or_malformed_entry_changes_nothing(self):
        self.stock(5)
        count_id = self.open()["count_id"]
        (group,) = self.worklist(count_id)
        for data in (
            {"action": "bogus"},
            {"action": "record", f"group-{group.pk}-quantity": "four"},
            {"action": "record", f"group-{group.pk}-quantity": "-1"},
            {"action": "record", "extra_count": "many"},
            {"action": "finish", "revision": "x"},
        ):
            with self.subTest(data=data):
                response = self.call(count_detail, self.admin, "post", data, count_id=count_id)
                self.assertEqual(response.status_code, 400)
        self.assertFalse(InventoryCountLine.objects.exists())
        refused = self.call(
            count_detail,
            self.admin,
            "post",
            {"action": "cancel", "revision": "1"},
            count_id=count_id,
        )
        self.assertEqual(refused.status_code, 409)
        self.assertContains(refused, "Give a reason", status_code=409)

    def test_a_spot_count_is_recorded_from_its_page(self):
        self.stock(5)
        response = self.call(
            spot_new,
            self.admin,
            "post",
            {
                "action": "record",
                "location_id": self.shelf,
                "target": self.item_id,
                "lot": "L1",
                "expiry": LATER,
                "quantity": "5",
            },
        )
        self.assertEqual(response.status_code, 302)
        row = InventoryCount.objects.get()
        self.assertEqual((row.kind, row.status), ("SPOT", "FINISHED"))
        page = self.call(count_detail, self.admin, count_id=str(row.pk))
        self.assertContains(page, "Counted")
