"""Stock selection and allocation (SPEC 10.8 MOV-2, LOT-3/4, CST-2; issue #588)."""

import datetime
from unittest import mock

from django.utils import timezone

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import allocation, catalog, costs, ledger
from cya.inventory.models import (
    CatalogItem,
    LedgerLine,
    LedgerTransaction,
    StockBalance,
    StorageLocation,
)
from cya.inventory.tests.test_catalog import GLOVES
from cya.inventory.tests.test_ledger import LATER
from cya.inventory.tests.test_lots import LotCase
from cya.testing.transfers import record_transit_location


class AllocationCase(LotCase):
    def group(self, location_id=None, lot="L1", expiry=LATER, variant_id=None):
        return StockBalance.objects.get(
            item_id=self.item_id,
            location_id=location_id or self.shelf,
            lot=lot,
            expiry=datetime.date.fromisoformat(expiry) if expiry else None,
            variant_id=variant_id,
        )

    def suggest(
        self,
        quantity,
        *,
        operation="WITHDRAWAL",
        actor=None,
        location_id=None,
        item_id=None,
        **extra,
    ):
        return allocation.suggest(
            actor or self.admin,
            operation=operation,
            item_id=item_id or self.item_id,
            location_id=location_id or self.shelf,
            quantity=quantity,
            **extra,
        )

    def validate(
        self,
        picks,
        quantity,
        *,
        operation="WITHDRAWAL",
        actor=None,
        location_id=None,
        item_id=None,
        **extra,
    ):
        return allocation.validate(
            actor or self.admin,
            operation=operation,
            item_id=item_id or self.item_id,
            location_id=location_id or self.shelf,
            quantity=quantity,
            picks=picks,
            **extra,
        )

    def picks(self, selection):
        return [
            {"balance_id": line.balance_id, "quantity": line.quantity} for line in selection.lines
        ]

    def move(self, selection, transaction_type="WITHDRAWAL", actor=None, **extra):
        lines = [line.as_ledger_line() for line in selection.lines]
        destination = extra.pop("destination_location_id", None)
        if destination is not None:
            for line in lines:
                line["destination_location_id"] = destination
        return self.post(transaction_type, lines, actor=actor, **extra)

    def expired_on_shelf(self, lot="EXPIRED", quantity=3):
        values = self.dated(-1, lot)
        self.post(
            "RECEIPT",
            [self.line(self.shelf, quantity, **values)],
            effective_at=timezone.now() - datetime.timedelta(days=2),
            reason="Synthetic late receipt",
        )
        return values


class SuggestionTests(AllocationCase):
    def test_fefo_then_fifo_splits_across_groups_and_unknown_expiry_comes_last(self):
        self.invoke(
            catalog.update_item,
            item_id=self.item_id,
            revision=1,
            values={**GLOVES, "expiry_policy": "OPTIONAL"},
        )
        soon = self.dated(5, "SOON")
        first = self.dated(10, "FIRST")
        second = self.dated(10, "SECOND")
        unknown_first = {"lot": "UNKNOWN-1", "expiry": None}
        unknown_second = {"lot": "UNKNOWN-2", "expiry": None}
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 2, **soon),
                self.line(self.shelf, 3, **first),
                self.line(self.shelf, 3, **second),
                self.line(self.shelf, 2, **unknown_first),
                self.line(self.shelf, 3, **unknown_second),
            ],
        )
        selection = self.suggest(13)
        self.assertEqual(
            [(line.lot, line.quantity) for line in selection.lines],
            [
                ("SOON", 2),
                ("FIRST", 3),
                ("SECOND", 3),
                ("UNKNOWN-1", 2),
                ("UNKNOWN-2", 3),
            ],
        )
        self.assertEqual(selection.shortfall, 0)
        self.assertTrue(selection.complete)
        self.assertFalse(selection.physical_override)

    def test_fifo_uses_the_oldest_remaining_stock_not_the_groups_first_receipt(self):
        now = timezone.now()
        for hours, lot in ((3, "A"), (2, "B"), (1, "A")):
            self.post(
                "RECEIPT",
                [self.line(self.shelf, 5, lot=lot)],
                effective_at=now - datetime.timedelta(hours=hours),
                reason="Synthetic layer order",
            )
        # A's first layer is gone; B arrived before A's remaining layer.
        self.post("WITHDRAWAL", [self.line(self.shelf, 5, lot="A")])
        selection = self.suggest(6)
        self.assertEqual(
            [(line.lot, line.quantity) for line in selection.lines],
            [("B", 5), ("A", 1)],
        )

    def test_unrecorded_stock_falls_back_to_ledger_receipt_order(self):
        with mock.patch("cya.inventory.ledger.costs.record_layers"):
            self.post(
                "RECEIPT",
                [self.line(self.shelf, 2, lot="A"), self.line(self.shelf, 3, lot="B")],
            )
        selection = self.suggest(5)
        self.assertEqual(
            [(line.lot, line.quantity) for line in selection.lines], [("A", 2), ("B", 3)]
        )

    def test_suggestion_is_short_when_usable_stock_is_short(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        selection = self.suggest(8)
        self.assertEqual([(line.lot, line.quantity) for line in selection.lines], [("L1", 5)])
        self.assertEqual(selection.shortfall, 3)
        self.assertFalse(selection.complete)

    def test_only_the_requested_variant_is_suggested(self):
        small = self.add_variant(self.item_id, "GLV-1-S", {"Size": "S"})
        medium = self.add_variant(self.item_id, "GLV-1-M", {"Size": "M"})
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 2, variant_id=small),
                self.line(self.shelf, 4, variant_id=medium),
            ],
        )
        selection = self.suggest(10, variant_id=small)
        self.assertEqual(
            [(line.variant_id, line.quantity) for line in selection.lines],
            [(small, 2)],
        )
        self.assertEqual(selection.shortfall, 8)

    def test_expired_quarantine_and_held_groups_are_not_suggested(self):
        self.expired_on_shelf()
        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        self.post("RECEIPT", [self.line(quarantine, 4, lot="Q")])
        self.assertEqual(self.suggest(1).lines, ())
        self.assertEqual(self.suggest(1, location_id=quarantine).lines, ())
        # Held is #595's row; selection already obeys the shared usability reason.
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("HELD",)):
            self.assertEqual(self.suggest(1).lines, ())

    def test_in_transit_locations_are_not_selectable(self):
        transit = record_transit_location(
            organization=self.org, user=self.supervisor, name="Synthetic transit"
        )
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(1, location_id=str(transit.pk))
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_POSTABLE")

    def test_picks_are_an_unordered_confirmation_and_deviations_are_overrides(self):
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 2, lot="A"), self.line(self.shelf, 3, lot="B")],
        )
        suggested = self.suggest(5)
        reversed_picks = list(reversed(self.picks(suggested)))
        confirmed = self.validate(reversed_picks, 5)
        self.assertFalse(confirmed.physical_override)
        changed = [dict(reversed_picks[0], quantity=2), reversed_picks[1]]
        overridden = self.validate(changed, 5)
        self.assertTrue(overridden.physical_override)
        self.assertEqual(overridden.shortfall, 1)


class ValidationTests(AllocationCase):
    def test_physical_pick_cannot_exceed_group_or_request(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        group = self.group()
        for picks, quantity, reason in (
            ([{"balance_id": str(group.pk), "quantity": 6}], 6, "INSUFFICIENT_STOCK"),
            ([{"balance_id": str(group.pk), "quantity": 6}], 5, "INSUFFICIENT_STOCK"),
            ([{"balance_id": str(group.pk), "quantity": 3}], 2, "SELECTION_EXCEEDS_REQUEST"),
        ):
            with self.subTest(reason=reason, quantity=quantity):
                with self.assertRaises(CommandRefused) as raised:
                    self.validate(picks, quantity)
                self.assertEqual(raised.exception.reason_code, reason)

    def test_invalid_picks_and_quantities_are_refused(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        group = self.group()
        good = {"balance_id": str(group.pk), "quantity": 1}
        cases = (
            ([], 1, "INVALID_PICKS"),
            ([good, good], 2, "DUPLICATE_STOCK_GROUP"),
            ([{"balance_id": str(group.pk)}], 1, "INVALID_PICKS"),
            ([{"balance_id": str(group.pk), "quantity": 1, "x": 1}], 1, "INVALID_PICKS"),
            ([{"balance_id": "not-an-id", "quantity": 1}], 1, "STOCK_GROUP_NOT_FOUND"),
            ([{"balance_id": str(group.pk), "quantity": 0}], 1, "INVALID_QUANTITY"),
            ([{"balance_id": str(group.pk), "quantity": True}], 1, "INVALID_QUANTITY"),
            ([{"balance_id": str(group.pk), "quantity": 1.5}], 1, "INVALID_QUANTITY"),
        )
        for picks, quantity, reason in cases:
            with self.subTest(reason=reason, picks=picks):
                with self.assertRaises(CommandRefused) as raised:
                    self.validate(picks, quantity)
                self.assertEqual(raised.exception.reason_code, reason)
        for quantity in (0, -1, True, 1.5, "1", 10**13):
            with self.subTest(quantity=quantity):
                with self.assertRaises(CommandRefused) as raised:
                    self.suggest(quantity)
                self.assertEqual(raised.exception.reason_code, "INVALID_QUANTITY")

    def test_unknown_item_variant_operation_and_locations_are_refused(self):
        self.post("RECEIPT", [self.line(self.shelf, 2)])
        for kwargs, reason in (
            ({"item_id": "00000000-0000-0000-0000-000000000000"}, "CATALOG_ITEM_NOT_FOUND"),
            ({"variant_id": "00000000-0000-0000-0000-000000000000"}, "CATALOG_VARIANT_NOT_FOUND"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaises(CommandRefused) as raised:
                    self.suggest(1, **kwargs)
                self.assertEqual(raised.exception.reason_code, reason)
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(1, operation="OTHER")
        self.assertEqual(raised.exception.reason_code, "INVALID_OPERATION")
        for location_id in (self.cabinet, "00000000-0000-0000-0000-000000000000"):
            with self.subTest(location_id=location_id):
                if location_id == self.cabinet:
                    self.assertEqual(self.suggest(1, location_id=location_id).lines, ())
                    continue
                with self.assertRaises(CommandRefused) as raised:
                    self.suggest(1, location_id=location_id)
                self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_FOUND")
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(1, destination_location_id=self.cabinet)
        self.assertEqual(raised.exception.reason_code, "INVALID_DESTINATION")

    def test_variant_required_for_a_parent_item(self):
        parent = self.create_item(internal_id="PARENT")
        self.add_variant(parent, "PARENT-S", {"Size": "S"})
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(1, item_id=parent)
        self.assertEqual(raised.exception.reason_code, "VARIANT_REQUIRED")

    def test_non_stock_asset_and_returnable_targets_are_refused(self):
        service = self.create_item(
            internal_id="SVC",
            **{"kind": "SERVICE", "tracking_mode": None, "lot_policy": None, "expiry_policy": None},
        )
        asset = self.create_item(internal_id="ASSET", tracking_mode="INDIVIDUAL")
        returnable = self.create_item(internal_id="RETURN", tracking_mode="RETURNABLE")
        for item_id, reason in (
            (service, "ITEM_NOT_STOCKED"),
            (asset, "ITEM_IS_ASSET"),
            (returnable, "PROPERTY_ASSIGNMENT_REQUIRED"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaises(CommandRefused) as raised:
                    self.suggest(1, item_id=item_id)
                self.assertEqual(raised.exception.reason_code, reason)


class PermissionAndIsolationTests(AllocationCase):
    def setUp(self):
        super().setUp()
        self.post("RECEIPT", [self.line(self.shelf, 5)])

    def test_withdraw_only_without_view_stock_cannot_see_groups(self):
        self.allow("withdraw", self.shelf)
        picks = self.picks(self.suggest(1))
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(1, actor=self.supervisor)
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_FOUND")
        with self.assertRaises(CommandRefused) as raised:
            self.validate(picks, 1, actor=self.supervisor)
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_FOUND")

    def test_view_only_cannot_use_the_operation_but_both_permissions_work(self):
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(1, actor=self.supervisor)
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_FOUND")
        self.allow("view_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.suggest(1, actor=self.supervisor)
        self.allow("withdraw", self.shelf)
        selection = self.suggest(1, actor=self.supervisor)
        self.assertEqual(len(selection.lines), 1)
        self.assertEqual(
            len(self.validate(self.picks(selection), 1, actor=self.supervisor).lines), 1
        )

    def test_transfer_needs_manage_stock_at_both_endpoints(self):
        self.allow("manage_stock", self.shelf)
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(
                1,
                operation="TRANSFER",
                actor=self.supervisor,
                destination_location_id=self.cabinet,
            )
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_FOUND")
        self.allow("view_stock", self.shelf)
        self.allow("view_stock", self.cabinet)
        with self.assertRaises(CommandDenied):
            self.suggest(
                1,
                operation="TRANSFER",
                actor=self.supervisor,
                destination_location_id=self.cabinet,
            )
        self.allow("manage_stock", self.cabinet)
        selection = self.suggest(
            1,
            operation="TRANSFER",
            actor=self.supervisor,
            destination_location_id=self.cabinet,
        )
        self.assertEqual(selection.shortfall, 0)
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(
                1,
                operation="TRANSFER",
                actor=self.supervisor,
            )
        self.assertEqual(raised.exception.reason_code, "DESTINATION_REQUIRED")
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(
                1,
                operation="TRANSFER",
                actor=self.supervisor,
                destination_location_id=self.shelf,
            )
        self.assertEqual(raised.exception.reason_code, "TRANSFER_SAME_LOCATION")

    def test_source_access_is_checked_before_item_identity(self):
        for item_id in (self.item_id, "00000000-0000-0000-0000-000000000000"):
            with self.subTest(item_id=item_id):
                with self.assertRaises(CommandRefused) as raised:
                    self.suggest(1, actor=self.supervisor, item_id=item_id)
                self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_FOUND")

    def test_cross_tenant_item_location_and_balance_are_not_found(self):
        other = Organization.objects.create(name="Other synthetic agency", station_zone="UTC")
        foreign_item = CatalogItem.objects.create(
            organization=other,
            internal_id="FOREIGN",
            name="Foreign synthetic item",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="OPTIONAL",
            expiry_policy="OPTIONAL",
        )
        foreign_location = StorageLocation.objects.create(
            organization=other, name="Foreign synthetic shelf"
        )
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(1, item_id=str(foreign_item.pk))
        self.assertEqual(raised.exception.reason_code, "CATALOG_ITEM_NOT_FOUND")
        with self.assertRaises(CommandRefused) as raised:
            self.suggest(1, location_id=str(foreign_location.pk))
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_FOUND")
        foreign_balance = StockBalance.objects.create(
            organization=other,
            item=foreign_item,
            location=foreign_location,
            lot="",
            expiry=None,
            group_key=ledger.group_key(
                item_id=foreign_item.pk,
                variant_id=None,
                location_id=foreign_location.pk,
                lot="",
                expiry=None,
            ),
        )
        with self.assertRaises(CommandRefused) as raised:
            self.validate([{"balance_id": str(foreign_balance.pk), "quantity": 1}], 1)
        self.assertEqual(raised.exception.reason_code, "STOCK_GROUP_NOT_FOUND")


class MovementTests(AllocationCase):
    def test_withdrawal_refuses_every_unusable_physical_override(self):
        expired = self.expired_on_shelf()
        group = self.group(lot=expired["lot"], expiry=expired["expiry"])
        picks = [{"balance_id": str(group.pk), "quantity": 1}]
        with self.assertRaises(CommandRefused) as raised:
            self.validate(picks, 1)
        self.assertEqual(raised.exception.reason_code, "STOCK_EXPIRED")
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("HELD",)):
            with self.assertRaises(CommandRefused) as raised:
                self.validate(picks, 1)
            self.assertEqual(raised.exception.reason_code, "STOCK_HELD")
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("IN_TRANSIT",)):
            with self.assertRaises(CommandRefused) as raised:
                self.validate(picks, 1)
            self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_POSTABLE")

    def test_transfer_into_quarantine_allows_only_the_expired_exception(self):
        expired = self.expired_on_shelf()
        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        expired_group = self.group(lot=expired["lot"], expiry=expired["expiry"])
        picks = [{"balance_id": str(expired_group.pk), "quantity": 1}]
        # Suggestions remain usable-only.
        self.assertEqual(
            self.suggest(1, operation="TRANSFER", destination_location_id=quarantine).lines,
            (),
        )
        selected = self.validate(picks, 1, operation="TRANSFER", destination_location_id=quarantine)
        self.assertEqual(selected.lines[0].unusable_reasons, ("EXPIRED",))
        self.assertTrue(selected.physical_override)
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("HELD",)):
            with self.assertRaises(CommandRefused) as raised:
                self.validate(picks, 1, operation="TRANSFER", destination_location_id=quarantine)
            self.assertEqual(raised.exception.reason_code, "STOCK_HELD")

    def test_quarantine_exit_requires_adjust_and_neither_expired_nor_held(self):
        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        self.post("RECEIPT", [self.line(quarantine, 4, lot="Q")])
        group = self.group(location_id=quarantine, lot="Q")
        picks = [{"balance_id": str(group.pk), "quantity": 1}]
        self.allow("manage_stock", quarantine)
        self.allow("manage_stock", self.shelf)
        self.allow("view_stock", quarantine)
        with self.assertRaises(CommandDenied):
            self.validate(
                picks,
                1,
                operation="TRANSFER",
                actor=self.supervisor,
                location_id=quarantine,
                destination_location_id=self.shelf,
            )
        self.allow("adjust", quarantine)
        selected = self.validate(
            picks,
            1,
            operation="TRANSFER",
            actor=self.supervisor,
            location_id=quarantine,
            destination_location_id=self.shelf,
        )
        self.assertEqual(selected.lines[0].unusable_reasons, ("QUARANTINED",))
        with mock.patch(
            "cya.inventory.stock.unusable_reasons",
            return_value=("EXPIRED", "QUARANTINED"),
        ):
            with self.assertRaises(CommandRefused) as raised:
                self.validate(
                    picks,
                    1,
                    operation="TRANSFER",
                    actor=self.supervisor,
                    location_id=quarantine,
                    destination_location_id=self.shelf,
                )
            self.assertEqual(raised.exception.reason_code, "STOCK_EXPIRED")
        with mock.patch(
            "cya.inventory.stock.unusable_reasons",
            return_value=("HELD", "QUARANTINED"),
        ):
            with self.assertRaises(CommandRefused) as raised:
                self.validate(
                    picks,
                    1,
                    operation="TRANSFER",
                    actor=self.supervisor,
                    location_id=quarantine,
                    destination_location_id=self.shelf,
                )
            self.assertEqual(raised.exception.reason_code, "STOCK_HELD")

    def test_disposition_accepts_usable_expired_held_and_quarantined_but_not_transit(self):
        self.post("RECEIPT", [self.line(self.shelf, 4, lot="USABLE")])
        usable = self.group(lot="USABLE")
        expired_values = self.expired_on_shelf()
        expired = self.group(lot=expired_values["lot"], expiry=expired_values["expiry"])
        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        self.post("RECEIPT", [self.line(quarantine, 2, lot="Q")])
        quarantined = self.group(location_id=quarantine, lot="Q")
        for group, location_id in (
            (usable, self.shelf),
            (expired, self.shelf),
            (quarantined, quarantine),
        ):
            with self.subTest(group=group.lot, location=location_id):
                selected = self.validate(
                    [{"balance_id": str(group.pk), "quantity": 1}],
                    1,
                    operation="DISPOSITION",
                    location_id=location_id,
                )
                self.assertEqual(selected.shortfall, 0)
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("HELD",)):
            selected = self.validate(
                [{"balance_id": str(usable.pk), "quantity": 1}],
                1,
                operation="DISPOSITION",
            )
            self.assertEqual(selected.lines[0].unusable_reasons, ("HELD",))
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("IN_TRANSIT",)):
            with self.assertRaises(CommandRefused) as raised:
                self.validate(
                    [{"balance_id": str(usable.pk), "quantity": 1}],
                    1,
                    operation="DISPOSITION",
                )
            self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_POSTABLE")
        transit = record_transit_location(
            organization=self.org, user=self.supervisor, name="Synthetic transit"
        )
        with self.assertRaises(CommandRefused) as raised:
            self.validate(
                [{"balance_id": str(usable.pk), "quantity": 1}],
                1,
                operation="DISPOSITION",
                location_id=str(transit.pk),
            )
        self.assertEqual(raised.exception.reason_code, "LOCATION_NOT_POSTABLE")


class HistoryAndConcurrencyTests(AllocationCase):
    def test_selection_writes_no_ledger_audit_or_command_rows(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        counts = (
            LedgerTransaction.objects.count(),
            LedgerLine.objects.count(),
            StockBalance.objects.count(),
            AuditEvent.objects.count(),
            CommandReceipt.objects.count(),
        )
        selection = self.suggest(2)
        self.validate(self.picks(selection), 2)
        self.assertEqual(
            counts,
            (
                LedgerTransaction.objects.count(),
                LedgerLine.objects.count(),
                StockBalance.objects.count(),
                AuditEvent.objects.count(),
                CommandReceipt.objects.count(),
            ),
        )

    def test_two_selections_do_not_reserve_and_the_ledger_prevents_double_allocation(self):
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        first = self.suggest(8)
        second = self.suggest(8)
        self.assertEqual((first.shortfall, second.shortfall), (0, 0))
        self.move(first)
        self.assertEqual(self.balance(self.shelf), 2)
        with self.assertRaises(CommandRefused) as raised:
            self.validate(self.picks(second), 8)
        self.assertEqual(raised.exception.reason_code, "INSUFFICIENT_STOCK")
        # LED-3/4: the second posting is refused rather than allocating the same stock twice.
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.shelf, 8)]), "INSUFFICIENT_STOCK"
        )
        self.assertEqual(self.balance(self.shelf), 2)
        self.assertEqual(LedgerTransaction.objects.filter(transaction_type="WITHDRAWAL").count(), 1)

    def test_posted_lines_keep_the_choice_and_cost_layers_fifo(self):
        first = self.post("RECEIPT", [self.line(self.shelf, 5, unit_cost="1")])
        self.post("RECEIPT", [self.line(self.shelf, 5, unit_cost="2")])
        selection = self.suggest(7)
        transaction_id = self.move(selection)
        line = LedgerLine.objects.get(ledger_transaction_id=transaction_id)
        self.assertEqual((line.lot, line.expiry.isoformat(), line.base_quantity), ("L1", LATER, -7))
        self.assertEqual(line.ledger_transaction.actor_user_id, self.admin.pk)
        held = costs.held(self.group())
        self.assertEqual([(entry.quantity, entry.layer.unit_cost) for entry in held], [(3, 2)])
        self.assertEqual(LedgerTransaction.objects.get(pk=first).lines.get().base_quantity, 5)

    def test_transfer_selection_moves_cost_layers_with_the_stock(self):
        self.post("RECEIPT", [self.line(self.shelf, 6, unit_cost="2.50")])
        selection = self.validate(
            [
                {
                    "balance_id": str(self.group().pk),
                    "quantity": 4,
                }
            ],
            4,
            operation="TRANSFER",
            destination_location_id=self.cabinet,
        )
        self.move(selection, "TRANSFER", destination_location_id=self.cabinet)
        held = costs.held(self.group(location_id=self.cabinet))
        self.assertEqual([(entry.quantity, entry.transferred) for entry in held], [(4, True)])
        self.assertEqual(costs.group_value(self.group(location_id=self.cabinet)).rounded, 10)

    def test_as_ledger_line_has_only_the_common_fields(self):
        self.post("RECEIPT", [self.line(self.shelf, 2)])
        line = self.suggest(1).lines[0].as_ledger_line()
        self.assertEqual(
            set(line),
            {"item_id", "variant_id", "location_id", "quantity", "lot", "expiry"},
        )
        self.assertEqual((line["item_id"], line["quantity"]), (self.item_id, 1))
