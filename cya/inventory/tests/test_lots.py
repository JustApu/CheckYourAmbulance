"""Lot and expiration tracking (SPEC 10.7 LOT-1 to LOT-4, STO-3; issue #585)."""

import datetime

from django.test import RequestFactory
from django.utils import timezone

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.inventory import catalog, stock
from cya.inventory.models import StockBalance
from cya.inventory.stock_views import stock_list
from cya.inventory.tests.test_catalog import GLOVES
from cya.inventory.tests.test_ledger import LATER, PLAIN, LedgerCase
from cya.routing.modules import INVENTORY, test_agency_modules


class LotCase(LedgerCase):
    def today(self):
        return stock.agency_today(self.org)

    def dated(self, days, lot):
        return {"lot": lot, "expiry": (self.today() + datetime.timedelta(days=days)).isoformat()}


class PolicyTests(LotCase):
    def test_a_policy_changed_after_stock_is_received_never_strands_that_stock(self):
        self.post("RECEIPT", [self.line(self.shelf, 6)])
        self.invoke(
            catalog.update_item,
            item_id=self.item_id,
            revision=1,
            values={**GLOVES, "lot_policy": "NOT_TRACKED", "expiry_policy": "NOT_TRACKED"},
        )
        # The stock keeps the lot and date it was received with, and still moves and leaves.
        self.post("WITHDRAWAL", [self.line(self.shelf, 1)])
        self.post("TRANSFER", [self.line(self.shelf, 2, destination_location_id=self.cabinet)])
        self.post("DISPOSITION", [self.line(self.cabinet, 1)])
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (3, 1))
        # New stock follows the new policies (LOT-1).
        for values, reason in (
            ({"lot": "L9", "expiry": None}, "LOT_NOT_TRACKED"),
            ({"lot": "", "expiry": LATER}, "EXPIRY_NOT_TRACKED"),
        ):
            with self.subTest(reason):
                self.assertEqual(
                    self.refused("RECEIPT", [self.line(self.shelf, 1, **values)]), reason
                )
        self.post("RECEIPT", [self.line(self.shelf, 4, **PLAIN)])
        self.assertEqual(self.balance(self.shelf, "", None), 4)

    def test_a_value_made_required_later_is_required_only_of_stock_entering(self):
        self.post("RECEIPT", [self.line(self.shelf, 5, lot="")])
        self.invoke(
            catalog.update_item,
            item_id=self.item_id,
            revision=1,
            values={**GLOVES, "lot_policy": "REQUIRED"},
        )
        self.post("WITHDRAWAL", [self.line(self.shelf, 2, lot="")])
        self.post(
            "TRANSFER", [self.line(self.shelf, 1, lot="", destination_location_id=self.cabinet)]
        )
        for transaction_type in ("RECEIPT", "OPENING_BALANCE", "RETURN"):
            with self.subTest(transaction_type):
                self.assertEqual(
                    self.refused(transaction_type, [self.line(self.shelf, 1, lot="")]),
                    "LOT_REQUIRED",
                )
        self.assertEqual((self.balance(self.shelf, ""), self.balance(self.cabinet, "")), (2, 1))


class QuarantineTests(LotCase):
    def setUp(self):
        super().setUp()
        self.quarantine = self.location("Synthetic quarantine bin", kind="QUARANTINE")

    def test_stock_that_is_not_expired_leaves_quarantine_by_a_transfer_with_adjust_there(self):
        self.post("RECEIPT", [self.line(self.quarantine, 5)])
        out = [self.line(self.quarantine, 2, destination_location_id=self.shelf)]
        self.allow("manage_stock", self.quarantine)
        self.allow("manage_stock", self.shelf)
        # Manage stock at both ends is not enough to release stock from quarantine (LOT-3).
        with self.assertRaises(CommandDenied):
            self.post("TRANSFER", out, actor=self.supervisor)
        self.allow("adjust", self.shelf)
        with self.assertRaises(CommandDenied):
            self.post("TRANSFER", out, actor=self.supervisor)
        self.allow("adjust", self.quarantine)
        self.post("TRANSFER", out, actor=self.supervisor)
        self.assertEqual((self.balance(self.quarantine), self.balance(self.shelf)), (3, 2))
        # Moving stock into quarantine needs manage stock at both ends only (MOV-7).
        self.post(
            "TRANSFER",
            [self.line(self.shelf, 1, destination_location_id=self.quarantine)],
            actor=self.supervisor,
        )
        # Quarantined stock is never withdrawn, whoever asks.
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.quarantine, 1)]), "LOCATION_QUARANTINED"
        )
        denied = AuditEvent.objects.filter(action="LEDGER_POST", outcome="DENIED")
        self.assertEqual(denied.count(), 2)

    def test_quarantine_filter_is_permission_filtered_and_applied_before_the_limit(self):
        self.post("RECEIPT", [self.line(self.shelf, 2, lot="ORDINARY")])
        self.post("RECEIPT", [self.line(self.quarantine, 3, lot="QUARANTINE")])

        groups, more = stock.stock_groups(self.admin, limit=1, quarantine_only=True)

        self.assertFalse(more)
        self.assertEqual(
            [(group.location.pk, group.lot) for group in groups],
            [(self.quarantine, "QUARANTINE")],
        )

    def test_expired_stock_in_quarantine_leaves_only_by_disposition(self):
        yesterday = self.dated(-1, "OLD")
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 3, **yesterday)],
            effective_at=timezone.now() - datetime.timedelta(days=2),
            reason="Synthetic receipt entered late",
        )
        # LOT-3: expired stock may be moved to a quarantine location, and nowhere else.
        self.post(
            "TRANSFER",
            [self.line(self.shelf, 3, destination_location_id=self.quarantine, **yesterday)],
        )
        second = self.location("Synthetic second quarantine bin", kind="QUARANTINE")
        for destination in (self.shelf, second):
            with self.subTest(destination=destination):
                self.assertEqual(
                    self.refused(
                        "TRANSFER",
                        [
                            self.line(
                                self.quarantine, 1, destination_location_id=destination, **yesterday
                            )
                        ],
                    ),
                    "STOCK_EXPIRED",
                )
        self.post("DISPOSITION", [self.line(self.quarantine, 3, **yesterday)])
        self.assertEqual(self.balance(self.quarantine, **_key(yesterday)), 0)


def _key(values):
    return {"lot": values["lot"], "expiry": values["expiry"]}


class UsabilityTests(LotCase):
    def test_stock_is_usable_through_its_date_in_the_agencys_time_zone(self):
        expiry = datetime.date(2030, 1, 31)
        for today, expired in (
            (datetime.date(2030, 1, 30), False),
            (expiry, False),
            (datetime.date(2030, 2, 1), True),
        ):
            with self.subTest(today=today):
                self.assertEqual(stock.is_expired(expiry, today), expired)
        self.assertFalse(stock.is_expired(None, datetime.date(2100, 1, 1)))
        # The date is the agency's (TIME-5): noon UTC on 31 January is already 1 February at
        # UTC+14, and still 31 January at UTC-10.
        noon = datetime.datetime(2030, 1, 31, 12, tzinfo=datetime.UTC)
        ahead = Organization(name="Ahead", station_zone="Pacific/Kiritimati")
        behind = Organization(name="Behind", station_zone="Pacific/Honolulu")
        self.assertEqual(stock.agency_today(ahead, noon), datetime.date(2030, 2, 1))
        self.assertEqual(stock.agency_today(behind, noon), expiry)

    def test_expired_held_in_quarantine_or_in_transit_stock_is_not_usable(self):
        today = datetime.date(2030, 1, 31)
        cases = (
            (None, "ORDINARY", ()),
            (today, "ORDINARY", ()),
            (datetime.date(2030, 1, 30), "ORDINARY", ("EXPIRED",)),
            (today, "QUARANTINE", ("QUARANTINED",)),
            (None, "IN_TRANSIT", ("IN_TRANSIT",)),
            (datetime.date(2030, 1, 30), "QUARANTINE", ("EXPIRED", "QUARANTINED")),
        )
        for expiry, kind, reasons in cases:
            with self.subTest(expiry=expiry, kind=kind):
                self.assertEqual(
                    stock.unusable_reasons(expiry=expiry, location_kind=kind, today=today),
                    reasons,
                )

    def test_usable_quantity_counts_only_usable_stock_but_expired_stock_is_still_counted(self):
        quarantine = self.location("Synthetic quarantine bin", kind="QUARANTINE")
        soon, later = self.dated(0, "SOON"), self.dated(30, "LATER")
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 4, **soon),
                self.line(self.cabinet, 6, **later),
                self.line(quarantine, 5, **later),
            ],
        )
        today = self.today()
        tomorrow = today + datetime.timedelta(days=1)
        self.assertEqual(stock.usable_quantity(self.org, item_id=self.item_id, today=today), 10)
        # From tomorrow, SOON is expired: still on the shelf and counted, but not usable.
        self.assertEqual(stock.usable_quantity(self.org, item_id=self.item_id, today=tomorrow), 6)
        self.assertEqual(
            sum(
                StockBalance.objects.filter(item_id=self.item_id).values_list("quantity", flat=True)
            ),
            15,
        )
        groups, more = stock.stock_groups(self.admin, item_id=self.item_id, today=tomorrow)
        self.assertFalse(more)
        self.assertEqual(
            [(g.location.name, g.lot, g.quantity, g.reasons) for g in groups],
            [
                ("Synthetic cabinet", "LATER", 6, ()),
                ("Synthetic quarantine bin", "LATER", 5, ("QUARANTINED",)),
                ("Synthetic supply shelf", "SOON", 4, ("EXPIRED",)),
            ],
        )


class StockGroupTests(LotCase):
    def test_groups_are_kept_apart_by_lot_and_date_and_shown_only_where_viewable(self):
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 1, lot="B", expiry=LATER),
                self.line(self.shelf, 2, lot="A", expiry=LATER),
                self.line(self.shelf, 3, lot="A", expiry="2029-06-30"),
                self.line(self.shelf, 4, lot="", expiry=LATER),
                self.line(self.cabinet, 5, lot="CAB", expiry=LATER),
            ],
        )
        groups, _more = stock.stock_groups(self.admin)
        self.assertEqual(
            [(g.location.name, g.lot, str(g.expiry), g.quantity) for g in groups],
            [
                ("Synthetic cabinet", "CAB", LATER, 5),
                # Soonest date first, then lot; two lots or dates are never merged (LOT-2).
                ("Synthetic supply shelf", "A", "2029-06-30", 3),
                ("Synthetic supply shelf", "", LATER, 4),
                ("Synthetic supply shelf", "A", LATER, 2),
                ("Synthetic supply shelf", "B", LATER, 1),
            ],
        )
        # IAZ-5: groups at locations without view stock are absent.
        self.assertEqual(stock.stock_groups(self.supervisor), ([], False))
        self.allow("view_stock", self.shelf)
        visible, _more = stock.stock_groups(self.supervisor)
        self.assertEqual({g.location.name for g in visible}, {"Synthetic supply shelf"})
        self.assertEqual(stock.stock_groups(self.supervisor, location_id=self.cabinet), ([], False))
        # An empty group is not shown, and the list is bounded.
        self.post("WITHDRAWAL", [self.line(self.shelf, 1, lot="B", expiry=LATER)])
        self.assertNotIn("B", [g.lot for g in stock.stock_groups(self.admin)[0]])
        limited, more = stock.stock_groups(self.admin, limit=2)
        self.assertEqual((len(limited), more), (2, True))


class StockPageTests(LotCase):
    def call(self, user, data=None):
        request = RequestFactory().get("/inventory/stock/", data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return stock_list(request)

    def test_the_page_needs_view_stock_somewhere_and_a_refusal_is_audited(self):
        response = self.call(self.supervisor)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_STOCK", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.allow("view_stock", self.shelf)
        self.assertEqual(self.call(self.supervisor).status_code, 200)

    def test_the_page_shows_groups_their_status_and_only_viewable_locations(self):
        quarantine = self.location("Synthetic quarantine bin", kind="QUARANTINE")
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 4, lot="SHELF-LOT"),
                self.line(self.cabinet, 6, lot="CABINET-LOT"),
                self.line(quarantine, 2, lot="HELD-LOT"),
            ],
        )
        page = self.call(self.admin)
        for text in ("SHELF-LOT", "CABINET-LOT", "HELD-LOT", "Not usable: In quarantine"):
            self.assertContains(page, text)
        self.assertContains(page, "10 each usable of 12 each shown")
        self.allow("view_stock", self.shelf)
        own = self.call(self.supervisor)
        self.assertContains(own, "SHELF-LOT")
        self.assertNotContains(own, "CABINET-LOT")
        self.assertNotContains(own, "Synthetic cabinet")
        # A location the user may not view is ignored as a filter, never shown.
        filtered = self.call(self.supervisor, {"location": self.cabinet})
        self.assertContains(filtered, "SHELF-LOT")
        self.assertNotContains(filtered, "CABINET-LOT")
        other = self.create_item(internal_id="GLV-2", name="Synthetic second glove")
        self.post("RECEIPT", [self.line(self.shelf, 1, item_id=other, lot="OTHER-LOT")])
        only = self.call(self.admin, {"item": other})
        self.assertContains(only, "OTHER-LOT")
        self.assertNotContains(only, "SHELF-LOT")
        self.assertEqual(self.call(self.admin, {"item": "not-an-id"}).status_code, 200)
