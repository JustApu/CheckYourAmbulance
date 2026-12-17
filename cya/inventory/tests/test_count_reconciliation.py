"""Count reconciliation, adjustments and recounts (SPEC 10.10 CNT-4, DSC-1, 10.7 LED-1, CST-1,
CST-2, MOV-12, IAZ-1, IAZ-5, AC-51 (3); issue #599)."""

import datetime
import importlib
from unittest import mock
from uuid import uuid4

from django.db import connection
from django.test import RequestFactory
from django.utils import timezone

from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import corrections, costs, counts, holds, reconciliation
from cya.inventory.commands import create_location
from cya.inventory.count_views import count_detail, count_list
from cya.inventory.models import (
    InventoryCount,
    InventoryCountEvent,
    InventoryCountLine,
    InventoryCountLineResult,
    InventoryCountReconciliation,
    InventoryDiscrepancy,
    InventoryDiscrepancyEvent,
    LedgerLine,
    LedgerTransaction,
)
from cya.inventory.receiving import Access
from cya.inventory.tests.test_counts import CountCase
from cya.inventory.transaction_views import transaction_detail
from cya.routing.modules import INVENTORY, test_agency_modules

WHY = "Synthetic count review"


class ReconciliationCase(CountCase):
    def spot(self, quantity, actor=None, **extra):
        return self.invoke(counts.spot_count, actor, line=self.identity(quantity, **extra)).body

    def revision(self, count_id):
        return InventoryCount.objects.get(pk=count_id).revision

    def reconcile(self, count_id, actor=None):
        return self.invoke(
            reconciliation.reconcile_count,
            actor,
            count_id=count_id,
            revision=self.revision(count_id),
        ).body

    def reconcile_refused(self, count_id, actor=None):
        return self.refusal(
            reconciliation.reconcile_count,
            actor,
            count_id=count_id,
            revision=self.revision(count_id),
        )

    def _line_kwargs(self, count_id, line_id, reason):
        return {
            "count_id": count_id,
            "line_id": line_id,
            "revision": self.revision(count_id),
            "reason": reason,
        }

    def adjust(self, count_id, line_id, actor=None, reason=WHY):
        kwargs = self._line_kwargs(count_id, line_id, reason)
        return self.invoke(reconciliation.adjust_line, actor, **kwargs).body

    def adjust_refused(self, count_id, line_id, actor=None, reason=WHY):
        kwargs = self._line_kwargs(count_id, line_id, reason)
        return self.refusal(reconciliation.adjust_line, actor, **kwargs)

    def recount(self, count_id, line_id, actor=None, reason=WHY):
        kwargs = self._line_kwargs(count_id, line_id, reason)
        return self.invoke(reconciliation.request_recount, actor, **kwargs).body

    def result(self, count_id, line_id):
        return reconciliation.latest_results(count_id)[str(line_id)]

    def reviewed(self, count_id, user=None):
        row = InventoryCount.objects.get(pk=count_id)
        lines = list(InventoryCountLine.objects.filter(count=row))
        return reconciliation.review(Access(user or self.admin), row, lines)

    def counted_session(self, entries, actor=None):
        """Open a session over the shelf, record ``entries`` and finish it."""
        count_id = self.open(actor)["count_id"]
        self.record(count_id, entries, actor)
        self.finish(count_id, actor)
        return count_id


class ExpectedQuantityTests(ReconciliationCase):
    def test_a_line_reconciles_against_the_ledger_when_it_was_counted(self):
        # AC-51 (3): a line counted, then a withdrawal; the expected quantity is the balance when
        # the line was counted, finishing changes no balance, and the adjustment names its line.
        self.stock(10)
        spot = self.spot(7)
        self.post("WITHDRAWAL", [self.line(self.shelf, 2)])
        self.assertEqual(self.balance(self.shelf), 8)
        body = self.reconcile(spot["count_id"])
        self.assertEqual(body["run_number"], 1)
        result = self.result(spot["count_id"], spot["line_id"])
        self.assertEqual((result.expected_quantity, result.difference), (10, -3))
        discrepancy = result.discrepancy
        self.assertEqual(
            (discrepancy.kind, discrepancy.quantity, discrepancy.status),
            ("COUNT_DIFFERENCE", 3, "OPEN"),
        )
        self.assertEqual(str(discrepancy.source_count_line_id), spot["line_id"])
        self.assertIsNone(discrepancy.source_transaction_id)
        self.assertEqual(self.balance(self.shelf), 8)
        adjusted = self.adjust(spot["count_id"], spot["line_id"])
        transaction = LedgerTransaction.objects.get(pk=adjusted["transaction_id"])
        self.assertEqual(transaction.transaction_type, "COUNT_ADJUSTMENT")
        self.assertEqual(str(transaction.count_line_id), spot["line_id"])
        self.assertEqual(transaction.effective_at, transaction.recorded_at)
        self.assertEqual(transaction.reason, WHY)
        (line,) = LedgerLine.objects.filter(ledger_transaction_id=transaction.pk)
        self.assertEqual(line.base_quantity, -3)
        self.assertEqual(self.balance(self.shelf), 5)
        # DSC-1: the adjustment is linked; the status stays for people to decide.
        discrepancy.refresh_from_db()
        self.assertEqual(discrepancy.status, "OPEN")
        self.assertTrue(
            InventoryDiscrepancyEvent.objects.filter(
                discrepancy=discrepancy,
                event_type="CORRECTION_LINKED",
                correction_transaction=transaction,
            ).exists()
        )
        events = list(
            InventoryCountEvent.objects.filter(count_id=spot["count_id"]).order_by("sequence")
        )
        self.assertEqual(
            [event.event_type for event in events], ["FINISHED", "RECONCILED", "ADJUSTED"]
        )
        self.assertEqual(events[1].snapshot["results"][0]["expected_quantity"], 10)
        self.assertEqual(events[2].snapshot["line_id"], spot["line_id"])
        self.assertTrue(
            AuditEvent.objects.filter(
                target_type="INVENTORY_COUNT", target_id=spot["count_id"], outcome="SUCCEEDED"
            ).exists()
        )

    def test_each_finding_reconciles_and_a_group_that_never_existed_expects_zero(self):
        self.stock(5)
        self.stock(4, lot="L2")
        count_id = self.open()["count_id"]
        first, second = self.worklist(count_id)
        self.record(
            count_id,
            [
                {"group_id": str(first.pk), "quantity": 4},
                {"group_id": str(second.pk), "not_found": True},
                self.identity(2, lot="NEW"),
            ],
        )
        self.finish(count_id)
        self.reconcile(count_id)
        by_finding = {
            line.finding: self.result(count_id, line.pk) for line in self.lines_of(count_id)
        }
        expected = {
            finding: (result.expected_quantity, result.difference)
            for finding, result in by_finding.items()
        }
        self.assertEqual(expected, {"COUNTED": (5, -1), "NOT_FOUND": (4, -4), "UNEXPECTED": (0, 2)})
        # Lot and expiry are part of the identity: the unexpected lot is a group of its own.
        unexpected = next(line for line in self.lines_of(count_id) if line.finding == "UNEXPECTED")
        self.adjust(count_id, str(unexpected.pk))
        self.assertEqual(self.balance(self.shelf, lot="NEW"), 2)
        self.assertEqual(self.balance(self.shelf), 5)

    def test_a_backdated_change_needs_review_and_reconciling_again_opens_a_new_difference(self):
        self.stock(10)
        spot = self.spot(8)
        self.reconcile(spot["count_id"])
        first = self.result(spot["count_id"], spot["line_id"]).discrepancy
        line = InventoryCountLine.objects.get(pk=spot["line_id"])
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 1)],
            effective_at=line.counted_at - datetime.timedelta(seconds=1),
            reason="Synthetic paper receipt entered late",
        )
        review = self.reviewed(spot["count_id"])[spot["line_id"]]
        self.assertTrue(review.needs_review)
        self.assertEqual(review.expected_now, 11)
        self.assertFalse(review.adjustable)
        self.assertEqual(
            self.adjust_refused(spot["count_id"], spot["line_id"]), "RECONCILIATION_STALE"
        )
        self.assertEqual(self.reconcile(spot["count_id"])["run_number"], 2)
        result = self.result(spot["count_id"], spot["line_id"])
        self.assertEqual((result.expected_quantity, result.difference), (11, -3))
        self.assertNotEqual(result.discrepancy_id, first.pk)
        first.refresh_from_db()
        self.assertEqual(first.status, "OPEN")
        # Reconciling again with the same difference keeps its open discrepancy.
        self.reconcile(spot["count_id"])
        self.assertEqual(
            self.result(spot["count_id"], spot["line_id"]).discrepancy_id, result.discrepancy_id
        )
        self.assertEqual(
            InventoryDiscrepancy.objects.filter(source_count_line_id=spot["line_id"]).count(), 2
        )
        self.assertFalse(self.reviewed(spot["count_id"])[spot["line_id"]].needs_review)

    def test_only_a_finished_count_is_reconciled_and_the_revision_is_checked(self):
        self.stock(5)
        count_id = self.open()["count_id"]
        self.assertEqual(self.reconcile_refused(count_id), "COUNT_NOT_FINISHED")
        group = self.worklist(count_id)[0]
        self.record(count_id, [{"group_id": str(group.pk), "quantity": 5}])
        self.finish(count_id)
        stale = self.revision(count_id)
        self.reconcile(count_id)
        refused = self.refusal(reconciliation.reconcile_count, count_id=count_id, revision=stale)
        self.assertEqual(refused, "STALE_REVISION")
        (line,) = self.lines_of(count_id)
        result = self.result(count_id, line.pk)
        self.assertEqual((result.difference, result.discrepancy_id), (0, None))
        self.assertEqual(self.adjust_refused(count_id, str(line.pk)), "NO_DIFFERENCE")


class AdjustmentTests(ReconciliationCase):
    def test_adjusting_needs_adjust_and_view_stock_at_the_line_and_a_reconciled_line(self):
        self.stock(10)
        spot = self.spot(6)
        self.assertEqual(self.adjust_refused(spot["count_id"], spot["line_id"]), "NOT_RECONCILED")
        self.allow("view_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.reconcile(spot["count_id"], self.supervisor)
        self.reconcile(spot["count_id"])
        with self.assertRaises(CommandDenied):
            self.adjust(spot["count_id"], spot["line_id"], self.supervisor)
        self.assertEqual(
            self.adjust_refused(spot["count_id"], spot["line_id"], reason=" "),
            "ADJUSTMENT_REASON_REQUIRED",
        )
        self.allow("adjust", self.shelf)
        self.adjust(spot["count_id"], spot["line_id"], self.supervisor)
        self.assertEqual(self.balance(self.shelf), 6)
        self.assertEqual(
            self.adjust_refused(spot["count_id"], spot["line_id"]), "LINE_ALREADY_ADJUSTED"
        )
        # A count adjustment is never posted directly, nor corrected.
        self.assertEqual(
            self.refused("COUNT_ADJUSTMENT", [self.line(self.shelf, 1)]),
            "INVALID_TRANSACTION_TYPE",
        )
        adjustment = LedgerTransaction.objects.get(count_line_id=spot["line_id"])
        (adjusted_line,) = LedgerLine.objects.filter(ledger_transaction_id=adjustment.pk)
        # A well-formed correction, so the refusal is the type's (shape is checked first).
        refused = self.refusal(
            corrections.correct_transaction,
            transaction_id=str(adjustment.pk),
            revision=0,
            reversals=[{"line_id": str(adjusted_line.pk), "quantity": 1}],
            reason=WHY,
        )
        self.assertEqual(refused, "NOT_CORRECTABLE")
        # Reconciling an adjusted line again opens no new discrepancy.
        self.reconcile(spot["count_id"])
        self.assertEqual(
            InventoryDiscrepancy.objects.filter(source_count_line_id=spot["line_id"]).count(), 1
        )

    def test_an_adjustment_never_goes_below_zero_or_takes_held_stock(self):
        self.stock(5)
        spot = self.spot(1)
        self.post("WITHDRAWAL", [self.line(self.shelf, 3)])
        self.reconcile(spot["count_id"])
        self.assertEqual(
            self.adjust_refused(spot["count_id"], spot["line_id"]), "WOULD_GO_NEGATIVE"
        )
        self.stock(6, lot="L2")
        held = self.spot(2, lot="L2")
        self.invoke(
            holds.place_hold,
            target_kind="QUANTITY",
            scope="LOCATION",
            location_id=self.shelf,
            item_id=self.item_id,
            lot="L2",
            expiry=self.identity(0)["expiry"],
            quantity=4,
            reason="Synthetic hold",
        )
        self.reconcile(held["count_id"])
        self.assertEqual(self.adjust_refused(held["count_id"], held["line_id"]), "STOCK_HELD")

    def test_only_the_latest_count_of_a_group_is_adjusted_and_never_twice(self):
        self.stock(10)
        earlier = self.spot(7)
        later = self.spot(9)
        self.reconcile(earlier["count_id"])
        self.reconcile(later["count_id"])
        self.assertEqual(
            self.adjust_refused(earlier["count_id"], earlier["line_id"]),
            "SUPERSEDED_BY_LATER_COUNT",
        )
        self.assertFalse(self.reviewed(earlier["count_id"])[earlier["line_id"]].adjustable)
        self.adjust(later["count_id"], later["line_id"])
        self.assertEqual(self.balance(self.shelf), 9)

    def test_a_group_adjusted_after_a_line_was_counted_is_recounted_instead(self):
        self.stock(10)
        first = self.spot(8)
        # A session line counted after the spot count, still open while the spot is adjusted.
        count_id = self.open()["count_id"]
        group = self.worklist(count_id)[0]
        self.record(count_id, [{"group_id": str(group.pk), "quantity": 7}])
        self.reconcile(first["count_id"])
        self.adjust(first["count_id"], first["line_id"])
        self.finish(count_id)
        self.reconcile(count_id)
        (line,) = self.lines_of(count_id)
        self.assertEqual(self.adjust_refused(count_id, str(line.pk)), "ADJUSTED_SINCE_COUNTED")
        # The page offers no adjustment it would refuse, but still offers the recount.
        reviewed = self.reviewed(count_id)[str(line.pk)]
        self.assertFalse(reviewed.adjustable)
        self.assertTrue(reviewed.recountable)

    def test_a_positive_adjustment_is_of_unknown_cost_and_a_negative_one_takes_oldest_first(self):
        self.post("RECEIPT", [self.line(self.shelf, 10, unit_cost="2.00")])
        over = self.spot(12)
        self.reconcile(over["count_id"])
        self.adjust(over["count_id"], over["line_id"])
        balance = self.group()
        entries = costs.held(balance)
        self.assertEqual(
            [(entry.layer is None, entry.quantity) for entry in entries], [(False, 10), (True, 2)]
        )
        short = self.spot(7)
        self.reconcile(short["count_id"])
        self.adjust(short["count_id"], short["line_id"])
        entries = costs.held(balance)
        # The shortage takes the oldest stock first: five of the costed receipt.
        self.assertEqual(
            [(entry.layer is None, entry.quantity) for entry in entries], [(False, 5), (True, 2)]
        )


class RecountAndConflictTests(ReconciliationCase):
    def test_a_recount_request_is_satisfied_by_a_later_count_of_the_group(self):
        self.stock(10)
        spot = self.spot(7)
        self.reconcile(spot["count_id"])
        self.recount(spot["count_id"], spot["line_id"])
        refused = self.refusal(
            reconciliation.request_recount,
            **self._line_kwargs(spot["count_id"], spot["line_id"], WHY),
        )
        self.assertEqual(refused, "RECOUNT_ALREADY_REQUESTED")
        review = self.reviewed(spot["count_id"])[spot["line_id"]]
        self.assertEqual((review.recount.reason, review.recount_done), (WHY, False))
        rows, _more = reconciliation.filtered_counts(self.admin, "recount")
        self.assertEqual([str(row.pk) for row in rows], [spot["count_id"]])
        self.spot(10)
        self.assertTrue(self.reviewed(spot["count_id"])[spot["line_id"]].recount_done)
        self.assertEqual(reconciliation.filtered_counts(self.admin, "recount")[0], [])
        # Event ids are random: the latest is the highest sequence.
        event = (
            InventoryCountEvent.objects.filter(count_id=spot["count_id"])
            .order_by("sequence")
            .last()
        )
        self.assertEqual(
            (event.event_type, event.snapshot["line_id"]), ("RECOUNT_REQUESTED", spot["line_id"])
        )

    def test_two_counts_that_disagree_beyond_the_ledger_are_in_conflict(self):
        self.stock(10)
        first = self.spot(7)
        self.post("WITHDRAWAL", [self.line(self.shelf, 1)])
        agreeing = self.spot(6)
        self.assertFalse(self.reviewed(first["count_id"])[first["line_id"]].conflict)
        self.assertFalse(self.reviewed(agreeing["count_id"])[agreeing["line_id"]].conflict)
        disagreeing = self.spot(9)
        self.assertTrue(self.reviewed(agreeing["count_id"])[agreeing["line_id"]].conflict)
        self.assertTrue(self.reviewed(disagreeing["count_id"])[disagreeing["line_id"]].conflict)

    def test_the_list_filters_counts_awaiting_reconciliation_and_needing_review(self):
        # Received an hour earlier, so the late withdrawal below never takes the shelf negative.
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 10)],
            effective_at=timezone.now() - datetime.timedelta(hours=1),
            reason="Synthetic earlier receipt",
        )
        spot = self.spot(9)
        rows, _more = reconciliation.filtered_counts(self.admin, "unreconciled")
        self.assertEqual([str(row.pk) for row in rows], [spot["count_id"]])
        self.reconcile(spot["count_id"])
        self.assertEqual(reconciliation.filtered_counts(self.admin, "unreconciled")[0], [])
        self.assertEqual(reconciliation.filtered_counts(self.admin, "review")[0], [])
        line = InventoryCountLine.objects.get(pk=spot["line_id"])
        self.post(
            "WITHDRAWAL",
            [self.line(self.shelf, 1)],
            effective_at=line.counted_at - datetime.timedelta(seconds=1),
            reason="Synthetic paper issue entered late",
        )
        rows, _more = reconciliation.filtered_counts(self.admin, "review")
        self.assertEqual([str(row.pk) for row in rows], [spot["count_id"]])


class VisibilityTests(ReconciliationCase):
    def test_lines_the_reviewer_may_not_see_are_never_reconciled_blind(self):
        from cya.inventory.grants import set_inventory_grant

        hidden_bin = self.invoke(
            create_location, name="Synthetic locked bin", parent_id=self.shelf
        ).body["location_id"]
        self.stock(5)
        self.post("RECEIPT", [self.line(hidden_bin, 3)])
        count_id = self.open()["count_id"]
        entries = [{"group_id": str(group.pk), "quantity": 2} for group in self.worklist(count_id)]
        self.record(count_id, entries)
        self.finish(count_id)
        for permission in ("view_stock", "adjust"):
            self.allow(permission, self.shelf)
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="view_stock",
                location_id=hidden_bin,
                effect="DENY",
                **self.context(self.admin),
            )
        self.assertEqual(self.reconcile_refused(count_id, self.supervisor), "LINES_NOT_VISIBLE")
        self.reconcile(count_id)
        shown = self.reviewed(count_id, self.supervisor)
        self.assertEqual({str(item.line.location_id) for item in shown.values()}, {self.shelf})


class ReconciliationDatabaseTests(ReconciliationCase):
    def test_the_database_binds_results_adjustments_and_sources_to_their_commands(self):
        self.stock(10)
        spot = self.spot(7)
        self.reconcile(spot["count_id"])
        reconciliation_row = InventoryCountReconciliation.objects.get(count_id=spot["count_id"])
        result = InventoryCountLineResult.objects.get(reconciliation=reconciliation_row)
        # A result outside its running reconciliation, a run outside its command.
        self.assertRefused(
            "INSERT INTO inventory_count_line_result (id, organization_id, reconciliation_id, "
            "count_id, line_id, expected_quantity, difference) VALUES (%s,%s,%s,%s,%s,10,-3)",
            [
                str(uuid4()),
                str(self.org.pk),
                str(reconciliation_row.pk),
                spot["count_id"],
                spot["line_id"],
            ],
        )
        self.assertRefused(
            "INSERT INTO inventory_count_reconciliation (id, organization_id, count_id, "
            "run_number, command_id, actor_user_id, actor_roles_at_time, "
            "actor_custom_roles_at_time, recorded_at) VALUES (%s,%s,%s,2,%s,%s,'[]','[]',%s)",
            [
                str(uuid4()),
                str(self.org.pk),
                spot["count_id"],
                str(reconciliation_row.command_id),
                str(self.admin.pk),
                reconciliation_row.recorded_at,
            ],
        )
        for sql in (
            "UPDATE inventory_count_line_result SET difference=0 WHERE id=%s",
            "DELETE FROM inventory_count_line_result WHERE id=%s",
        ):
            self.assertRefused(sql, [str(result.pk)])
        # A finished count changes only by its review commands.
        self.assertRefused(
            "UPDATE inventory_count SET revision=revision+1 WHERE id=%s", [spot["count_id"]]
        )
        # A count difference keeps its source, and has only one.
        self.assertRefused(
            "UPDATE inventory_discrepancy SET source_count_line_id=NULL, revision=revision+1 "
            "WHERE id=%s",
            [str(result.discrepancy_id)],
        )
        source = LedgerTransaction.objects.filter(transaction_type="RECEIPT").first()
        self.assertRefused(
            "UPDATE inventory_discrepancy SET source_transaction_id=%s, revision=revision+1 "
            "WHERE id=%s",
            [str(source.pk), str(result.discrepancy_id)],
        )
        # A count adjustment line written outside its command is never sealed.
        self.assertRefused(
            "UPDATE ledger_transaction SET count_line_id=%s WHERE id=%s",
            [spot["line_id"], str(source.pk)],
        )

    def test_the_rules_migration_refuses_to_reverse_while_reconciliation_exists(self):
        rules = importlib.import_module("cya.inventory.migrations.0064_count_reconciliation_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        self.stock(10)
        spot = self.spot(7)
        rules.refuse_reverse_with_reconciliation(live_apps, editor)
        self.reconcile(spot["count_id"])
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_reconciliation(live_apps, editor)
        self.assertTrue(
            CommandReceipt.objects.filter(command_type="INVENTORY_COUNT_RECONCILE").exists()
        )


class ReconciliationPageTests(ReconciliationCase):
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

    def test_a_finished_count_is_reconciled_adjusted_and_listed_from_its_page(self):
        self.stock(10)
        spot = self.spot(7)
        count_id = spot["count_id"]
        page = self.call(count_detail, self.admin, count_id=count_id)
        self.assertContains(page, "Reconciliation")
        self.assertContains(page, "Not reconciled")
        listed = self.call(count_list, self.admin, data={"show": "unreconciled"})
        self.assertContains(listed, f"/inventory/counts/{count_id}/")
        response = self.call(
            count_detail,
            self.admin,
            "post",
            {"action": "reconcile", "revision": self.revision(count_id)},
            count_id=count_id,
        )
        self.assertEqual(response.status_code, 302)
        page = self.call(count_detail, self.admin, count_id=count_id)
        self.assertContains(page, "Reconcile again")
        self.assertContains(page, "Discrepancy: Open")
        self.assertContains(page, "Reconciled")
        response = self.call(
            count_detail,
            self.admin,
            "post",
            {
                "action": "adjust",
                "line_id": spot["line_id"],
                "revision": self.revision(count_id),
                "reason": WHY,
            },
            count_id=count_id,
        )
        self.assertEqual(response.status_code, 302)
        adjustment = LedgerTransaction.objects.get(count_line_id=spot["line_id"])
        page = self.call(transaction_detail, self.admin, transaction_id=str(adjustment.pk))
        self.assertContains(page, "Count adjustment")
        self.assertContains(page, f"/inventory/counts/{count_id}/")
        # An open session is not reviewed; a stale revision is refused with a message.
        session = self.open()["count_id"]
        response = self.call(
            count_detail,
            self.admin,
            "post",
            {"action": "reconcile", "revision": 1},
            count_id=session,
        )
        self.assertEqual(response.status_code, 403)
        response = self.call(
            count_detail,
            self.admin,
            "post",
            {"action": "recount", "line_id": spot["line_id"], "revision": 1, "reason": WHY},
            count_id=count_id,
        )
        self.assertContains(response, "Someone changed this count", status_code=409)

    def test_view_stock_alone_shows_no_review_actions(self):
        self.stock(10)
        spot = self.spot(7)
        self.reconcile(spot["count_id"])
        self.allow("view_stock", self.shelf)
        page = self.call(count_detail, self.supervisor, count_id=spot["count_id"])
        self.assertContains(page, "Reconciliation")
        self.assertNotContains(page, 'value="reconcile"')
        self.assertNotContains(page, 'value="adjust"')
        self.assertNotContains(page, 'value="recount"')
        self.assertNotContains(page, "Reason for adjusting")
