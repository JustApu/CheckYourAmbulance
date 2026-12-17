"""Supply returns (SPEC 10.8 MOV-9, 10.7 LED-2, CST-1, LOT-1, LOT-3; issue #593)."""

import importlib
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import returns, withdrawals
from cya.inventory.models import (
    CatalogItem,
    CostLayer,
    InventoryReturn,
    InventoryReturnEvent,
    InventoryReturnLine,
    InventoryWithdrawal,
    InventoryWithdrawalEvent,
    InventoryWithdrawalLine,
    InventoryWithdrawalPick,
    LedgerTransaction,
    StockBalance,
)
from cya.inventory.return_views import return_detail, return_list, return_new
from cya.inventory.tests.test_ledger import LATER, NO_POLICIES
from cya.inventory.tests.test_withdrawals import WithdrawalCase
from cya.inventory.withdrawal_views import withdrawal_detail
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules

TRAINING = {"source": "TRAINING"}
OTHER_DATE = "2031-06-30"


class ReturnCase(WithdrawalCase):
    def withdrawn(self, quantity, stock=None, location_id=None, header=None):
        """A posted withdrawal of one line: ``quantity`` taken from a group holding ``stock``
        (default: as much), so a line larger than the group is overdrawn."""
        group = self.stock(quantity if stock is None else stock, location_id)
        take = min(quantity, group.quantity)
        withdrawal_id = self.wdraft(
            [self.wline(quantity, [self.pick(group, take)], location_id)],
            header or {"destination": "TRAINING"},
        )
        self.submit(withdrawal_id)
        (line,) = self.lines_of(withdrawal_id)
        return withdrawal_id, line, line.picks.first()

    def rline(self, quantity, line=None, pick=None, location_id=None, **extra):
        values = {
            "item_id": self.item_id,
            "location_id": location_id or self.shelf,
            "quantity": quantity,
            "lot": "L1",
            "expiry": LATER,
        }
        if line is not None:
            values["withdrawal_line_id"] = str(line.pk)
        if pick is not None:
            values["withdrawal_pick_id"] = str(pick.pk)
        values.update(extra)
        return values

    def linked(self, withdrawal_id, source="TRAINING"):
        return {"source": source, "withdrawal_id": withdrawal_id}

    def give_back(self, lines, header=TRAINING, actor=None):
        return self.invoke(returns.post_return, actor, header=dict(header), lines=lines).body

    def refused_return(self, lines, header=TRAINING, actor=None):
        return self.refusal(returns.post_return, actor, header=dict(header), lines=lines)


class ReturnCommandTests(ReturnCase):
    def test_an_unlinked_return_posts_one_return_transaction_with_unknown_cost(self):
        body = self.give_back([self.rline(3)])
        self.assertEqual(self.balance(self.shelf), 3)
        row = InventoryReturn.objects.get(pk=body["return_id"])
        self.assertEqual((row.source, row.withdrawal_id), ("TRAINING", None))
        txn = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(row.posted_transaction_id, txn.pk)
        self.assertEqual((txn.transaction_type, txn.line_count), ("RETURN", 1))
        self.assertEqual(txn.command.command_type, "INVENTORY_RETURN_POST")
        self.assertEqual((txn.recorded_at, txn.actor_user_id), (row.posted_at, self.admin.pk))
        (line,) = InventoryReturnLine.objects.filter(inventory_return=row)
        self.assertEqual((line.ledger_line.base_quantity, line.lot), (3, "L1"))
        # CST-1: a return comes back at an unknown cost.
        layer = CostLayer.objects.get(ledger_line=line.ledger_line)
        self.assertEqual((layer.origin, layer.unit_cost, layer.quantity), ("RETURN", None, 3))
        (event,) = InventoryReturnEvent.objects.filter(inventory_return=row)
        self.assertEqual((event.sequence, event.event_type), (1, "POSTED"))
        self.assertEqual(event.snapshot, returns.snapshot(row, [line]))
        self.assertTrue(
            AuditEvent.objects.filter(target_type="INVENTORY_RETURN", target_id=row.pk).exists()
        )

    def test_lot_and_expiry_follow_the_items_policies(self):
        # LOT-1: the expiry is required for this item, the lot optional.
        self.assertEqual(self.refused_return([self.rline(1, expiry=None)]), "EXPIRY_REQUIRED")
        self.give_back([self.rline(1, lot="")])
        self.assertEqual(self.balance(self.shelf, lot=""), 1)
        saline = self.create_item(
            internal_id="SAL-1",
            name="Synthetic saline",
            lot_policy="REQUIRED",
            expiry_policy="NOT_TRACKED",
        )
        self.assertEqual(
            self.refused_return([self.rline(1, item_id=saline, lot="", expiry=None)]),
            "LOT_REQUIRED",
        )
        self.assertEqual(
            self.refused_return([self.rline(1, item_id=saline, lot="S1")]), "EXPIRY_NOT_TRACKED"
        )
        self.give_back([self.rline(1, item_id=saline, lot="S1", expiry=None)])

    def test_expired_stock_comes_back_only_into_quarantine(self):
        expired = self.dated(-1, "OLD")
        self.assertEqual(self.refused_return([self.rline(2, **expired)]), "STOCK_EXPIRED")
        quarantine = self.location("Synthetic quarantine", "QUARANTINE")
        self.give_back([self.rline(2, location_id=quarantine, **expired)])
        self.assertEqual(self.balance(quarantine, **expired), 2)

    def test_ac50_4_a_linked_return_changes_nothing_on_its_withdrawal(self):
        withdrawal_id, line, pick = self.withdrawn(4, stock=10)

        def state():
            return (
                list(InventoryWithdrawal.objects.filter(pk=withdrawal_id).values()),
                list(InventoryWithdrawalLine.objects.filter(withdrawal_id=withdrawal_id).values()),
                list(InventoryWithdrawalPick.objects.filter(line=line).values()),
                list(InventoryWithdrawalEvent.objects.filter(withdrawal_id=withdrawal_id).values()),
                list(LedgerTransaction.objects.filter(transaction_type="WITHDRAWAL").values()),
            )

        before = state()
        body = self.give_back([self.rline(2, line, pick)], self.linked(withdrawal_id))
        self.assertEqual(state(), before)
        self.assertEqual(self.balance(self.shelf), 8)
        row = InventoryReturn.objects.get(pk=body["return_id"])
        self.assertEqual(str(row.withdrawal_id), withdrawal_id)
        (returned,) = row.lines.all()
        self.assertEqual(
            (returned.withdrawal_line_id, returned.withdrawal_pick_id), (line.pk, pick.pk)
        )
        # A linked return is also at an unknown cost (CST-1); a cost is corrected later (CST-3).
        self.assertIsNone(CostLayer.objects.get(ledger_line=returned.ledger_line).unit_cost)

    def test_a_pick_comes_back_with_its_lot_and_expiry_and_at_most_what_it_removed(self):
        withdrawal_id, line, pick = self.withdrawn(4, stock=10)
        header = self.linked(withdrawal_id)
        for extra in ({"lot": "L2"}, {"lot": "l1"}, {"expiry": OTHER_DATE}):
            with self.subTest(extra=extra):
                self.assertEqual(
                    self.refused_return([self.rline(1, line, pick, **extra)], header),
                    "RETURN_LOT_MISMATCH",
                )
        self.assertEqual(
            self.refused_return([self.rline(5, line, pick)], header), "RETURN_EXCEEDS_WITHDRAWN"
        )
        self.give_back([self.rline(3, line, pick)], header)
        self.assertEqual(
            self.refused_return([self.rline(2, line, pick)], header), "RETURN_EXCEEDS_WITHDRAWN"
        )
        self.give_back([self.rline(1, line, pick)], header)
        self.assertEqual(
            self.refused_return([self.rline(1, line, pick)], header), "RETURN_EXCEEDS_WITHDRAWN"
        )
        self.assertEqual(self.balance(self.shelf), 10)

    def test_a_pick_that_removed_nothing_is_not_a_link_and_the_overdraw_has_its_own_cap(self):
        group = self.stock(5)
        draft = self.wdraft([self.wline(5, [self.pick(group, 5)])])
        self.post("WITHDRAWAL", [self.line(self.shelf, 5)])
        self.submit(draft)
        (line,) = self.lines_of(draft)
        pick = line.picks.get()
        self.assertEqual((pick.removed, line.overdrawn), (0, 5))
        header = self.linked(draft)
        self.assertEqual(
            self.refused_return([self.rline(1, line, pick)], header), "RETURN_LINK_MISMATCH"
        )
        # Without a pick a line returns its overdrawn part, in any lot the item allows.
        self.give_back([self.rline(4, line, lot="ANY")], header)
        self.assertEqual(
            self.refused_return([self.rline(2, line)], header), "RETURN_EXCEEDS_WITHDRAWN"
        )
        self.give_back([self.rline(1, line)], header)
        self.assertEqual(
            self.refused_return([self.rline(1, line)], header), "RETURN_EXCEEDS_WITHDRAWN"
        )

    def test_a_line_returns_its_picks_and_its_overdraw_separately(self):
        withdrawal_id, line, pick = self.withdrawn(5, stock=3)
        self.assertEqual((pick.removed, line.overdrawn), (3, 2))
        proposed = returns.proposed_lines(self.lines_of(withdrawal_id))
        self.assertEqual(
            [(found["pick"], found["quantity"]) for found in proposed], [(pick, 3), (None, 2)]
        )
        header = self.linked(withdrawal_id)
        # Two lines of one return count against the same cap.
        self.assertEqual(
            self.refused_return(
                [self.rline(2, line, lot="A"), self.rline(1, line, lot="B")], header
            ),
            "RETURN_EXCEEDS_WITHDRAWN",
        )
        self.give_back([self.rline(3, line, pick), self.rline(2, line, lot="")], header)
        self.assertEqual(returns.proposed_lines(self.lines_of(withdrawal_id)), [])

    def test_a_line_that_was_not_overdrawn_takes_no_return_without_a_pick(self):
        withdrawal_id, line, _pick = self.withdrawn(4, stock=10)
        self.assertEqual(
            self.refused_return([self.rline(1, line)], self.linked(withdrawal_id)),
            "RETURN_EXCEEDS_WITHDRAWN",
        )

    def test_only_a_posted_withdrawal_the_user_may_see_is_linked(self):
        group = self.stock(10)
        draft = self.wdraft([self.wline(1, [self.pick(group, 1)])])
        (draft_line,) = self.lines_of(draft)
        self.assertEqual(
            self.refused_return([self.rline(1, draft_line)], self.linked(draft)),
            "WITHDRAWAL_NOT_POSTED",
        )
        self.invoke(withdrawals.discard_withdrawal, withdrawal_id=draft, revision=1)
        self.assertEqual(
            self.refused_return([self.rline(1, draft_line)], self.linked(draft)),
            "WITHDRAWAL_NOT_POSTED",
        )
        self.assertEqual(
            self.refused_return([self.rline(1, draft_line)], self.linked(str(uuid4()))),
            "WITHDRAWAL_NOT_FOUND",
        )
        withdrawal_id, line, pick = self.withdrawn(2, location_id=self.cabinet)
        # IAZ-5: a withdrawal at a location the user cannot view stock at is not found.
        self.allow("manage_stock", self.shelf)
        self.assertEqual(
            self.refusal(
                returns.post_return,
                self.supervisor,
                header=self.linked(withdrawal_id),
                lines=[self.rline(1, line)],
            ),
            "WITHDRAWAL_NOT_FOUND",
        )
        header = self.linked(withdrawal_id)
        self.assertEqual(self.refused_return([self.rline(1)], header), "RETURN_LINK_REQUIRED")
        self.assertEqual(
            self.refused_return([self.rline(1, draft_line)], header), "WITHDRAWAL_LINE_NOT_FOUND"
        )
        self.assertEqual(self.refused_return([self.rline(1, line)]), "RETURN_LINK_MISMATCH")
        self.assertFalse(InventoryReturn.objects.exists())

    def test_a_line_names_its_withdrawal_lines_item(self):
        withdrawal_id, line, pick = self.withdrawn(4, stock=10)
        other = self.create_item(internal_id="GLV-2", name="Synthetic large glove")
        self.assertEqual(
            self.refused_return(
                [self.rline(1, line, pick, item_id=other)], self.linked(withdrawal_id)
            ),
            "RETURN_LINK_MISMATCH",
        )

    def test_sources_are_the_withdrawal_destination_kinds(self):
        cases = (
            ({"source": "NOWHERE"}, "INVALID_SOURCE"),
            ({"source": "OTHER"}, "SOURCE_EXPLANATION_REQUIRED"),
            ({"source": "CUSTOM"}, "DESTINATION_REQUIRED"),
            ({"source": "TRAINING", "source_text": "x"}, "INVALID_SOURCE_TEXT"),
            ({"source": "TRAINING", "cost": "1"}, "INVALID_RETURN"),
            ({"source": "CUSTOM", "custom_destination_id": str(uuid4())}, "DESTINATION_NOT_FOUND"),
        )
        for header, reason in cases:
            with self.subTest(header=header):
                self.assertEqual(self.refused_return([self.rline(1)], header), reason)
        for source in ("DONATION", "STATION", "EVENT", "TRAINING"):
            with self.subTest(source=source):
                self.give_back([self.rline(1)], {"source": source})
        self.give_back([self.rline(1)], {"source": "OTHER", "source_text": "Synthetic drill"})
        self.assertEqual(InventoryReturn.objects.filter(source="DONATION").count(), 1)

    def test_an_inactive_destination_is_accepted_only_as_its_withdrawals_own(self):
        destination_id = self.invoke(withdrawals.create_destination, name="Synthetic fair").body[
            "destination_id"
        ]
        source = {"source": "CUSTOM", "custom_destination_id": destination_id}
        withdrawal_id, line, pick = self.withdrawn(
            2, stock=4, header={"destination": "CUSTOM", "custom_destination_id": destination_id}
        )
        self.invoke(
            withdrawals.update_destination,
            destination_id=destination_id,
            revision=1,
            name="Synthetic fair",
            active=False,
            sort_order=0,
        )
        self.assertEqual(self.refused_return([self.rline(1)], source), "DESTINATION_INACTIVE")
        self.give_back([self.rline(1, line, pick)], {**source, "withdrawal_id": withdrawal_id})

    def test_an_inactive_ambulance_is_accepted_only_as_its_withdrawals_own(self):
        vehicle = self.vehicles[0]
        source = {"source": "AMBULANCE", "vehicle_id": str(vehicle.pk)}
        with test_agency_modules({INVENTORY, VEHICLE_CHECKS}, agency_id=self.org.pk):
            withdrawal_id, line, pick = self.withdrawn(
                2, stock=4, header={"destination": "AMBULANCE", "vehicle_id": str(vehicle.pk)}
            )
            vehicle.active = False
            vehicle.save(update_fields=["active"])
            self.assertEqual(self.refused_return([self.rline(1)], source), "VEHICLE_INACTIVE")
            self.give_back([self.rline(1, line, pick)], {**source, "withdrawal_id": withdrawal_id})

    def test_returning_needs_manage_stock_at_every_line_location(self):
        self.allow("withdraw", self.shelf)
        self.allow("view_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.give_back([self.rline(1)], actor=self.supervisor)
        self.allow("manage_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.give_back(
                [self.rline(1), self.rline(1, location_id=self.cabinet)], actor=self.supervisor
            )
        self.give_back([self.rline(1)], actor=self.supervisor)
        self.assertEqual(InventoryReturn.objects.count(), 1)

    def test_property_and_costs_do_not_come_back_as_returned_stock(self):
        radio = self.create_item(
            internal_id="RAD-1", name="Synthetic radio", tracking_mode="RETURNABLE", **NO_POLICIES
        )
        self.assertEqual(
            self.refused_return([self.rline(1, item_id=radio, lot="", expiry=None)]),
            "PROPERTY_RETURN_REQUIRED",
        )
        self.assertEqual(self.refused_return([self.rline(1, unit_cost="2.00")]), "INVALID_LINE")
        self.assertEqual(self.refused_return([]), "RETURN_HAS_NO_LINES")
        self.assertEqual(self.refused_return([self.rline(0)]), "INVALID_QUANTITY")
        self.assertFalse(InventoryReturn.objects.exists())

    def test_replaying_an_operation_id_returns_the_original_result(self):
        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            first = returns.post_return(header=TRAINING, lines=[self.rline(2)], **context)
            again = returns.post_return(header=TRAINING, lines=[self.rline(2)], **context)
        self.assertEqual(first.body, again.body)
        self.assertEqual(self.balance(self.shelf), 2)
        self.assertEqual(InventoryReturn.objects.count(), 1)

    def race(self, header, line):
        """Two users return the same quantity at once; returns the refusal codes (None = posted)."""
        self.grant(self.supervisor, "ADMINISTRATOR")

        def give(actor):
            try:
                self.give_back([line], header, actor)
                return None
            except CommandRefused as refused:
                return refused.reason_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return sorted(pool.map(give, (self.admin, self.supervisor)), key=str)

    def test_concurrent_returns_of_one_pick_never_exceed_what_it_removed(self):
        withdrawal_id, line, pick = self.withdrawn(4, stock=10)
        outcomes = self.race(self.linked(withdrawal_id), self.rline(3, line, pick))
        self.assertEqual(outcomes, [None, "RETURN_EXCEEDS_WITHDRAWN"])
        self.assertEqual(InventoryReturnLine.objects.filter(withdrawal_pick=pick).count(), 1)
        self.assertEqual(self.balance(self.shelf), 9)

    def test_concurrent_returns_of_one_overdraw_never_exceed_it(self):
        withdrawal_id, line, _pick = self.withdrawn(6, stock=2)
        outcomes = self.race(self.linked(withdrawal_id), self.rline(3, line))
        self.assertEqual(outcomes, [None, "RETURN_EXCEEDS_WITHDRAWN"])
        self.assertEqual(InventoryReturnLine.objects.filter(withdrawal_line=line).count(), 1)

    def test_another_agencys_item_or_location_is_not_found(self):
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
            self.refused_return([self.rline(1, item_id=str(foreign.pk))]),
            "CATALOG_ITEM_NOT_FOUND",
        )
        self.assertEqual(
            self.refused_return([self.rline(1, location_id=str(uuid4()))]), "LOCATION_NOT_FOUND"
        )
        self.assertFalse(InventoryReturn.objects.exists())


class ReturnDatabaseTests(ReturnCase):
    def assertRefused(self, sql, params=()):
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    def test_returns_their_lines_and_history_are_never_changed(self):
        body = self.give_back([self.rline(2)])
        return_id = body["return_id"]
        for sql in (
            "UPDATE inventory_return SET notes='x' WHERE id=%s",
            "DELETE FROM inventory_return WHERE id=%s",
            "UPDATE inventory_return_line SET quantity=1 WHERE inventory_return_id=%s",
            "DELETE FROM inventory_return_line WHERE inventory_return_id=%s",
            "UPDATE inventory_return_event SET sequence=2 WHERE inventory_return_id=%s",
            "DELETE FROM inventory_return_event WHERE inventory_return_id=%s",
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, [return_id])

    def test_rows_are_written_only_by_the_posting_command(self):
        body = self.give_back([self.rline(2)])
        row = InventoryReturn.objects.get(pk=body["return_id"])
        copy = InventoryReturn.objects.get(pk=row.pk)
        copy.pk = new_id()
        with self.assertRaises(DatabaseError), transaction.atomic():
            copy.save(force_insert=True)
        event = InventoryReturnEvent.objects.get(inventory_return=row)
        event.pk = new_id()
        event.sequence = 2
        with self.assertRaises(DatabaseError), transaction.atomic():
            event.save(force_insert=True)
        # A RETURN transaction attributed to a return command must be the one it names.
        posted = LedgerTransaction.objects.get(pk=body["transaction_id"])
        transaction_id = new_id()
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.direct_line(transaction_id, 1, 1, posted)
            self.direct_transaction(transaction_id, "RETURN", 1, posted)

    def unchecked(self):
        """The service's link checks skipped, so the database's own rules decide."""
        return mock.patch("cya.inventory.returns._check_links")

    def test_the_database_holds_a_pick_to_what_it_removed_and_to_its_stock_group(self):
        withdrawal_id, line, pick = self.withdrawn(4, stock=10)
        header = self.linked(withdrawal_id)
        with self.unchecked():
            # Another lot or expiry than the pick's group, within its cap.
            for extra in ({"lot": "L2"}, {"lot": "l1"}, {"expiry": OTHER_DATE}):
                with self.subTest(extra=extra), self.assertRaises(DatabaseError):
                    self.give_back([self.rline(1, line, pick, **extra)], header)
        self.give_back([self.rline(4, line, pick)], header)
        with self.unchecked(), self.assertRaises(DatabaseError):
            # Over the pick's cap.
            self.give_back([self.rline(1, line, pick)], header)
        self.assertEqual(InventoryReturnLine.objects.count(), 1)
        self.assertEqual(self.balance(self.shelf), 10)

    def test_the_database_holds_a_line_without_a_pick_to_its_overdraw(self):
        withdrawal_id, line, _pick = self.withdrawn(4, stock=10)
        with self.unchecked(), self.assertRaises(DatabaseError):
            self.give_back([self.rline(1, line)], self.linked(withdrawal_id))
        # A fresh group at the cabinet, emptied before posting, so its pick removes nothing.
        group = self.stock(5, self.cabinet)
        draft = self.wdraft([self.wline(5, [self.pick(group, 5)], self.cabinet)])
        self.post("WITHDRAWAL", [self.line(self.cabinet, 5)])
        self.submit(draft)
        (overdrawn,) = self.lines_of(draft)
        self.assertEqual((overdrawn.picks.get().removed, overdrawn.overdrawn), (0, 5))
        with self.unchecked(), self.assertRaises(DatabaseError):
            # A pick that removed nothing cannot be returned against.
            self.give_back([self.rline(1, overdrawn, overdrawn.picks.get())], self.linked(draft))
        with self.unchecked():
            self.give_back([self.rline(5, overdrawn)], self.linked(draft))
            with self.assertRaises(DatabaseError):
                self.give_back([self.rline(1, overdrawn)], self.linked(draft))
        self.assertEqual(InventoryReturnLine.objects.count(), 1)


class ReturnReverseGuardTests(ReturnCase):
    def test_the_rules_migration_refuses_to_reverse_while_return_history_exists(self):
        rules = importlib.import_module("cya.inventory.migrations.0036_return_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_return_rows(live_apps, editor)
        self.give_back([self.rline(1)])
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_return_rows(live_apps, editor)


class ReturnPageTests(ReturnCase):
    def call(self, view, user, method="get", data=None, **kwargs):
        factory = RequestFactory()
        path = "/inventory/returns/"
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_the_list_and_a_return_show_only_what_the_user_may_see(self):
        self.assertEqual(self.call(return_list, self.supervisor).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_RETURNS", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertEqual(self.call(return_new, self.supervisor).status_code, 403)
        return_id = self.give_back([self.rline(2)])["return_id"]
        with self.assertRaises(Http404):
            self.call(return_detail, self.supervisor, return_id=return_id)
        self.allow("view_stock", self.cabinet)
        self.assertNotContains(
            self.call(return_list, self.supervisor), f"/inventory/returns/{return_id}/"
        )
        self.allow("view_stock", self.shelf)
        self.assertContains(
            self.call(return_list, self.supervisor), f"/inventory/returns/{return_id}/"
        )
        page = self.call(return_detail, self.supervisor, return_id=return_id)
        self.assertContains(page, "L1")
        with self.assertRaises(Http404):
            self.call(return_detail, self.supervisor, return_id=str(uuid4()))

    def test_a_return_is_posted_from_the_form(self):
        self.assertEqual(self.call(return_new, self.admin).status_code, 200)
        data = {
            "source": "DONATION",
            "row_count": "1",
            "line-0-target": self.item_id,
            "line-0-quantity": "3",
            "line-0-location": self.shelf,
            "line-0-lot": "L1",
            "line-0-expiry": LATER,
            "action": "post",
        }
        response = self.call(return_new, self.admin, "post", data)
        self.assertEqual(response.status_code, 302)
        row = InventoryReturn.objects.get()
        self.assertIn(f"/inventory/returns/{row.pk}/", response["Location"])
        self.assertEqual((row.source, self.balance(self.shelf)), ("DONATION", 3))

    def test_a_withdrawal_proposes_its_picks_and_its_overdraw(self):
        withdrawal_id, line, pick = self.withdrawn(5, stock=3)
        page = self.call(return_new, self.admin, data={"withdrawal": withdrawal_id})
        self.assertContains(page, str(pick.pk))
        self.assertContains(page, "taken beyond the recorded stock")
        data = {
            "source": "TRAINING",
            "withdrawal_id": withdrawal_id,
            "row_count": "2",
            "line-0-target": self.item_id,
            "line-0-quantity": "2",
            "line-0-location": self.shelf,
            "line-0-lot": "L1",
            "line-0-expiry": LATER,
            "line-0-wline": str(line.pk),
            "line-0-wpick": str(pick.pk),
            "line-1-target": self.item_id,
            "line-1-quantity": "0",
            "line-1-location": self.shelf,
            "line-1-wline": str(line.pk),
            "action": "post",
        }
        self.assertEqual(self.call(return_new, self.admin, "post", data).status_code, 302)
        (returned,) = InventoryReturnLine.objects.all()
        self.assertEqual((returned.withdrawal_pick_id, returned.base_quantity), (pick.pk, 2))
        with self.assertRaises(Http404):
            self.call(return_new, self.admin, data={"withdrawal": str(uuid4())})

    def test_a_return_shows_and_links_only_the_withdrawal_lines_the_user_may_see(self):
        # IAZ-5: a line at a location without view stock, with its picks and overdraw, is absent
        # from the form and cannot be linked; the withdrawal itself is seen through the other line.
        splint = self.create_item(internal_id="SPL-1", name="Synthetic hidden splint")
        shelf_group = self.stock(4)
        self.post(
            "RECEIPT",
            [self.line(self.cabinet, 2, item_id=splint, lot="HIDDENLOT")],
        )
        hidden_group = StockBalance.objects.get(item_id=splint, location_id=self.cabinet)
        withdrawal_id = self.wdraft(
            [
                self.wline(2, [self.pick(shelf_group, 2)]),
                self.wline(3, [self.pick(hidden_group, 2)], self.cabinet, item_id=splint),
            ]
        )
        self.submit(withdrawal_id)
        visible, hidden = self.lines_of(withdrawal_id)
        visible_pick, hidden_pick = visible.picks.get(), hidden.picks.get()
        self.assertEqual(hidden.overdrawn, 1)
        self.allow("view_stock", self.shelf)
        self.allow("manage_stock", self.shelf)

        page = self.call(return_new, self.supervisor, data={"withdrawal": withdrawal_id})
        self.assertContains(page, str(visible_pick.pk))
        for secret in (str(hidden.pk), str(hidden_pick.pk), "HIDDENLOT", "Synthetic cabinet"):
            with self.subTest(secret=secret):
                self.assertNotContains(page, secret)
        # Only the visible line's pick is proposed; the hidden line's overdraw is not.
        self.assertNotContains(page, "taken beyond the recorded stock")

        header = self.linked(withdrawal_id)
        for link in ({"pick": None}, {"pick": hidden_pick}):
            with self.subTest(link=link):
                self.assertEqual(
                    self.refusal(
                        returns.post_return,
                        self.supervisor,
                        header=header,
                        lines=[
                            self.rline(1, hidden, link["pick"], item_id=splint, lot="HIDDENLOT")
                        ],
                    ),
                    "WITHDRAWAL_LINE_NOT_FOUND",
                )
        self.give_back([self.rline(1, visible, visible_pick)], header, actor=self.supervisor)
        self.assertEqual(InventoryReturnLine.objects.get().withdrawal_line_id, visible.pk)

    def test_an_unknown_action_changes_nothing(self):
        data = {
            "source": "TRAINING",
            "row_count": "1",
            "line-0-target": self.item_id,
            "line-0-quantity": "1",
            "line-0-location": self.shelf,
            "line-0-expiry": LATER,
            "action": "explode",
        }
        self.assertEqual(self.call(return_new, self.admin, "post", data).status_code, 400)
        self.assertFalse(InventoryReturn.objects.exists())

    def test_the_withdrawal_page_links_its_returns(self):
        withdrawal_id, line, pick = self.withdrawn(4, stock=10)
        return_id = self.give_back([self.rline(1, line, pick)], self.linked(withdrawal_id))[
            "return_id"
        ]
        factory = RequestFactory()
        request = factory.get(f"/inventory/withdrawals/{withdrawal_id}/")
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            page = withdrawal_detail(request, withdrawal_id=withdrawal_id)
        self.assertContains(page, f"/inventory/returns/{return_id}/")
        self.assertContains(page, f"/inventory/returns/new/?withdrawal={withdrawal_id}")
