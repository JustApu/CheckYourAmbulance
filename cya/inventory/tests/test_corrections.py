"""Guided ledger corrections (SPEC 10.9 LCR-1 to LCR-4, 10.8 MOV-12, 10.10 DSC-1; issue #596)."""

import datetime
import importlib
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory
from django.utils import timezone

from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.inventory import corrections, holds
from cya.inventory.models import (
    InventoryDiscrepancy,
    LedgerLine,
    LedgerTransaction,
    StockBalance,
    StockHoldEvent,
)
from cya.inventory.tests.test_holds import HoldCase
from cya.inventory.transaction_views import transaction_detail
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.transfers import dispatch_two_stage_transfer

WHY = "Synthetic keying error"


class CorrectionCase(HoldCase):
    def lines(self, transaction_id):
        return list(
            LedgerLine.objects.filter(ledger_transaction_id=transaction_id).order_by("line_number")
        )

    def reversal(self, transaction_id, *quantities):
        """Reversals of the transaction's lines, in line order; None skips a line."""
        return [
            {"line_id": str(line.pk), "quantity": quantity}
            for line, quantity in zip(self.lines(transaction_id), quantities, strict=False)
            if quantity is not None
        ]

    def _correction_kwargs(self, transaction_id, quantities, extra):
        original = LedgerTransaction.objects.get(pk=transaction_id)
        values = {
            "transaction_id": transaction_id,
            "revision": corrections.correction_count(original),
            "reversals": self.reversal(transaction_id, *quantities),
            "reason": WHY,
        }
        values.update(extra)
        return values

    def correct(self, transaction_id, *quantities, actor=None, **extra):
        kwargs = self._correction_kwargs(transaction_id, quantities, extra)
        return self.invoke(corrections.correct_transaction, actor, **kwargs).body

    def correction_refused(self, transaction_id, *quantities, actor=None, **extra):
        kwargs = self._correction_kwargs(transaction_id, quantities, extra)
        return self.refusal(corrections.correct_transaction, actor, **kwargs)

    def quantity_hold(self, quantity, location_id=None):
        return self.place(
            target_kind="QUANTITY",
            scope="LOCATION",
            location_id=location_id or self.shelf,
            quantity=quantity,
        ).body["hold_ids"][0]

    def outstanding(self, hold_id):
        return holds.hold_states([self.hold(hold_id)])[0].outstanding


class CorrectionCommandTests(CorrectionCase):
    def test_a_full_reversal_takes_a_receipt_back_and_keeps_the_original(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        body = self.correct(receipt, 10)
        self.assertEqual(self.balance(self.shelf), 0)
        correction = LedgerTransaction.objects.get(pk=body["correction_id"])
        self.assertEqual(correction.transaction_type, "CORRECTION")
        self.assertEqual(str(correction.corrects_id), receipt)
        original = LedgerTransaction.objects.get(pk=receipt)
        self.assertEqual(correction.effective_at, original.effective_at)
        self.assertEqual(correction.reason, WHY)
        (line,) = self.lines(correction.pk)
        self.assertEqual(line.base_quantity, -10)
        self.assertEqual(line.reverses_line_id, self.lines(receipt)[0].pk)
        # The original is untouched, and the correction is audited against itself.
        self.assertEqual(self.lines(receipt)[0].base_quantity, 10)
        audit = AuditEvent.objects.get(command__command_type=corrections.COMMAND)
        self.assertEqual(
            (audit.target_type, str(audit.target_id)), ("LEDGER_CORRECTION", str(correction.pk))
        )
        self.assertIsNone(body["replacement_id"])

    def test_a_partial_reversal_with_a_replacement_corrects_a_withdrawal(self):
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        withdrawal = self.post("WITHDRAWAL", [self.line(self.shelf, 5)], destination="EVENT")
        body = self.correct(
            withdrawal,
            5,
            replacement={
                "lines": [self.line(self.shelf, 3)],
                "destination": "EVENT",
                "destination_text": "",
            },
        )
        self.assertEqual(self.balance(self.shelf), 7)
        replacement = LedgerTransaction.objects.get(pk=body["replacement_id"])
        self.assertEqual(
            (replacement.transaction_type, str(replacement.corrects_id), replacement.destination),
            ("WITHDRAWAL", withdrawal, "EVENT"),
        )
        self.assertEqual(
            replacement.effective_at, LedgerTransaction.objects.get(pk=withdrawal).effective_at
        )

    def test_an_incoming_replacement_posts_before_its_reversal(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.post("WITHDRAWAL", [self.line(self.shelf, 8)])
        # Taking the 10 back first would leave -8; the replacement of 12 comes in first.
        self.correct(receipt, 10, replacement={"lines": [self.line(self.shelf, 12)]})
        self.assertEqual(self.balance(self.shelf), 4)

    def test_reversals_never_exceed_their_line(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.assertEqual(self.correction_refused(receipt, 11), "EXCEEDS_REMAINING")
        self.correct(receipt, 4)
        self.assertEqual(self.correction_refused(receipt, 7), "EXCEEDS_REMAINING")
        self.correct(receipt, 6)
        self.assertEqual(self.balance(self.shelf), 0)
        self.assertEqual(self.correction_refused(receipt, 1), "EXCEEDS_REMAINING")
        self.assertEqual(
            self.correction_refused(receipt, 1, reason="  "), "CORRECTION_REASON_REQUIRED"
        )
        self.assertEqual(self.correction_refused(receipt, revision=0), "REVERSAL_REQUIRED")

    def test_a_stale_revision_is_refused(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.correct(receipt, 1, revision=0)
        self.assertEqual(self.correction_refused(receipt, 1, revision=0), "STALE_REVISION")

    def test_a_reversal_that_would_go_negative_is_refused_and_can_be_reconciled(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.post("WITHDRAWAL", [self.line(self.shelf, 8)])
        self.assertEqual(self.correction_refused(receipt, 10), "WOULD_GO_NEGATIVE")
        self.assertFalse(LedgerTransaction.objects.filter(transaction_type="CORRECTION").exists())
        self.invoke(
            corrections.record_reversal_impossible,
            transaction_id=receipt,
            line_id=str(self.lines(receipt)[0].pk),
            quantity=8,
            reason="Synthetic stock already used",
        )
        row = InventoryDiscrepancy.objects.get(kind="REVERSAL_IMPOSSIBLE")
        self.assertEqual((row.quantity, str(row.location_id)), (8, self.shelf))
        self.assertIn(receipt, row.summary)
        self.assertEqual(self.balance(self.shelf), 2)

    def test_a_backdated_reversal_checks_every_later_instant(self):
        now = timezone.now()
        why = {"reason": "Synthetic paper record entered late"}
        early = self.post(
            "RECEIPT",
            [self.line(self.shelf, 10)],
            effective_at=now - datetime.timedelta(hours=2),
            **why,
        )
        self.post(
            "WITHDRAWAL",
            [self.line(self.shelf, 6)],
            effective_at=now - datetime.timedelta(hours=1),
            **why,
        )
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        # 14 are there now, but taking 5 of the early receipt back leaves -1 an hour ago.
        self.assertEqual(self.correction_refused(early, 5), "WOULD_GO_NEGATIVE")
        self.correct(early, 4)
        self.assertEqual(self.balance(self.shelf), 10)

    def test_a_transfer_is_taken_back_leg_by_leg_in_pairs(self):
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        transfer = self.post(
            "TRANSFER", [self.line(self.shelf, 4, destination_location_id=self.cabinet)]
        )
        legs = self.lines(transfer)
        source = next(line for line in legs if line.base_quantity < 0)
        destination = next(line for line in legs if line.base_quantity > 0)
        refused = self.refusal(
            corrections.correct_transaction,
            transaction_id=transfer,
            revision=0,
            reversals=[{"line_id": str(source.pk), "quantity": 3}],
            reason=WHY,
        )
        self.assertEqual(refused, "TRANSFER_LEGS_UNPAIRED")
        refused = self.refusal(
            corrections.correct_transaction,
            transaction_id=transfer,
            revision=0,
            reversals=[
                {"line_id": str(source.pk), "quantity": 3},
                {"line_id": str(destination.pk), "quantity": 2},
            ],
            reason=WHY,
        )
        self.assertEqual(refused, "TRANSFER_LEGS_UNPAIRED")
        self.invoke(
            corrections.correct_transaction,
            transaction_id=transfer,
            revision=0,
            reversals=[
                {"line_id": str(source.pk), "quantity": 3},
                {"line_id": str(destination.pk), "quantity": 3},
            ],
            reason=WHY,
        )
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (9, 1))

    def test_a_correction_is_corrected_with_linked_lines(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        first = self.correct(receipt, 6)["correction_id"]
        self.assertEqual(self.balance(self.shelf), 4)
        # Taking back 2 of the 6 taken back by mistake; no replacement of a correction.
        self.assertEqual(
            self.correction_refused(first, 2, replacement={"lines": [self.line(self.shelf, 1)]}),
            "REPLACEMENT_NOT_ALLOWED",
        )
        second = self.correct(first, 2)["correction_id"]
        self.assertEqual(self.balance(self.shelf), 6)
        (line,) = self.lines(second)
        self.assertEqual((line.base_quantity, line.reverses_line_id), (2, self.lines(first)[0].pk))
        self.assertEqual(self.correction_refused(first, 5), "EXCEEDS_REMAINING")
        # The original still has 4 left to take back.
        self.correct(receipt, 4)
        self.assertEqual(self.balance(self.shelf), 2)

    def test_two_stage_legs_are_not_corrected_here(self):
        transfer = dispatch_two_stage_transfer(organization=self.org, context=self.context)
        dispatch = LedgerTransaction.objects.get(pk=transfer.dispatch_transaction_id)
        self.assertEqual(corrections.workflow(dispatch), "TWO_STAGE_TRANSFER")
        self.assertEqual(self.correction_refused(str(dispatch.pk), 1, 1), "NOT_CORRECTABLE")

    def test_a_correction_needs_adjust_and_backdating_at_every_location(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.allow("adjust", self.shelf)
        with self.assertRaises(CommandDenied):
            self.correct(receipt, 1, actor=self.supervisor)
        self.allow("backdate_beyond_window", self.shelf)
        self.correct(receipt, 1, actor=self.supervisor)
        self.assertEqual(self.balance(self.shelf), 9)

    def test_a_direct_posting_never_writes_a_correction(self):
        self.post("RECEIPT", [self.line(self.shelf, 1)])
        self.assertEqual(
            self.refused("CORRECTION", [self.line(self.shelf, 1)]), "INVALID_TRANSACTION_TYPE"
        )


class CorrectionHoldTests(CorrectionCase):
    def dispose(self, quantity):
        return self.post("DISPOSITION", [self.line(self.shelf, quantity)])

    def test_taking_a_disposition_back_restores_held_units_first(self):
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        hold_id = self.quantity_hold(5)
        disposition = self.dispose(7)
        self.assertEqual(self.outstanding(hold_id), 0)
        body = self.correct(disposition, 3)
        self.assertEqual(body["not_restored"], [])
        self.assertEqual(self.outstanding(hold_id), 3)
        restored = StockHoldEvent.objects.get(hold_id=hold_id, event_type="RESTORED")
        self.assertEqual(restored.restores_event.event_type, "DISPOSED")
        self.correct(disposition, 4)
        # Only the 5 held units go back on hold; the other 2 come back unheld.
        self.assertEqual(self.outstanding(hold_id), 5)
        self.assertEqual(self.balance(self.shelf), 10)
        group = StockBalance.objects.get(location_id=self.shelf)
        self.assertEqual(holds.held_quantities([group])[str(group.pk)], 5)

    def test_a_released_hold_is_not_restored(self):
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        hold_id = self.quantity_hold(5)
        disposition = self.dispose(3)
        self.invoke(holds.release_hold, hold_id=hold_id)
        body = self.correct(disposition, 3)
        self.assertEqual(body["not_restored"], [hold_id])
        self.assertFalse(StockHoldEvent.objects.filter(event_type="RESTORED").exists())
        self.assertEqual(self.outstanding(hold_id), 0)

    def test_restorations_are_taken_back_and_restored_again_down_the_chain(self):
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        hold_id = self.quantity_hold(5)
        disposition = self.dispose(3)
        self.assertEqual(self.outstanding(hold_id), 2)
        first = self.correct(disposition, 3)["correction_id"]
        self.assertEqual(self.outstanding(hold_id), 5)
        second = self.correct(first, 3)["correction_id"]
        self.assertEqual(self.outstanding(hold_id), 2)
        self.assertEqual(self.balance(self.shelf), 7)
        unrestored = StockHoldEvent.objects.get(hold_id=hold_id, event_type="UNRESTORED")
        self.assertEqual(unrestored.restores_event.event_type, "RESTORED")
        self.correct(second, 3)
        self.assertEqual(self.outstanding(hold_id), 5)
        disposed = StockHoldEvent.objects.get(hold_id=hold_id, event_type="DISPOSED")
        self.assertEqual(
            StockHoldEvent.objects.filter(restores_event=disposed, event_type="RESTORED").count(), 2
        )

    def test_a_reversal_never_takes_held_stock(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.quantity_hold(8)
        self.assertEqual(self.correction_refused(receipt, 3), "STOCK_HELD")
        self.correct(receipt, 2)
        self.assertEqual(self.balance(self.shelf), 8)


class CorrectionDatabaseTests(CorrectionCase):
    def raw_hold_event(self, hold_id, command_id, event_type, quantity, restores):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO stock_hold_event (id, organization_id, hold_id, command_id, "
                "actor_user_id, actor_roles_at_time, actor_custom_roles_at_time, sequence, "
                "event_type, quantity, reason, snapshot, recorded_at, restores_event_id) "
                "SELECT %s, r.organization_id, %s, r.id, r.actor_user_id, '[]', '[]', "
                "(SELECT MAX(e.sequence)+1 FROM stock_hold_event e WHERE e.hold_id=%s), "
                "%s, %s, 'Synthetic raw', '{}', r.recorded_at, %s "
                "FROM command_receipt r WHERE r.id=%s",
                [
                    str(uuid4()),
                    hold_id,
                    hold_id,
                    event_type,
                    quantity,
                    restores,
                    str(command_id),
                ],
            )

    def test_restorations_need_a_running_correction_and_their_disposal(self):
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        hold_id = self.quantity_hold(5)
        disposition = self.dispose_with_hold()
        disposed = StockHoldEvent.objects.get(hold_id=hold_id, event_type="DISPOSED")
        # The disposition's own receipt is not a correction.
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a hold restoration needs a running correction"),
        ):
            self.raw_hold_event(hold_id, disposed.command_id, "RESTORED", 1, str(disposed.pk))
        # A completed correction's receipt cannot be reused.
        body = self.correct(disposition, 1)
        command_id = LedgerTransaction.objects.get(pk=body["correction_id"]).command_id
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a hold restoration needs a running correction"),
        ):
            self.raw_hold_event(hold_id, command_id, "RESTORED", 1, str(disposed.pk))
        # Only a restoration names a hold event: a genuine release that also names one is refused.
        manager = StockHoldEvent.objects
        real = manager.create

        def create(**kwargs):
            return real(**{**kwargs, "restores_event": disposed})

        with (
            mock.patch.object(manager, "create", side_effect=create),
            self.assertRaisesRegex(DatabaseError, "only a restoration names a hold event"),
        ):
            self.invoke(holds.release_hold, hold_id=hold_id)
        self.assertFalse(StockHoldEvent.objects.filter(event_type="RELEASED").exists())

    def dispose_with_hold(self):
        return self.post("DISPOSITION", [self.line(self.shelf, 3)])

    def test_the_ledger_refuses_a_correction_outside_its_command(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 5)])
        posted = LedgerTransaction.objects.get(pk=receipt)
        original = self.lines(receipt)[0]
        transaction_id = str(uuid4())
        with transaction.atomic(), self.assertRaisesRegex(DatabaseError, "receipt attribution"):
            self.direct_line(transaction_id, 1, -1, posted)
            LedgerTransaction.objects.create(
                id=transaction_id,
                organization=self.org,
                transaction_type="CORRECTION",
                effective_at=posted.effective_at,
                recorded_at=posted.recorded_at,
                command=posted.command,
                actor_user=self.admin,
                line_count=1,
                reason=WHY,
                corrects=posted,
            )
        # A line that takes back a line is a CORRECTION line only.
        transaction_id = str(uuid4())
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "takes back a line|do not fit"),
        ):
            LedgerLine.objects.create(
                organization=self.org,
                ledger_transaction_id=transaction_id,
                line_number=1,
                balance=original.balance,
                item_id=original.item_id,
                location_id=original.location_id,
                lot=original.lot,
                expiry=original.expiry,
                base_quantity=1,
                quantity=1,
                unit="each",
                base_per_unit=1,
                effective_at=posted.recorded_at,
                reverses_line=original,
            )
            self.direct_transaction(transaction_id, "RECEIPT", 1, posted)

    def test_reverse_guard_refuses_while_corrections_exist(self):
        rules = importlib.import_module("cya.inventory.migrations.0055_ledger_correction_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_corrections(live_apps, editor)
        receipt = self.post("RECEIPT", [self.line(self.shelf, 5)])
        self.correct(receipt, 1)
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_corrections(live_apps, editor)


class CorrectionPageTests(CorrectionCase):
    def call(self, user, transaction_id, method="get", data=None):
        factory = RequestFactory()
        path = f"/inventory/transactions/{transaction_id}/"
        request = factory.post(path, data or {}) if method == "post" else factory.get(path)
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return transaction_detail(request, transaction_id=transaction_id)

    def test_the_page_corrects_and_shows_the_link(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        response = self.call(self.admin, receipt)
        self.assertContains(response, "Correct this transaction")
        line = self.lines(receipt)[0]
        response = self.call(
            self.admin,
            receipt,
            "post",
            {
                "operation_id": str(uuid4()),
                "revision": "0",
                "action": "correct",
                f"reverse-{line.pk}": "4",
                "reason": WHY,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.balance(self.shelf), 6)
        response = self.call(self.admin, receipt)
        self.assertContains(response, "Corrections")
        correction = LedgerTransaction.objects.get(transaction_type="CORRECTION")
        self.assertContains(self.call(self.admin, str(correction.pk)), "Corrects")

    def test_the_page_offers_reconciliation_and_hides_from_others(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.post("WITHDRAWAL", [self.line(self.shelf, 9)])
        line = self.lines(receipt)[0]
        response = self.call(
            self.admin,
            receipt,
            "post",
            {
                "operation_id": str(uuid4()),
                "revision": "0",
                "action": "correct",
                f"reverse-{line.pk}": "10",
                "reason": WHY,
            },
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Record for reconciliation", status_code=409)
        # A user who may not view stock there finds nothing.
        from django.http import Http404

        with self.assertRaises(Http404):
            self.call(self.supervisor, receipt)
