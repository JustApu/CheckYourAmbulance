"""Backdated entry on the posting commands and their pages (SPEC 10.9 LCR-2, LCR-3; 10.8 MOV-6,
MOV-8, MOV-9, MOV-11; issue #597 part B)."""

import datetime
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.test import RequestFactory, SimpleTestCase
from django.utils import timezone
from django.utils.html import escape

from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import (
    backdating,
    backdating_entry,
    costs,
    dispositions,
    receiving,
    returns,
    stock,
    transfers,
    withdrawals,
)
from cya.inventory.disposition_views import disposition_list
from cya.inventory.models import (
    InventoryDiscrepancy,
    InventoryDisposition,
    InventoryReceipt,
    InventoryTransfer,
    InventoryTransferReceipt,
    InventoryTransferShortfall,
    InventoryWithdrawal,
    LedgerTransaction,
)
from cya.inventory.receiving_views import receipt_list
from cya.inventory.return_views import return_list
from cya.inventory.tests.test_dispositions import DispositionCase
from cya.inventory.tests.test_ledger import LATER
from cya.inventory.tests.test_receiving import ReceivingCase
from cya.inventory.tests.test_returns import ReturnCase
from cya.inventory.tests.test_two_stage_transfers import TwoStagePageCase
from cya.inventory.tests.test_withdrawals import TRAINING
from cya.inventory.transfer_views import transfer_detail, transfer_list, transfer_receive
from cya.inventory.withdrawal_views import withdrawal_detail, withdrawal_list, withdrawal_new
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.shell.templatetags.station_time import utc_iso

WHY = "Synthetic paper record entered late"


class EntryFieldTests(SimpleTestCase):
    def test_the_fields_give_now_or_a_station_local_instant(self):
        with timezone.override(ZoneInfo("America/Chicago")):
            self.assertEqual(backdating_entry.entered({}), {"effective_at": None, "reason": ""})
            self.assertEqual(
                backdating_entry.entered({"when": "now", "backdating_reason": WHY}),
                {"effective_at": None, "reason": ""},
            )
            entered = backdating_entry.entered(
                {"when": "at", "at": "2026-03-01T08:30", "backdating_reason": WHY}
            )
            self.assertEqual(
                entered["effective_at"],
                datetime.datetime(2026, 3, 1, 14, 30, tzinfo=datetime.UTC),
            )
            self.assertEqual(entered["reason"], WHY)
            # A command whose own reason serves takes no backdating reason.
            self.assertEqual(
                set(
                    backdating_entry.entered({"when": "at", "at": "2026-03-01T08:30"}, reason=False)
                ),
                {"effective_at"},
            )
            for bad in (
                {"when": "later"},
                {"when": "at"},
                {"when": "at", "at": "2026-03-01"},
                {"when": "at", "at": "not a time"},
                # Skipped by the clock change in that zone.
                {"when": "at", "at": "2026-03-08T02:30"},
            ):
                with self.subTest(bad=bad), self.assertRaises(CommandRefused) as caught:
                    backdating_entry.entered(bad)
                self.assertEqual(caught.exception.reason_code, "INVALID_EFFECTIVE_AT")

    def test_a_request_records_backdating_only_when_it_backdates(self):
        instant = datetime.datetime(2026, 3, 1, 14, 30, tzinfo=datetime.UTC)
        self.assertEqual(backdating.request_fields(None, ""), {})
        self.assertEqual(
            backdating.request_fields(instant, WHY),
            {"effective_at": instant.isoformat(), "reason": WHY},
        )
        # A command with its own reason records the instant alone, never an empty reason.
        self.assertEqual(backdating.effective_field(None), {})
        self.assertEqual(backdating.effective_field(instant), {"effective_at": instant.isoformat()})

    def test_not_before_refuses_only_an_earlier_instant(self):
        instant = datetime.datetime(2026, 3, 1, 14, 30, tzinfo=datetime.UTC)
        tick = datetime.timedelta(microseconds=1)
        backdating.not_before(None, instant, "EARLY")
        backdating.not_before(instant, None, "EARLY")
        backdating.not_before(instant, instant, "EARLY")
        with self.assertRaises(CommandRefused) as caught:
            backdating.not_before(instant - tick, instant, "EARLY")
        self.assertEqual(caught.exception.reason_code, "EARLY")
        with self.assertRaises(CommandRefused) as caught:
            backdating.not_before("2026-03-01", instant, "EARLY")
        self.assertEqual(caught.exception.reason_code, "INVALID_EFFECTIVE_AT")


class AsOfFieldTests(SimpleTestCase):
    def test_a_draft_chooses_groups_now_or_as_of_an_instant_no_later_than_now(self):
        self.assertIsNone(backdating.as_of_instant(None))
        earlier = timezone.now() - datetime.timedelta(hours=3)
        self.assertEqual(backdating.as_of_instant(earlier), earlier)
        later = timezone.now() + datetime.timedelta(hours=1)
        for value, code in (
            (later, "EFFECTIVE_AT_IN_FUTURE"),
            (earlier.replace(tzinfo=None), "INVALID_EFFECTIVE_AT"),
            ("2026-03-01T08:30", "INVALID_EFFECTIVE_AT"),
        ):
            with self.subTest(value=value), self.assertRaises(CommandRefused) as caught:
                backdating.as_of_instant(value)
            self.assertEqual(caught.exception.reason_code, code)
        # A request records as_of only when the draft is chosen as of an earlier instant.
        self.assertEqual(backdating.as_of_field(None), {})
        self.assertEqual(backdating.as_of_field(earlier), {"as_of": earlier.isoformat()})

    def test_the_editor_fields_give_the_instant_and_keep_it_after_a_save(self):
        with timezone.override(ZoneInfo("America/Chicago")):
            fields = {"when": "at", "at": "2026-03-01T08:30"}
            self.assertEqual(
                backdating_entry.as_of(fields),
                datetime.datetime(2026, 3, 1, 8, 30, tzinfo=ZoneInfo("America/Chicago")),
            )
            self.assertIsNone(backdating_entry.as_of({}))
            self.assertIsNone(backdating_entry.shown_as_of({"when": "at", "at": "yesterday"}))
            with self.assertRaises(CommandRefused):
                backdating_entry.as_of({"when": "at", "at": "yesterday"})
        self.assertEqual(backdating_entry.as_of_query(fields), "&when=at&at=2026-03-01T08%3A30")
        self.assertEqual(backdating_entry.as_of_query({"when": "now"}), "")


def clock_at(instant):
    """The command receipt's clock, set to ``instant`` (as if set back)."""
    return mock.patch(
        "cya.core.audit_repository.timezone", SimpleNamespace(now=mock.Mock(return_value=instant))
    )


class BackdatingMixin:
    def ago(self, **delta):
        return timezone.now() - datetime.timedelta(**delta)

    def listed(self, view, show=None):
        """A document list page as the administrator sees it."""
        request = RequestFactory().get("/inventory/", {"show": show} if show else {})
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            response = view(request)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def assert_listed_backdated(self, html, effective_at):
        """One row of the list is marked Backdated, with its effective instant (LCR-3)."""
        self.assertEqual(html.count("Backdated, effective"), 1)
        self.assertIn(f'datetime="{escape(utc_iso(effective_at))}"', html)

    def set_window(self, hours):
        current = backdating.current_window(self.org.pk)
        self.invoke(
            backdating.set_window,
            window_hours=hours,
            revision=0 if current is None else current.revision,
        )

    def stock(self, quantity, location_id=None, **extra):
        """Stock received three days ago, so a posting may be backdated after it."""
        self.post(
            "RECEIPT",
            [self.line(location_id or self.shelf, quantity, **extra)],
            effective_at=self.ago(days=3),
            reason=WHY,
        )
        return self.group(
            location_id=location_id,
            lot=extra.get("lot", "L1"),
            expiry=extra.get("expiry", LATER),
        )


class BackdatedTwoStageTests(BackdatingMixin, TwoStagePageCase):
    """The supervisor manages the shelf (the source) only; the receiver the cabinet (the
    destination) only. Each leg needs the override only where that leg is."""

    def dispatch_at(self, transfer_id, effective_at, actor=None, reason=""):
        return self.invoke(
            transfers.dispatch_transfer,
            actor or self.supervisor,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
            effective_at=effective_at,
            reason=reason,
        ).body

    def receive_at(self, transfer_id, quantities, effective_at, actor=None, reason=""):
        return self.invoke(
            transfers.receive_transfer,
            actor or self.receiver,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
            lines=self.receipt(transfer_id, quantities),
            effective_at=effective_at,
            reason=reason,
        ).body

    def receive_refusal(self, transfer_id, quantities, effective_at, reason=""):
        return self.refusal(
            transfers.receive_transfer,
            self.receiver,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
            lines=self.receipt(transfer_id, quantities),
            effective_at=effective_at,
            reason=reason,
        )

    def close_at(self, transfer_id, effective_at, actor=None):
        return self.invoke(
            transfers.close_transfer,
            actor or self.receiver,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
            reason="Synthetic loss in transit",
            effective_at=effective_at,
        ).body

    def close_refusal(self, transfer_id, effective_at):
        return self.refusal(
            transfers.close_transfer,
            self.receiver,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
            reason="Synthetic loss in transit",
            effective_at=effective_at,
        )

    def effective(self, transaction_id):
        return LedgerTransaction.objects.get(pk=transaction_id).effective_at

    def test_a_dispatch_beyond_the_window_needs_the_override_at_the_source_only(self):
        transfer_id = self.two_stage(4, actor=self.supervisor)
        earlier = self.ago(hours=5)
        self.assertEqual(
            self.refusal(
                transfers.dispatch_transfer,
                self.supervisor,
                transfer_id=transfer_id,
                revision=self.revision(transfer_id),
                effective_at=earlier,
            ),
            "BACKDATING_REASON_REQUIRED",
        )
        # At the destination it does not count; the in-transit location is never checked.
        self.allow("backdate_beyond_window", self.cabinet)
        with self.assertRaises(CommandDenied):
            self.dispatch_at(transfer_id, earlier, reason=WHY)
        self.allow("backdate_beyond_window", self.shelf)
        body = self.dispatch_at(transfer_id, earlier, reason=WHY)
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual(row.status, "IN_TRANSIT")
        self.assertEqual(self.effective(row.dispatch_transaction_id), earlier)
        transaction = LedgerTransaction.objects.get(pk=row.dispatch_transaction_id)
        self.assertEqual(transaction.reason, WHY)
        # The document keeps when it was recorded; the ledger keeps when it was effective.
        self.assertEqual(row.dispatched_at, transaction.recorded_at)
        self.assertGreater(row.dispatched_at, earlier)
        self.assertEqual(body["transfer_id"], transfer_id)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="INVENTORY_TRANSFER_DISPATCH", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )

    def test_a_receipt_and_a_close_need_the_override_at_the_destination_only(self):
        transfer_id = self.two_stage(4, actor=self.supervisor)
        self.dispatch_at(transfer_id, self.ago(hours=5), actor=self.admin, reason=WHY)
        received = self.ago(hours=3)
        self.assertEqual(
            self.receive_refusal(transfer_id, [1], received), "BACKDATING_REASON_REQUIRED"
        )
        # At the source it does not count.
        self.allow("backdate_beyond_window", self.shelf, role="SUPPLY_OFFICER")
        with self.assertRaises(CommandDenied):
            self.receive_at(transfer_id, [1], received, reason=WHY)
        self.assertFalse(InventoryTransferReceipt.objects.exists())
        self.allow("backdate_beyond_window", self.cabinet, role="SUPPLY_OFFICER")
        body = self.receive_at(transfer_id, [1], received, reason=WHY)
        self.assertEqual(self.effective(body["transaction_id"]), received)
        self.assertEqual(self.balance(self.cabinet), 1)
        closed = self.ago(hours=2)
        body = self.close_at(transfer_id, closed)
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual(row.status, "CLOSED")
        self.assertEqual(self.effective(body["transaction_id"]), closed)
        # The close's own reason serves beyond the window.
        self.assertEqual(
            LedgerTransaction.objects.get(pk=body["transaction_id"]).reason,
            "Synthetic loss in transit",
        )

    def test_without_the_override_at_the_destination_a_close_beyond_the_window_is_denied(self):
        transfer_id = self.two_stage(4, actor=self.supervisor)
        self.dispatch_at(transfer_id, self.ago(hours=5), actor=self.admin, reason=WHY)
        self.allow("backdate_beyond_window", self.shelf, role="SUPPLY_OFFICER")
        with self.assertRaises(CommandDenied):
            self.close_at(transfer_id, self.ago(hours=2))
        self.assertEqual(InventoryTransfer.objects.get(pk=transfer_id).status, "IN_TRANSIT")

    def test_a_backdated_close_digests_its_own_reason(self):
        self.set_window(24)
        transfer_id = self.two_stage(4, actor=self.supervisor)
        self.dispatch_at(transfer_id, self.ago(hours=4))
        context = self.context(self.receiver)
        revision = self.revision(transfer_id)
        closed = self.ago(hours=2)

        def close(reason):
            with test_agency_modules({INVENTORY}):
                return transfers.close_transfer(
                    transfer_id=transfer_id,
                    revision=revision,
                    reason=reason,
                    effective_at=closed,
                    **context,
                )

        first = close("Synthetic loss in transit")
        self.assertFalse(first.replayed)
        same = close("Synthetic loss in transit")
        self.assertEqual((same.replayed, same.operation_reused), (True, False))
        changed = close("Synthetic damage in transit")
        self.assertEqual((changed.replayed, changed.operation_reused), (True, True))
        self.assertEqual(
            InventoryTransfer.objects.get(pk=transfer_id).close_reason, "Synthetic loss in transit"
        )

    def test_a_receipt_or_close_is_never_effective_before_the_dispatch(self):
        self.set_window(24)
        transfer_id = self.two_stage(4, actor=self.supervisor)
        dispatched = self.ago(hours=4)
        # Within the window no reason and no override is needed.
        self.dispatch_at(transfer_id, dispatched)
        before = dispatched - datetime.timedelta(minutes=1)
        self.assertEqual(
            self.receive_refusal(transfer_id, [1], before), "EFFECTIVE_BEFORE_DISPATCH"
        )
        self.assertEqual(self.close_refusal(transfer_id, before), "EFFECTIVE_BEFORE_DISPATCH")
        # The dispatch instant itself is not before it.
        self.receive_at(transfer_id, [1], dispatched)
        received = self.ago(hours=2)
        self.receive_at(transfer_id, [1], received)
        # A close short follows every receipt already recorded.
        self.assertEqual(
            self.close_refusal(transfer_id, received - datetime.timedelta(minutes=1)),
            "EFFECTIVE_BEFORE_RECEIPT",
        )
        self.assertEqual(InventoryTransfer.objects.get(pk=transfer_id).status, "IN_TRANSIT")
        self.close_at(transfer_id, received)
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual(row.status, "CLOSED")
        self.assertEqual(self.balance(row.transit_location_id), 0)

    def test_the_transfer_list_marks_a_backdated_dispatch(self):
        self.set_window(24)
        self.dispatch_at(self.two_stage(2, actor=self.supervisor), None)
        dispatched = self.ago(hours=4)
        self.dispatch_at(self.two_stage(2, actor=self.supervisor), dispatched)
        self.assert_listed_backdated(self.listed(transfer_list, "in_transit"), dispatched)

    def test_a_receipt_close_or_return_effective_now_is_never_before_its_source(self):
        """With the clock set back, a posting effective now (at its recorded instant) would
        come before the dispatch, receipt or shortfall it follows: it is refused."""
        self.set_window(24)
        transfer_id = self.two_stage(4, actor=self.supervisor)
        dispatched = self.ago(hours=4)
        self.dispatch_at(transfer_id, dispatched)
        before = dispatched - datetime.timedelta(minutes=1)
        with clock_at(before):
            self.assertEqual(
                self.receive_refusal(transfer_id, [1], None), "EFFECTIVE_BEFORE_DISPATCH"
            )
            self.assertEqual(self.close_refusal(transfer_id, None), "EFFECTIVE_BEFORE_DISPATCH")
        received = self.ago(hours=2)
        self.receive_at(transfer_id, [1], received)
        with clock_at(received - datetime.timedelta(minutes=1)):
            self.assertEqual(self.close_refusal(transfer_id, None), "EFFECTIVE_BEFORE_RECEIPT")
        closed = self.close_at(transfer_id, None)
        shortfall = InventoryTransferShortfall.objects.get(transfer_id=transfer_id)
        line = {
            "item_id": self.item_id,
            "location_id": self.cabinet,
            "quantity": 1,
            "lot": "L1",
            "expiry": LATER,
            "transfer_shortfall_id": str(shortfall.pk),
        }
        header = {"source": "OTHER", "source_text": "Synthetic found later"}
        shorted = self.effective(closed["transaction_id"])
        with clock_at(shorted - datetime.timedelta(minutes=1)):
            self.assertEqual(
                self.refusal(returns.post_return, header=header, lines=[line]),
                "EFFECTIVE_BEFORE_SOURCE",
            )
        self.invoke(returns.post_return, header=header, lines=[line])
        self.assertEqual(self.balance(self.cabinet), 2)

    def test_a_one_stage_transfer_backdated_beyond_the_window_needs_both_ends(self):
        group = self.stock(5)
        transfer_id = self.tdraft([self.tline(2, [self.pick(group, 2)])])
        earlier = self.ago(hours=6)

        def post(actor):
            return self.invoke(
                transfers.post_transfer,
                actor,
                transfer_id=transfer_id,
                revision=self.revision(transfer_id),
                effective_at=earlier,
                reason=WHY,
            ).body

        self.allow("backdate_beyond_window", self.shelf)
        with self.assertRaises(CommandDenied):
            post(self.both)
        self.allow("backdate_beyond_window", self.cabinet, role="SUPPLY_OFFICER")
        body = post(self.both)
        self.assertEqual(self.effective(body["transaction_id"]), earlier)
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (3, 2))

    def test_a_backdated_transfer_moves_a_group_usable_then_but_expired_now(self):
        # LCR-3, LOT-4: the draft chooses and the posting revalidates its groups with expiry
        # judged at the effective instant; each leg's ledger check agrees.
        self.set_window(72)
        yesterday = stock.agency_today(self.org) - datetime.timedelta(days=1)
        group = self.stock(5, lot="L2", expiry=yesterday.isoformat())
        lines = [self.tline(2, [self.pick(group, 2)])]
        refused = self.refusal(transfers.create_transfer, header=self.header(), lines=lines)
        self.assertEqual(refused, "STOCK_EXPIRED")
        earlier = self.ago(hours=40)
        transfer_id = self.invoke(
            transfers.create_transfer, header=self.header(), lines=lines, as_of=earlier
        ).body["transfer_id"]
        now = self.refusal(
            transfers.post_transfer, transfer_id=transfer_id, revision=self.revision(transfer_id)
        )
        self.assertEqual(now, "STOCK_EXPIRED")
        body = self.invoke(
            transfers.post_transfer,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
            effective_at=earlier,
        ).body
        self.assertEqual(self.effective(body["transaction_id"]), earlier)
        expired = {"lot": "L2", "expiry": yesterday.isoformat()}
        self.assertEqual(
            (self.balance(self.shelf, **expired), self.balance(self.cabinet, **expired)), (3, 2)
        )
        # A two-stage draft chosen as of then dispatches as of then, and not now.
        two_stage = self.header(mode="TWO_STAGE")
        lines = [self.tline(1, [self.pick(group, 1)])]
        transfer_id = self.invoke(
            transfers.create_transfer, header=two_stage, lines=lines, as_of=earlier
        ).body["transfer_id"]
        now = self.refusal(
            transfers.dispatch_transfer,
            transfer_id=transfer_id,
            revision=self.revision(transfer_id),
        )
        self.assertEqual(now, "STOCK_EXPIRED")
        body = self.dispatch_at(transfer_id, earlier, actor=self.admin)
        self.assertEqual(self.effective(body["transaction_id"]), earlier)
        self.assertEqual(self.balance(self.shelf, **expired), 2)

    def test_the_pages_offer_the_effective_fields_and_post_them(self):
        transfer_id = self.two_stage(4, actor=self.supervisor)
        page = self.call(transfer_detail, self.supervisor, transfer_id=transfer_id)
        # A window of 0 and no override anywhere: nothing to offer.
        self.assertNotContains(page, 'name="when"')
        self.set_window(24)
        page = self.call(transfer_detail, self.supervisor, transfer_id=transfer_id)
        self.assertContains(page, 'name="when"')
        self.assertContains(page, "Up to 24 hours back needs no reason.")
        # The field names the agency's zone (never "station time").
        self.assertContains(page, f"Date and time, in the {self.org.station_zone} time zone")
        local = timezone.localtime(self.ago(hours=3)).replace(second=0, microsecond=0)
        dispatched = self.call(
            transfer_detail,
            self.supervisor,
            "post",
            {
                "action": "dispatch",
                "revision": str(self.revision(transfer_id)),
                "when": "at",
                "at": local.strftime("%Y-%m-%dT%H:%M"),
            },
            transfer_id=transfer_id,
        )
        self.assertEqual(dispatched.status_code, 302)
        row = InventoryTransfer.objects.get(pk=transfer_id)
        self.assertEqual(self.effective(row.dispatch_transaction_id), local)
        page = self.call(transfer_detail, self.both, transfer_id=transfer_id)
        self.assertContains(page, "Dispatch backdated")

        def receive(data):
            (pick,) = self.picks_of(transfer_id)
            return self.call(
                transfer_receive,
                self.receiver,
                "post",
                {
                    "action": "receive",
                    "revision": str(self.revision(transfer_id)),
                    "group_count": "1",
                    "group-0-pick": str(pick.pk),
                    "group-0-quantity": "4",
                    "notes": "",
                    **data,
                },
                transfer_id=transfer_id,
            )

        early = (local - datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        refused = receive({"when": "at", "at": early})
        self.assertContains(refused, "before the transfer was dispatched", status_code=400)
        # What was entered is shown again.
        self.assertContains(refused, f'value="{early}"', status_code=400)
        self.assertEqual(receive({"when": "at", "at": "yesterday"}).status_code, 400)
        self.assertFalse(InventoryTransferReceipt.objects.exists())
        self.assertEqual(receive({"when": "now"}).status_code, 302)
        self.assertEqual(InventoryTransfer.objects.get(pk=transfer_id).status, "RECEIVED")

    def test_a_dispatch_denied_beyond_the_window_stays_on_the_page(self):
        transfer_id = self.two_stage(4, actor=self.supervisor)
        self.allow("backdate_beyond_window", self.cabinet)
        local = timezone.localtime(self.ago(hours=30))
        response = self.call(
            transfer_detail,
            self.supervisor,
            "post",
            {
                "action": "dispatch",
                "revision": str(self.revision(transfer_id)),
                "when": "at",
                "at": local.strftime("%Y-%m-%dT%H:%M"),
                "backdating_reason": WHY,
            },
            transfer_id=transfer_id,
        )
        self.assertContains(response, escape(backdating_entry.DENIED), status_code=403)
        self.assertEqual(InventoryTransfer.objects.get(pk=transfer_id).status, "DRAFT")


class BackdatedWithdrawalAndReturnTests(BackdatingMixin, ReturnCase):
    def post_at(self, withdrawal_id, effective_at, reason=""):
        return self.invoke(
            withdrawals.post_withdrawal,
            withdrawal_id=withdrawal_id,
            revision=InventoryWithdrawal.objects.get(pk=withdrawal_id).revision,
            effective_at=effective_at,
            reason=reason,
        ).body

    def refused_at(self, withdrawal_id, effective_at, reason=""):
        return self.refusal(
            withdrawals.post_withdrawal,
            withdrawal_id=withdrawal_id,
            revision=InventoryWithdrawal.objects.get(pk=withdrawal_id).revision,
            effective_at=effective_at,
            reason=reason,
        )

    def test_a_backdated_withdrawal_removes_exactly_its_picks(self):
        self.set_window(24)
        group = self.stock(5)
        withdrawal_id = self.wdraft([self.wline(2, [self.pick(group, 2)])])
        earlier = self.ago(hours=2)
        body = self.post_at(withdrawal_id, earlier)
        transaction = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(transaction.effective_at, earlier)
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        self.assertEqual((row.status, row.posted_transaction_id), ("POSTED", transaction.pk))
        (line,) = self.lines_of(withdrawal_id)
        self.assertEqual((line.removed, line.overdrawn), (2, 0))
        self.assertEqual(line.picks.get().removed, 2)
        self.assertEqual(self.balance(self.shelf), 3)
        self.assertFalse(InventoryDiscrepancy.objects.exists())

    def test_a_backdated_withdrawal_is_refused_rather_than_overdrawn(self):
        self.set_window(24)
        group = self.stock(5)
        withdrawal_id = self.wdraft([self.wline(5, [self.pick(group, 5)])])
        # The group then holds 1. Posted now this floors to 1 with an overdraw of 4; backdated,
        # removing 5 two hours ago would leave the balance below zero now, so it is refused.
        self.post("WITHDRAWAL", [self.line(self.shelf, 4)])
        self.assertEqual(self.refused_at(withdrawal_id, self.ago(hours=2)), "INSUFFICIENT_STOCK")
        self.assertEqual(InventoryWithdrawal.objects.get(pk=withdrawal_id).status, "DRAFT")
        self.assertFalse(InventoryDiscrepancy.objects.exists())
        self.assertEqual(self.balance(self.shelf), 1)

    def test_a_backdated_line_with_no_group_is_refused(self):
        self.set_window(24)
        withdrawal_id = self.wdraft([self.wline(2)])
        self.assertEqual(self.refused_at(withdrawal_id, self.ago(hours=2)), "INSUFFICIENT_STOCK")
        self.assertFalse(InventoryDiscrepancy.objects.exists())

    def test_a_backdated_withdrawal_may_not_drive_a_later_instant_negative(self):
        self.set_window(24)
        group = self.stock(5)
        self.post("WITHDRAWAL", [self.line(self.shelf, 4)], effective_at=self.ago(hours=1))
        self.post("RECEIPT", [self.line(self.shelf, 10)], effective_at=self.ago(minutes=45))
        self.assertEqual(self.balance(self.shelf), 11)
        withdrawal_id = self.wdraft([self.wline(3, [self.pick(group, 3)])])
        # Enough now and 30 minutes ago (11), but before the receipt an hour ago it leaves -2.
        self.assertEqual(self.refused_at(withdrawal_id, self.ago(hours=2)), "INSUFFICIENT_STOCK")
        self.assertEqual(self.balance(self.shelf), 11)
        self.post_at(withdrawal_id, self.ago(minutes=30))
        self.assertEqual(self.balance(self.shelf), 8)

    def expired_now(self, quantity):
        """A group usable until yesterday, the agency's date, received three days ago."""
        yesterday = stock.agency_today(self.org) - datetime.timedelta(days=1)
        return self.stock(quantity, lot="L2", expiry=yesterday.isoformat())

    def page(self, view, method="get", data=None, **kwargs):
        factory = RequestFactory()
        path = "/inventory/withdrawals/"
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_a_backdated_withdrawal_takes_a_group_usable_then_but_expired_now(self):
        # LCR-3, LOT-4: expiry is judged on the agency's date at the effective instant; held
        # quantities and the location are as they are now.
        self.set_window(72)
        group = self.expired_now(5)
        lines = [self.wline(2, [self.pick(group, 2)])]
        refused = self.refusal(withdrawals.create_withdrawal, header=dict(TRAINING), lines=lines)
        self.assertEqual(refused, "STOCK_EXPIRED")
        earlier = self.ago(hours=40)
        withdrawal_id = self.invoke(
            withdrawals.create_withdrawal, header=dict(TRAINING), lines=lines, as_of=earlier
        ).body["withdrawal_id"]
        # Posted now the group is expired; posted as of then it was usable.
        self.assertEqual(self.refused_at(withdrawal_id, None), "STOCK_EXPIRED")
        body = self.post_at(withdrawal_id, earlier)
        self.assertEqual(
            LedgerTransaction.objects.get(pk=body["transaction_id"]).effective_at, earlier
        )
        group.refresh_from_db()
        self.assertEqual(group.quantity, 3)

    def test_a_draft_may_not_choose_groups_as_of_a_later_instant(self):
        group = self.stock(5)
        lines = [self.wline(2, [self.pick(group, 2)])]
        later = timezone.now() + datetime.timedelta(hours=1)
        refused = self.refusal(
            withdrawals.create_withdrawal, header=dict(TRAINING), lines=lines, as_of=later
        )
        self.assertEqual(refused, "EFFECTIVE_AT_IN_FUTURE")
        self.assertFalse(InventoryWithdrawal.objects.exists())

    def test_the_editor_chooses_groups_as_of_an_earlier_instant(self):
        self.set_window(72)
        group = self.expired_now(5)
        local = timezone.localtime(self.ago(hours=40)).replace(second=0, microsecond=0)
        at = local.strftime("%Y-%m-%dT%H:%M")
        data = {
            "destination": "TRAINING",
            "row_count": "1",
            "line-0-target": self.item_id,
            "line-0-quantity": "2",
            "line-0-location": self.shelf,
            "action": "save",
        }
        page = self.page(withdrawal_new)
        self.assertContains(page, "Choose stock groups as of")
        bad = self.page(withdrawal_new, "post", {**data, "when": "at", "at": "yesterday"})
        self.assertContains(bad, "Enter the date and time it took effect", status_code=400)
        self.assertFalse(InventoryWithdrawal.objects.exists())
        created = self.page(withdrawal_new, "post", {**data, "when": "at", "at": at})
        self.assertEqual(created.status_code, 302)
        self.assertIn("when=at", created["Location"])
        row = InventoryWithdrawal.objects.get()
        (line,) = self.lines_of(row.pk)
        (pick,) = line.picks.all()
        self.assertEqual((pick.balance_id, pick.quantity), (group.pk, 2))
        # The draft's page keeps the date and time for posting.
        shown = self.page(
            withdrawal_detail, data={"when": "at", "at": at}, withdrawal_id=str(row.pk)
        )
        self.assertContains(shown, f'value="{at}"', count=2)
        posted = self.page(
            withdrawal_detail,
            "post",
            {"action": "post", "revision": "1", "when": "at", "at": at},
            withdrawal_id=str(row.pk),
        )
        self.assertEqual(posted.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.posted_transaction.effective_at, local)
        group.refresh_from_db()
        self.assertEqual(group.quantity, 3)

    def test_a_refused_backdated_withdrawal_leaves_held_cost_and_value_unchanged(self):
        self.set_window(24)
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 5, unit_cost="2.50")],
            effective_at=self.ago(days=2),
            reason=WHY,
        )
        group = self.group()
        self.post("WITHDRAWAL", [self.line(self.shelf, 4)], effective_at=self.ago(hours=1))
        self.post("RECEIPT", [self.line(self.shelf, 3, unit_cost="4.00")])
        group.refresh_from_db()
        held, value = costs.held(group), costs.group_value(group)
        withdrawal_id = self.wdraft([self.wline(2, [self.pick(group, 2)])])
        # Enough now (4), but an hour ago it would have left -1.
        self.assertEqual(self.refused_at(withdrawal_id, self.ago(hours=2)), "INSUFFICIENT_STOCK")
        group.refresh_from_db()
        self.assertEqual(group.quantity, 4)
        self.assertEqual((costs.held(group), costs.group_value(group)), (held, value))

    def test_a_backdated_withdrawal_beyond_the_window_needs_a_reason(self):
        group = self.stock(5)
        withdrawal_id = self.wdraft([self.wline(2, [self.pick(group, 2)])])
        earlier = self.ago(hours=2)
        self.assertEqual(self.refused_at(withdrawal_id, earlier), "BACKDATING_REASON_REQUIRED")
        body = self.post_at(withdrawal_id, earlier, reason=WHY)
        self.assertEqual(LedgerTransaction.objects.get(pk=body["transaction_id"]).reason, WHY)

    def test_a_backdated_return_is_never_before_what_it_returns(self):
        self.set_window(24)
        withdrawal_id, line, pick = self.withdrawn(3)
        withdrawn = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        withdrawn_at = withdrawn.posted_transaction.effective_at
        header = self.linked(withdrawal_id)
        lines = [self.rline(1, line, pick)]
        self.assertEqual(
            self.refusal(
                returns.post_return,
                header=header,
                lines=lines,
                effective_at=withdrawn_at - datetime.timedelta(minutes=1),
            ),
            "EFFECTIVE_BEFORE_SOURCE",
        )
        body = self.invoke(
            returns.post_return, header=header, lines=lines, effective_at=withdrawn_at
        ).body
        self.assertEqual(
            LedgerTransaction.objects.get(pk=body["transaction_id"]).effective_at, withdrawn_at
        )
        # An unlinked return follows nothing.
        earlier = self.ago(hours=5)
        body = self.invoke(
            returns.post_return,
            header={"source": "TRAINING"},
            lines=[self.rline(1)],
            effective_at=earlier,
        ).body
        self.assertEqual(
            LedgerTransaction.objects.get(pk=body["transaction_id"]).effective_at, earlier
        )

    def test_the_withdrawal_and_return_lists_mark_a_backdated_posting(self):
        self.set_window(24)
        group = self.stock(5)
        self.submit(self.wdraft([self.wline(1, [self.pick(group, 1)])]))
        earlier = self.ago(hours=2)
        withdrawal_id = self.wdraft([self.wline(2, [self.pick(group, 2)])])
        self.post_at(withdrawal_id, earlier)
        self.assert_listed_backdated(self.listed(withdrawal_list, "posted"), earlier)
        (line,) = self.lines_of(withdrawal_id)
        later = self.ago(hours=1)
        self.invoke(
            returns.post_return,
            header=self.linked(withdrawal_id),
            lines=[self.rline(1, line, line.picks.first())],
            effective_at=later,
        )
        self.invoke(returns.post_return, header={"source": "TRAINING"}, lines=[self.rline(1)])
        self.assert_listed_backdated(self.listed(return_list), later)

    def test_a_return_effective_now_is_never_before_its_withdrawal(self):
        """With the clock set back, a return effective now (at its recorded instant) would come
        before the withdrawal it returns: it is refused."""
        self.set_window(24)
        withdrawal_id, line, pick = self.withdrawn(3)
        withdrawn_at = InventoryWithdrawal.objects.get(
            pk=withdrawal_id
        ).posted_transaction.effective_at
        header = self.linked(withdrawal_id)
        lines = [self.rline(1, line, pick)]
        with clock_at(withdrawn_at - datetime.timedelta(minutes=1)):
            self.assertEqual(
                self.refusal(returns.post_return, header=header, lines=lines),
                "EFFECTIVE_BEFORE_SOURCE",
            )
        self.invoke(returns.post_return, header=header, lines=lines)

    def test_a_return_of_an_overdraw_is_never_before_the_withdrawal_was_posted(self):
        self.set_window(24)
        group = self.stock(5)
        withdrawal_id = self.wdraft([self.wline(5, [self.pick(group, 5)])])
        self.post("WITHDRAWAL", [self.line(self.shelf, 5)])
        self.submit(withdrawal_id)
        withdrawn = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        self.assertIsNone(withdrawn.posted_transaction_id)
        (line,) = self.lines_of(withdrawal_id)
        self.assertEqual(line.overdrawn, 5)
        header = self.linked(withdrawal_id)
        lines = [self.rline(1, line)]
        self.assertEqual(
            self.refusal(
                returns.post_return,
                header=header,
                lines=lines,
                effective_at=withdrawn.posted_at - datetime.timedelta(minutes=1),
            ),
            "EFFECTIVE_BEFORE_SOURCE",
        )
        body = self.invoke(
            returns.post_return, header=header, lines=lines, effective_at=withdrawn.posted_at
        ).body
        self.assertEqual(
            LedgerTransaction.objects.get(pk=body["transaction_id"]).effective_at,
            withdrawn.posted_at,
        )


class BackdatedDispositionTests(BackdatingMixin, DispositionCase):
    def stock(self, quantity=5, **extra):
        self.post(
            "RECEIPT",
            [self.line(self.shelf, quantity, **extra)],
            effective_at=self.ago(days=3),
            reason=WHY,
        )
        return self.group()

    def test_a_disposition_is_backdated_with_its_own_reason(self):
        group = self.stock(5)
        disposition_id = self.ddraft([self.dline(2, [self.pick(group, 2)])])
        row_revision = InventoryDisposition.objects.get(pk=disposition_id).revision
        earlier = self.ago(hours=6)
        body = self.invoke(
            dispositions.post_disposition,
            disposition_id=disposition_id,
            revision=row_revision,
            effective_at=earlier,
        ).body
        transaction = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(transaction.effective_at, earlier)
        self.assertEqual(transaction.reason, self.reasons["DAMAGED"].name)
        self.assertEqual(self.balance(self.shelf), 3)
        self.assert_listed_backdated(self.listed(disposition_list, "posted"), earlier)


class BackdatedReceivingTests(BackdatingMixin, ReceivingCase):
    def test_the_receipt_list_marks_a_backdated_posting(self):
        self.set_window(24)
        for effective_at in (None, self.ago(hours=6)):
            receipt_id = self.create([self.line(self.shelf, 3)])
            self.invoke(
                receiving.post_receipt,
                receipt_id=receipt_id,
                revision=self.row(receipt_id).revision,
                effective_at=effective_at,
            )
        self.assert_listed_backdated(self.listed(receipt_list, "posted"), effective_at)

    def test_a_backdated_receipt_keeps_its_document_date(self):
        receipt_id = self.create([self.line(self.shelf, 3)])
        received_on = self.row(receipt_id).received_on
        earlier = self.ago(hours=6)
        self.assertEqual(
            self.refusal(
                receiving.post_receipt,
                receipt_id=receipt_id,
                revision=self.row(receipt_id).revision,
                effective_at=earlier,
            ),
            "BACKDATING_REASON_REQUIRED",
        )
        body = self.invoke(
            receiving.post_receipt,
            receipt_id=receipt_id,
            revision=self.row(receipt_id).revision,
            effective_at=earlier,
            reason=WHY,
        ).body
        transaction = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual((transaction.effective_at, transaction.reason), (earlier, WHY))
        row = InventoryReceipt.objects.get(pk=receipt_id)
        self.assertEqual((row.status, row.received_on), ("POSTED", received_on))
        self.assertEqual(row.posted_at, transaction.recorded_at)
