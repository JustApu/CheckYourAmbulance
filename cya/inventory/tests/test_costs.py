"""Acquisition cost layers and valuation (SPEC 10.7 CST-1 to CST-4, IAZ-2; issue #586)."""

import datetime
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.inventory import costs, suppliers
from cya.inventory.catalog_views import catalog_item
from cya.inventory.cost_views import stock_value
from cya.inventory.models import (
    CatalogEvent,
    CostCorrection,
    CostLayer,
    LedgerLine,
    StockBalance,
    SupplierQuote,
)
from cya.inventory.tests.test_ledger import LATER, LedgerCase
from cya.inventory.tests.test_suppliers import ACME
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.pages import page_text


class CostCase(LedgerCase):
    def layers(self, transaction_id):
        return list(
            CostLayer.objects.filter(ledger_line__ledger_transaction_id=transaction_id).order_by(
                "ledger_line__line_number"
            )
        )

    def group(self, location_id):
        return StockBalance.objects.get(
            item_id=self.item_id, location_id=location_id, lot="L1", expiry=LATER
        )

    def value(self, location_id):
        return costs.group_value(self.group(location_id))

    def held(self, location_id):
        return [
            (
                entry.layer.ledger_line.ledger_transaction_id if entry.layer else None,
                entry.quantity,
                entry.transferred,
            )
            for entry in costs.held(self.group(location_id))
        ]

    def correct(self, layer, unit_cost, reason="Synthetic invoice checked", actor=None):
        return self.invoke(
            costs.correct_cost, actor, layer_id=str(layer.pk), unit_cost=unit_cost, reason=reason
        )

    def correct_refusal(self, layer, unit_cost, reason="Synthetic invoice checked", actor=None):
        return self.refusal(
            costs.correct_cost, actor, layer_id=str(layer.pk), unit_cost=unit_cost, reason=reason
        )


class CostLayerTests(CostCase):
    def test_a_cost_is_kept_as_entered_and_per_base_unit_and_unknown_is_not_zero(self):
        box = self.add_unit(self.item_id, "box", 100)
        boxed = self.post(
            "RECEIPT", [self.line(self.shelf, 3, unit_conversion_id=box, unit_cost="50")]
        )
        unknown = self.post("RECEIPT", [self.line(self.shelf, 40)])
        free = self.post("OPENING_BALANCE", [self.line(self.shelf, 60, unit_cost="0")])
        [first] = self.layers(boxed)
        self.assertEqual(
            (first.origin, first.quantity, first.entered_unit_cost, first.unit_cost),
            ("RECEIPT", 300, Decimal("50.0000"), Decimal("0.5000000000")),
        )
        self.assertEqual(self.layers(unknown)[0].unit_cost, None)
        self.assertEqual(self.layers(free)[0].unit_cost, Decimal("0E-10"))
        value = self.value(self.shelf)
        # CST-4: zero is a known cost; the 40 of unknown cost are stated, never counted as zero.
        self.assertEqual(
            (value.rounded, value.known_quantity, value.unknown_quantity),
            (Decimal("150.00"), 360, 40),
        )
        self.assertFalse(value.complete)

    def test_line_values_propagates_cost_layer_database_failures(self):
        transaction_id = self.post("RECEIPT", [self.line(self.shelf, 1, unit_cost="2.00")])
        line = LedgerLine.objects.get(ledger_transaction_id=transaction_id, base_quantity__gt=0)

        def fail(_instance):
            raise DatabaseError("synthetic cost layer failure")

        with mock.patch.object(LedgerLine, "layer", property(fail)):
            with self.assertRaises(DatabaseError):
                costs.line_values(str(self.org.pk), [line])

    def test_stock_leaves_layers_first_in_first_out(self):
        self.post("RECEIPT", [self.line(self.shelf, 10, unit_cost="2.50")])
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        self.post("RECEIPT", [self.line(self.shelf, 4, unit_cost="1")])
        self.post("WITHDRAWAL", [self.line(self.shelf, 12)])
        held = [
            (entry.layer.origin, entry.quantity) for entry in costs.held(self.group(self.shelf))
        ]
        self.assertEqual(held, [("RECEIPT", 3), ("RECEIPT", 4)])
        value = self.value(self.shelf)
        self.assertEqual((value.rounded, value.unknown_quantity), (Decimal("4.00"), 3))
        self.post("DISPOSITION", [self.line(self.shelf, 3)])
        value = self.value(self.shelf)
        self.assertTrue(value.complete)
        self.assertEqual((value.rounded, value.known_quantity), (Decimal("4.00"), 4))

    def test_a_transfer_moves_layers_with_their_cost_and_a_correction_follows_them(self):
        first = self.post("RECEIPT", [self.line(self.shelf, 10, unit_cost="2.50")])
        second = self.post("RECEIPT", [self.line(self.shelf, 5, unit_cost="4")])
        self.post("TRANSFER", [self.line(self.shelf, 12, destination_location_id=self.cabinet)])
        # Only receipts store layers; a transfer is derived from the ledger.
        self.assertEqual(CostLayer.objects.count(), 2)
        self.assertEqual(self.held(self.cabinet), [(first, 10, True), (second, 2, True)])
        self.assertEqual(self.held(self.shelf), [(second, 3, False)])
        self.assertEqual(self.value(self.cabinet).rounded, Decimal("33.00"))
        self.assertEqual(self.value(self.shelf).rounded, Decimal("12.00"))
        # The cabinet sends its oldest first; the shelf then holds them after its own.
        self.post("TRANSFER", [self.line(self.cabinet, 11, destination_location_id=self.shelf)])
        self.assertEqual(self.value(self.cabinet).rounded, Decimal("4.00"))
        self.assertEqual(self.value(self.shelf).rounded, Decimal("41.00"))
        self.correct(self.layers(first)[0], "3")
        # CST-3: the corrected cost reaches every place the layer's stock went.
        self.assertEqual(self.value(self.shelf).rounded, Decimal("46.00"))
        self.assertEqual(self.layers(first)[0].entered_unit_cost, Decimal("2.5000"))

    def test_a_backdated_posting_changes_which_layers_a_later_transfer_carried(self):
        now = timezone.now()
        early = self.post(
            "RECEIPT",
            [self.line(self.shelf, 5, unit_cost="1")],
            effective_at=now - datetime.timedelta(hours=4),
            reason="Synthetic late entry",
        )
        later = self.post(
            "RECEIPT",
            [self.line(self.shelf, 5, unit_cost="2")],
            effective_at=now - datetime.timedelta(hours=3),
            reason="Synthetic late entry",
        )
        self.post(
            "TRANSFER",
            [self.line(self.shelf, 5, destination_location_id=self.cabinet)],
            effective_at=now - datetime.timedelta(hours=1),
            reason="Synthetic late entry",
        )
        self.assertEqual(self.held(self.cabinet), [(early, 5, True)])
        # A withdrawal recorded later but effective before the transfer took the early layer, so
        # at the transfer's instant the shelf held only the later one (Codex review of #664).
        self.post(
            "WITHDRAWAL",
            [self.line(self.shelf, 5)],
            effective_at=now - datetime.timedelta(hours=2),
            reason="Synthetic late entry",
        )
        self.assertEqual(self.held(self.cabinet), [(later, 5, True)])
        self.assertEqual(self.held(self.shelf), [])
        self.assertEqual(self.value(self.cabinet).rounded, Decimal("10.00"))

    def test_an_accepted_backdated_posting_re_derives_later_takes_with_no_unknown_cost(self):
        # LCR-2, LCR-4 (issue #597): a backdated posting is accepted only when no group goes
        # below zero at any instant, so the replay in effective order re-derives what a later
        # withdrawal took, oldest layer first, and never pads a take with unknown cost.
        now = timezone.now()
        late = "Synthetic late entry"
        first = self.post(
            "RECEIPT",
            [self.line(self.shelf, 5, unit_cost="1")],
            effective_at=now - datetime.timedelta(hours=4),
            reason=late,
        )
        second = self.post(
            "RECEIPT",
            [self.line(self.shelf, 5, unit_cost="2")],
            effective_at=now - datetime.timedelta(hours=3),
            reason=late,
        )
        self.post("WITHDRAWAL", [self.line(self.shelf, 4)])
        self.assertEqual(self.held(self.shelf), [(first, 1, False), (second, 5, False)])
        taken = []
        real_take = costs._take

        def take(queue, quantity, pad=True):
            result = real_take(queue, quantity, pad)
            taken.extend(result)
            return result

        def replayed():
            taken.clear()
            with mock.patch.object(costs, "_take", take):
                entries = self.held(self.shelf)
                value = self.value(self.shelf)
            self.assertTrue(taken)
            self.assertTrue(all(entry.layer is not None for entry in taken))
            self.assertEqual(value.unknown_quantity, 0)
            self.assertEqual(
                sum(quantity for _layer, quantity, _moved in entries),
                self.group(self.shelf).quantity,
            )
            return entries, value.rounded

        # A withdrawal effective between the receipts takes from the first layer, so the later
        # withdrawal now takes the rest of it and one unit of the second.
        self.post(
            "WITHDRAWAL",
            [self.line(self.shelf, 2)],
            effective_at=now - datetime.timedelta(hours=3, minutes=30),
            reason=late,
        )
        self.assertEqual(replayed(), ([(second, 4, False)], Decimal("8.00")))
        # A receipt effective before both is taken first by both withdrawals.
        earliest = self.post(
            "RECEIPT",
            [self.line(self.shelf, 3, unit_cost="5")],
            effective_at=now - datetime.timedelta(hours=5),
            reason=late,
        )
        self.assertEqual(replayed(), ([(first, 2, False), (second, 5, False)], Decimal("12.00")))
        self.assertNotIn(earliest, [entry[0] for entry in self.held(self.shelf)])

    def test_one_transfer_moves_each_group_once_and_keeps_each_groups_layers(self):
        shelf_first = self.post("RECEIPT", [self.line(self.shelf, 3, unit_cost="1")])
        other_lot = self.post("RECEIPT", [self.line(self.shelf, 4, lot="L2", unit_cost="5")])
        # Two lines of one stock group in a posting are refused, so their chunks never mix.
        self.assertEqual(
            self.refused(
                "TRANSFER",
                [
                    self.line(self.shelf, 1, destination_location_id=self.cabinet),
                    self.line(self.shelf, 2, destination_location_id=self.cabinet),
                ],
            ),
            "DUPLICATE_STOCK_GROUP",
        )
        # Two groups between the same locations in one posting each keep their own layers.
        self.post(
            "TRANSFER",
            [
                self.line(self.shelf, 2, destination_location_id=self.cabinet),
                self.line(self.shelf, 3, lot="L2", destination_location_id=self.cabinet),
            ],
        )
        self.assertEqual(self.held(self.cabinet), [(shelf_first, 2, True)])
        cabinet_l2 = StockBalance.objects.get(
            item_id=self.item_id, location_id=self.cabinet, lot="L2", expiry=LATER
        )
        self.assertEqual(
            [
                (entry.layer.ledger_line.ledger_transaction_id, entry.quantity)
                for entry in costs.held(cabinet_l2)
            ],
            [(other_lot, 3)],
        )
        self.assertEqual(costs.group_value(cabinet_l2).rounded, Decimal("15.00"))

    def test_a_return_enters_with_unknown_cost(self):
        self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="5")])
        returned = self.post("RETURN", [self.line(self.shelf, 1)])
        self.assertEqual(
            [(layer.origin, layer.unit_cost) for layer in self.layers(returned)], [("RETURN", None)]
        )
        self.assertEqual(
            self.refused("RETURN", [self.line(self.shelf, 1, unit_cost="5")]), "COST_NOT_ALLOWED"
        )
        value = self.value(self.shelf)
        self.assertEqual((value.rounded, value.unknown_quantity), (Decimal("10.00"), 1))

    def test_stock_without_layers_counts_as_unknown_and_moves_as_unrecorded(self):
        with mock.patch("cya.inventory.ledger.costs.record_layers"):
            self.post("RECEIPT", [self.line(self.shelf, 6)])
        costed = self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="7")])
        self.assertEqual(self.value(self.shelf).unknown_quantity, 6)
        self.post("TRANSFER", [self.line(self.shelf, 7, destination_location_id=self.cabinet)])
        self.assertEqual(self.held(self.cabinet), [(None, 6, True), (costed, 1, True)])
        value = self.value(self.cabinet)
        self.assertEqual(
            (value.rounded, value.unknown_quantity, value.complete), (Decimal("7.00"), 6, False)
        )

    def test_entering_a_cost_is_validated_and_needs_financial_manage(self):
        for value in ("-1", "1.23456", "abc", "NaN", "Infinity", "1000000000", True, 1.5, ["1"]):
            with self.subTest(value=value):
                self.assertEqual(
                    self.refused("RECEIPT", [self.line(self.shelf, 1, unit_cost=value)]),
                    "INVALID_COST",
                )
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.shelf, 1, unit_cost="1")]),
            "COST_NOT_ALLOWED",
        )
        self.allow("manage_stock", self.shelf)
        self.post("RECEIPT", [self.line(self.shelf, 1)], actor=self.supervisor)
        with self.assertRaises(CommandDenied):
            self.post("RECEIPT", [self.line(self.shelf, 1, unit_cost="2")], actor=self.supervisor)
        self.allow("financial_manage", self.cabinet)
        with self.assertRaises(CommandDenied):
            self.post("RECEIPT", [self.line(self.shelf, 1, unit_cost="2")], actor=self.supervisor)
        self.allow("financial_manage", self.shelf)
        posted = self.post(
            "RECEIPT", [self.line(self.shelf, 1, unit_cost="2")], actor=self.supervisor
        )
        self.assertEqual(self.layers(posted)[0].unit_cost, Decimal("2"))


class CostCorrectionTests(CostCase):
    def test_a_correction_needs_a_reason_and_financial_manage_and_is_audited(self):
        posted = self.post("RECEIPT", [self.line(self.shelf, 4, unit_cost="2")])
        [layer] = self.layers(posted)
        for reason in ("", "   ", "x" * 2001, None):
            with self.subTest(reason=str(reason)[:5]):
                self.assertEqual(
                    self.correct_refusal(layer, "3", reason=reason), "COST_REASON_REQUIRED"
                )
        self.assertEqual(self.correct_refusal(layer, "2"), "NO_CHANGE")
        self.assertEqual(self.correct_refusal(layer, "-2"), "INVALID_COST")
        self.assertEqual(
            self.refusal(
                costs.correct_cost, layer_id=str(uuid4()), unit_cost="1", reason="Synthetic"
            ),
            "COST_LAYER_NOT_FOUND",
        )
        self.allow("financial_view", self.shelf)
        self.allow("financial_manage", self.cabinet)
        with self.assertRaises(CommandDenied):
            self.correct(layer, "3", actor=self.supervisor)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="COST_CORRECT", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.correct(layer, "3")
        self.correct(layer, None, reason="Synthetic invoice lost")
        rows = list(CostCorrection.objects.filter(layer=layer).order_by("sequence"))
        self.assertEqual(
            [(row.sequence, row.unit_cost, row.reason) for row in rows],
            [(1, Decimal("3"), "Synthetic invoice checked"), (2, None, "Synthetic invoice lost")],
        )
        self.assertEqual(self.value(self.shelf).unknown_quantity, 4)
        audited = AuditEvent.objects.filter(action="COST_CORRECT", outcome="SUCCEEDED")
        self.assertEqual(audited.count(), 2)
        self.assertEqual({row.target_type for row in audited}, {"LEDGER_TRANSACTION"})
        self.assertEqual({str(row.target_id) for row in audited}, {posted})

    def test_valuation_shows_only_locations_with_financial_view(self):
        self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="5")])
        self.post("RECEIPT", [self.line(self.cabinet, 3, unit_cost="1")])
        self.assertEqual(costs.valuation(self.admin).rounded, Decimal("13.00"))
        self.assertEqual(costs.valuation(self.supervisor).groups, [])
        self.allow("view_stock", self.shelf)
        self.allow("financial_view", self.cabinet)
        total = costs.valuation(self.supervisor)
        self.assertEqual(
            [balance.location_id for balance, _value in total.groups],
            [self.group(self.cabinet).location_id],
        )
        self.assertEqual(total.rounded, Decimal("3.00"))

    def assert_valued_as_each_group(self, user=None):
        """The bulk valuation agrees with the single-group replay, for every group."""
        total = costs.valuation(user or self.admin)
        self.assertTrue(total.groups)
        for balance, value in total.groups:
            alone = costs.group_value(StockBalance.objects.get(pk=balance.pk))
            self.assertEqual(
                (value.known, value.known_quantity, value.unknown_quantity),
                (alone.known, alone.known_quantity, alone.unknown_quantity),
            )
        return total

    def test_valuation_agrees_with_each_group_after_moves_and_corrections(self):
        other = self.create_item(internal_id="GLV-9", name="Synthetic other glove")
        first = self.post("RECEIPT", [self.line(self.shelf, 10, unit_cost="2.50")])
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        self.post("RECEIPT", [self.line(self.shelf, 6, lot="l1", unit_cost="7")])
        self.post("RECEIPT", [self.line(self.shelf, 4, item_id=other, unit_cost="0")])
        # All of this stock leaves the shelf: an emptied group is still part of the history.
        self.post("TRANSFER", [self.line(self.shelf, 15, destination_location_id=self.cabinet)])
        self.post("WITHDRAWAL", [self.line(self.cabinet, 3)])
        [layer] = self.layers(first)
        self.correct(layer, "9")
        self.correct(layer, "3")
        total = self.assert_valued_as_each_group()
        self.assertEqual(
            (total.rounded, total.known_quantity, total.unknown_quantity),
            (Decimal("63.00"), 17, 5),
        )
        # The latest correction may make the cost unknown again.
        self.correct(layer, None)
        total = self.assert_valued_as_each_group()
        self.assertEqual((total.rounded, total.unknown_quantity), (Decimal("42.00"), 12))

    def test_valuation_is_the_same_when_read_in_parts(self):
        for number in range(3):
            item = self.create_item(internal_id=f"PART-{number}", name=f"Synthetic {number}")
            self.post("RECEIPT", [self.line(self.shelf, 2, item_id=item, unit_cost="1")])
            self.post("RECEIPT", [self.line(self.cabinet, 1, item_id=item, unit_cost="4")])
        whole = costs.valuation(self.admin)
        with mock.patch.object(costs, "GROUPS_PER_READ", 1):
            parts = self.assert_valued_as_each_group()
        self.assertEqual(whole.rounded, Decimal("18.00"))
        self.assertEqual(
            [(balance.pk, value.known) for balance, value in parts.groups],
            [(balance.pk, value.known) for balance, value in whole.groups],
        )

    def test_more_stock_does_not_mean_more_valuation_queries(self):
        def stock(number):
            item = self.create_item(internal_id=f"MANY-{number}", name=f"Synthetic {number}")
            posted = self.post(
                "RECEIPT",
                [
                    self.line(place, 5, item_id=item, unit_cost="2")
                    for place in (self.shelf, self.cabinet)
                ],
            )
            self.post("WITHDRAWAL", [self.line(self.shelf, 1, item_id=item)])
            self.correct(self.layers(posted)[0], "3")

        def queries():
            with CaptureQueriesContext(connection) as captured:
                costs.valuation(self.admin)
            return len(captured)

        stock(0)
        before = queries()
        for number in range(1, 5):
            stock(number)
        self.assertEqual(queries(), before)


class CostDatabaseTests(CostCase):
    def test_layers_and_corrections_are_append_only(self):
        posted = self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="5")])
        [layer] = self.layers(posted)
        self.correct(layer, "6")
        for sql in (
            "UPDATE cost_layer SET unit_cost=1 WHERE id=%s",
            "DELETE FROM cost_layer WHERE id=%s",
            "UPDATE cost_correction SET unit_cost=1 WHERE layer_id=%s",
            "DELETE FROM cost_correction WHERE layer_id=%s",
        ):
            with self.subTest(sql=sql[:40]), self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql, [str(layer.pk)])

    def test_the_database_keeps_layers_on_their_lines(self):
        self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="5")])
        # Postings whose layers are left to this test, so each rule is checked on its own.
        with mock.patch("cya.inventory.ledger.costs.record_layers"):
            bare = self.post("RECEIPT", [self.line(self.shelf, 3)])
            moved = self.post(
                "TRANSFER", [self.line(self.shelf, 1, destination_location_id=self.cabinet)]
            )
        received = moved_line(bare, 1)

        def layer(line, **fields):
            return {
                "ledger_line": line,
                "balance_id": line.balance_id,
                "origin": "RECEIPT",
                "quantity": line.base_quantity,
                **fields,
            }

        for name, fields in (
            ("origin is not the line's type", layer(received, origin="RETURN")),
            ("less than the line", layer(received, quantity=2)),
            ("another group", layer(received, balance_id=moved_line(moved, 1).balance_id)),
            ("outgoing end", layer(moved_line(moved, -1), quantity=1, origin="TRANSFER")),
            ("incoming end of a transfer", layer(moved_line(moved, 1), origin="TRANSFER")),
            (
                "a return with a cost",
                layer(
                    received,
                    origin="RETURN",
                    unit_cost=Decimal("1"),
                    entered_unit_cost=Decimal("1"),
                ),
            ),
        ):
            with self.subTest(name), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    CostLayer.objects.create(organization=self.org, **fields)
        # The same line done right is accepted, once.
        CostLayer.objects.create(organization=self.org, **layer(received))
        with self.assertRaises(DatabaseError), transaction.atomic():
            CostLayer.objects.create(organization=self.org, **layer(received))
        self.assertEqual(CostLayer.objects.filter(ledger_line=received).count(), 1)

    def test_the_database_attributes_corrections_to_their_command(self):
        posted = self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="5")])
        [layer] = self.layers(posted)
        self.correct(layer, "6")
        genuine = CostCorrection.objects.get(layer=layer)
        foreign = layer.ledger_line.ledger_transaction
        for fields in (
            # A receipt of another command type.
            {
                "layer": layer,
                "sequence": 2,
                "command": foreign.command,
                "recorded_at": foreign.recorded_at,
            },
            # Out of sequence.
            {
                "layer": layer,
                "sequence": 3,
                "command": genuine.command,
                "recorded_at": genuine.recorded_at,
            },
        ):
            with self.subTest(sequence=fields["sequence"]), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    CostCorrection.objects.create(
                        organization=self.org,
                        actor_user=self.admin,
                        unit_cost=Decimal("1"),
                        entered_unit_cost=Decimal("1"),
                        reason="Synthetic forged",
                        **fields,
                    )
        self.assertEqual(CostCorrection.objects.count(), 1)


def moved_line(transaction_id, sign):
    from cya.inventory.models import LedgerLine

    lines = LedgerLine.objects.filter(ledger_transaction_id=transaction_id)
    return lines.get(base_quantity__lt=0) if sign < 0 else lines.get(base_quantity__gt=0)


class CostPageTests(CostCase):
    def call(self, user, method="get", data=None):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(
                "/inventory/value/", {"operation_id": str(uuid4()), **(data or {})}
            )
        else:
            request = factory.get("/inventory/value/")
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return stock_value(request)

    def test_the_value_page_needs_financial_view_and_states_unknown_cost(self):
        self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="5")])
        self.post("RECEIPT", [self.line(self.shelf, 3)])
        self.post("RECEIPT", [self.line(self.cabinet, 1, unit_cost="9")])
        self.allow("view_stock", self.shelf)
        self.assertEqual(self.call(self.supervisor).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_VALUE", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.allow("financial_view", self.shelf)
        page = self.call(self.supervisor)
        self.assertContains(page, "Incomplete")
        self.assertContains(page, "3 with unknown cost")
        self.assertContains(page, "10.00")
        self.assertNotContains(page, "Synthetic cabinet")
        self.assertNotContains(page, "Correct the cost")

    def test_a_manager_corrects_a_cost_from_the_page(self):
        posted = self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="5")])
        [layer] = self.layers(posted)
        self.assertContains(self.call(self.admin), "Correct the cost")
        refused = self.call(
            self.admin,
            "post",
            {"action": "correct", "layer_id": str(layer.pk), "unit_cost": "6", "reason": ""},
        )
        self.assertContains(refused, "Give a reason", status_code=409)
        done = self.call(
            self.admin,
            "post",
            {
                "action": "correct",
                "layer_id": str(layer.pk),
                "unit_cost": "6",
                "reason": "Synthetic invoice",
            },
        )
        self.assertEqual(done.status_code, 302)
        self.assertEqual(costs.unit_cost(layer), Decimal("6"))
        self.assertEqual(self.call(self.admin, "post", {"action": "other"}).status_code, 400)


class QuotedPriceTests(LedgerCase):
    """CAT-8: dated quoted prices, behind the financial grants at the agency root (IAZ-2)."""

    def setUp(self):
        super().setUp()
        supplier_id = self.invoke(suppliers.create_supplier, values=ACME).body["supplier_id"]
        self.link_id = self.invoke(
            suppliers.add_supplier_item,
            item_id=self.item_id,
            supplier_id=supplier_id,
            supplier_item_code="SYN-1",
        ).body["supplier_item_id"]

    def quote(self, price="2.5", quoted_on="2026-12-01", actor=None):
        return self.invoke(
            suppliers.add_quoted_price,
            actor,
            item_id=self.item_id,
            supplier_item_id=self.link_id,
            price=price,
            quoted_on=quoted_on,
        )

    def quote_refusal(self, price="2.5", quoted_on="2026-12-01", supplier_item_id=None):
        return self.refusal(
            suppliers.add_quoted_price,
            item_id=self.item_id,
            supplier_item_id=supplier_item_id or self.link_id,
            price=price,
            quoted_on=quoted_on,
        )

    def page(self, user, method="get", data=None):
        path = f"/inventory/catalog/{self.item_id}/"
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path)
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return catalog_item(request, item_id=self.item_id)

    def test_a_new_quote_is_a_new_entry_and_earlier_ones_are_kept(self):
        events = CatalogEvent.objects.count()
        self.quote("2.5", "2026-12-01")
        self.quote("3", "2026-12-10")
        rows = list(
            SupplierQuote.objects.filter(supplier_item_id=self.link_id).order_by("sequence")
        )
        self.assertEqual(
            [(row.sequence, row.price, row.quoted_on.isoformat()) for row in rows],
            [(1, Decimal("2.5"), "2026-12-01"), (2, Decimal("3"), "2026-12-10")],
        )
        # The catalog history, which catalog users read, records no price.
        self.assertEqual(CatalogEvent.objects.count(), events)
        audited = AuditEvent.objects.filter(action="CATALOG_QUOTE_ADD", outcome="SUCCEEDED")
        self.assertEqual(audited.count(), 2)
        self.assertEqual({row.target_type for row in audited}, {"CATALOG_ITEM"})

    def test_invalid_quotes_are_refused(self):
        for price, quoted_on, code in (
            ("", "2026-12-01", "INVALID_PRICE"),
            (None, "2026-12-01", "INVALID_PRICE"),
            ("-1", "2026-12-01", "INVALID_PRICE"),
            ("1.23456", "2026-12-01", "INVALID_PRICE"),
            ("abc", "2026-12-01", "INVALID_PRICE"),
            ("1", "", "INVALID_QUOTE_DATE"),
            ("1", "2026-13-01", "INVALID_QUOTE_DATE"),
            ("1", 20261201, "INVALID_QUOTE_DATE"),
            ("1", "2999-01-01", "QUOTE_DATE_IN_FUTURE"),
        ):
            with self.subTest(price=price, quoted_on=quoted_on):
                self.assertEqual(self.quote_refusal(price, quoted_on), code)
        self.assertEqual(
            self.quote_refusal(supplier_item_id=str(uuid4())), "SUPPLIER_ITEM_NOT_FOUND"
        )
        self.assertFalse(SupplierQuote.objects.exists())

    def test_adding_a_quote_needs_financial_manage_at_the_agency_root(self):
        self.allow("catalog")
        self.allow("financial_manage", self.shelf)
        # Financial manage at a location is not enough, nor is financial view at the root.
        with self.assertRaises(CommandDenied):
            self.quote(actor=self.supervisor)
        self.allow("financial_view")
        with self.assertRaises(CommandDenied):
            self.quote(actor=self.supervisor)
        self.assertEqual(
            AuditEvent.objects.filter(
                action="CATALOG_QUOTE_ADD", outcome="DENIED", actor_user=self.supervisor
            ).count(),
            2,
        )
        self.allow("financial_manage")
        self.quote(actor=self.supervisor)
        self.assertEqual(SupplierQuote.objects.count(), 1)

    def test_the_catalog_page_shows_quotes_only_with_financial_view_at_the_root(self):
        self.quote("2.5", "2026-12-01")
        self.allow("catalog")
        self.allow("financial_view", self.shelf)
        page = self.page(self.supervisor)
        self.assertContains(page, "SYN-1")
        self.assertNotIn("2.5000", page_text(page))
        self.assertNotContains(page, "Quoted price")
        self.assertNotContains(page, "quoted price")
        self.allow("financial_view")
        page = self.page(self.supervisor)
        self.assertContains(page, "2.5000, quoted 2026-12-01")
        self.assertNotContains(page, "Add quoted price")
        admin = self.page(self.admin)
        self.assertContains(admin, "Add quoted price")
        done = self.page(
            self.admin,
            "post",
            {
                "action": "add_quoted_price",
                "supplier_item_id": self.link_id,
                "price": "4",
                "quoted_on": "2026-12-05",
            },
        )
        self.assertEqual(done.status_code, 302)
        refused = self.page(
            self.admin,
            "post",
            {
                "action": "add_quoted_price",
                "supplier_item_id": self.link_id,
                "price": "x",
                "quoted_on": "2026-12-05",
            },
        )
        self.assertContains(refused, "Enter a price", status_code=409)
        self.assertEqual(SupplierQuote.objects.count(), 2)

    def test_the_database_keeps_quotes_attributed_numbered_and_append_only(self):
        self.quote()
        genuine = SupplierQuote.objects.get()
        posted = self.post("RECEIPT", [self.line(self.shelf, 1)])
        from cya.inventory.models import LedgerTransaction

        foreign = LedgerTransaction.objects.get(pk=posted)
        for fields in (
            {"sequence": 2, "command": foreign.command, "recorded_at": foreign.recorded_at},
            {"sequence": 3, "command": genuine.command, "recorded_at": genuine.recorded_at},
        ):
            with self.subTest(sequence=fields["sequence"]), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    SupplierQuote.objects.create(
                        organization=self.org,
                        supplier_item_id=self.link_id,
                        actor_user=self.admin,
                        price=Decimal("1"),
                        quoted_on=genuine.quoted_on,
                        **fields,
                    )
        for sql in (
            "UPDATE catalog_supplier_quote SET price=1 WHERE id=%s",
            "DELETE FROM catalog_supplier_quote WHERE id=%s",
        ):
            with self.subTest(sql=sql[:30]), self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql, [str(genuine.pk)])
        self.assertEqual(SupplierQuote.objects.count(), 1)
