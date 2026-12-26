"""The Inventory dashboard's figures and page (IRP-2, IAZ-5, issue #791)."""

import datetime
import re
from unittest import mock

from django.db import DatabaseError
from django.test import RequestFactory

from cya.core.expiry_warnings import INVENTORY as WARNINGS
from cya.core.expiry_warnings import set_expiry_warnings
from cya.inventory import dashboard, dashboard_data, holds, stock
from cya.inventory.home_views import home
from cya.inventory.stock_views import stock_list
from cya.inventory.tests.test_counts import CountCase
from cya.inventory.tests.test_thresholds import ThresholdCase
from cya.inventory.tests.test_two_stage_transfers import TwoStageCase
from cya.inventory.threshold_views import threshold_list
from cya.routing.modules import INVENTORY, test_agency_modules

EVERYTHING = {flag: True for flag, _build in dashboard_data._CARDS.values()}


class CardCase(ThresholdCase):
    def warn_within_seven_days(self):
        with test_agency_modules({INVENTORY}):
            set_expiry_warnings(scope=WARNINGS, days=[7], **self.context(self.admin))

    def cards(self, key, user=None, permissions=EVERYTHING):
        found = dashboard_data.widget_cards(user or self.admin, permissions, key)
        return [(card.value, card.label) for card in found]

    def urls(self, key):
        return [card.url for card in dashboard_data.widget_cards(self.admin, EVERYTHING, key)]

    def page(self, view=home, user=None, path="/inventory/"):
        request = RequestFactory().get(path)
        request.cya_user = user or self.admin
        with test_agency_modules({INVENTORY}):
            return view(request)


class FigureTests(CardCase):
    def test_empty_figures_are_zero_and_say_what_they_count(self):
        self.assertEqual(self.cards("stock_levels"), [("0", "items in stock")])
        self.assertEqual(
            self.cards("expiry"),
            [("0", "expired stock groups"), ("0", "soon-to-expire stock groups")],
        )
        self.assertEqual(self.cards("counts"), [("0", "open counts")])
        self.assertEqual(self.cards("discrepancies"), [("0", "open discrepancies")])
        self.assertEqual(
            self.cards("transfers"),
            [("0", "transfers in transit"), ("0", "deliveries for you to receive")],
        )
        self.assertEqual(self.cards("finance"), [("0.00", "stock value")])

    def test_expired_and_expiring_stock_are_counted_apart_and_open_their_own_lists(self):
        self.warn_within_seven_days()
        self.receive(self.shelf, 1, **self.dated(3, "SOON"))
        self.receive(self.shelf, 1, **self.dated(0, "TODAY"))
        self.receive(self.shelf, 1)
        self.receive(self.shelf, 1, **self.dated(2, "PAST"))
        later = self.today() + datetime.timedelta(days=3)
        with mock.patch.object(stock, "agency_today", return_value=later):
            self.assertEqual(
                self.cards("expiry"),
                [("2", "expired stock groups"), ("1", "soon-to-expire stock group")],
            )
            expired, _more = stock.stock_groups(self.admin, expiry="expired")
            expiring, _more = stock.stock_groups(self.admin, expiry="expiring")
            both, _more = stock.stock_groups(self.admin, expiry="attention")
        self.assertEqual({group.lot for group in expired}, {"PAST", "TODAY"})
        self.assertEqual({group.lot for group in expiring}, {"SOON"})
        self.assertEqual({group.lot for group in both}, {"PAST", "TODAY", "SOON"})
        self.assertEqual(
            self.urls("expiry"),
            ["/inventory/stock/?expiry=expired", "/inventory/stock/?expiry=expiring"],
        )
        response = self.page(stock_list, path="/inventory/stock/?expiry=expiring")
        self.assertContains(response, '<option value="expiring" selected>')

    def test_a_figure_is_a_full_count_past_the_page_bound(self):
        self.warn_within_seven_days()
        for number in range(4):
            self.receive(self.shelf, 1, **self.dated(3, f"LOT{number}"))
        groups, more = stock.stock_groups(self.admin, limit=2, expiry="expiring")
        self.assertEqual((len(groups), more), (2, True))
        self.assertEqual(stock.count_groups(self.admin, expiry="expiring"), 4)

    def test_figures_leave_out_locations_the_viewer_may_not_see(self):
        self.warn_within_seven_days()
        self.receive(self.shelf, 1, **self.dated(3, "SEEN"))
        self.receive(self.cabinet, 1, **self.dated(3, "UNSEEN"))
        self.allow("view_stock", self.shelf)
        self.assertEqual(
            self.cards("expiry", self.supervisor)[1], ("1", "soon-to-expire stock group")
        )
        self.assertEqual(self.cards("stock_levels", self.crew), [("0", "items in stock")])

    def test_a_widget_without_its_permission_has_no_figure(self):
        for key in dashboard_data._CARDS:
            with self.subTest(key):
                self.assertEqual(self.cards(key, permissions={}), [])

    def test_thresholds_are_counted_by_status_and_out_of_stock(self):
        self.put(minimum=5)
        self.put(minimum=2, target=9, location_id=self.cabinet)
        self.receive(self.cabinet, 4)
        self.assertEqual(
            self.cards("replenishment"),
            [
                ("1", "threshold out of stock"),
                ("1", "threshold below minimum"),
                ("1", "threshold below target"),
            ],
        )
        response = self.page(threshold_list, path="/inventory/thresholds/?status=OUT_OF_STOCK")
        self.assertContains(response, '<option value="OUT_OF_STOCK" selected>')
        self.assertEqual(
            [str(state.threshold.location_id) for state in self.listed("OUT_OF_STOCK")],
            [str(self.shelf)],
        )

    def listed(self, status):
        with mock.patch("cya.inventory.threshold_views.render") as render:
            self.page(threshold_list, path=f"/inventory/thresholds/?status={status}")
        return render.call_args.args[2]["states"]

    def test_an_unknown_cost_is_not_shown_as_zero(self):
        self.receive(self.shelf, 2)
        (card,) = dashboard_data.widget_cards(self.admin, EVERYTHING, "finance")
        self.assertEqual((card.value, card.note), ("Unknown", "2 units with an unknown cost"))
        self.receive(self.shelf, 3, lot="L2", unit_cost="2.50")
        (card,) = dashboard_data.widget_cards(self.admin, EVERYTHING, "finance")
        self.assertEqual(
            (card.value, card.label, card.note),
            ("7.50", "known stock value", "2 units with an unknown cost"),
        )

    def test_free_stock_is_worth_zero(self):
        self.receive(self.shelf, 2, unit_cost="0")
        self.assertEqual(self.cards("finance"), [("0.00", "stock value")])

    def test_released_holds_are_not_counted(self):
        def place():
            return self.invoke(
                holds.place_hold,
                target_kind="ITEM",
                scope="AGENCY",
                item_id=self.item_id,
                reason="Synthetic hold",
            ).body["hold_ids"][0]

        released = place()
        self.assertEqual(self.cards("quarantine_holds")[1], ("1", "active hold"))
        self.invoke(holds.release_hold, hold_id=released, reason="Synthetic release")
        self.assertEqual(self.cards("quarantine_holds")[1], ("0", "active holds"))
        place()
        self.assertEqual(self.cards("quarantine_holds")[1], ("1", "active hold"))
        # View stock is needed to see a hold (IAZ-5).
        self.assertEqual(self.cards("quarantine_holds", self.crew)[1], ("0", "active holds"))


class TransferFigureTests(TwoStageCase):
    def test_a_receiver_counts_a_delivery_they_may_not_otherwise_see(self):
        def figures(user):
            found = dashboard_data.widget_cards(user, EVERYTHING, "transfers")
            return [card.value for card in found]

        self.dispatched()
        self.assertEqual(figures(self.admin), ["1", "1"])
        self.assertEqual(figures(self.receiver), ["0", "1"])
        self.assertEqual(figures(self.crew), ["0", "0"])


class CountFigureTests(CountCase):
    def test_only_open_counts_at_viewable_locations_are_counted(self):
        def figure(user):
            (card,) = dashboard_data.widget_cards(user, EVERYTHING, "counts")
            return card.value

        self.stock(2)
        self.stock(2, self.cabinet)
        self.open()
        self.open(location_id=self.cabinet)
        self.allow("view_stock", self.shelf)
        self.assertEqual((figure(self.admin), figure(self.supervisor)), ("2", "1"))
        self.assertEqual(figure(self.crew), "0")


class PageTests(CardCase):
    def test_the_five_everyday_actions_are_buttons_and_the_rest_are_under_more(self):
        body = self.page().content.decode()
        shown, more = body.split("More actions", 1)
        labels = [action.label for action in dashboard.QUICK_ACTIONS]
        self.assertEqual(
            labels[: dashboard.QUICK_ACTIONS_SHOWN],
            ["Receive stock", "Issue stock", "Start a transfer", "Scan a code", "Spot count"],
        )
        for label in labels[: dashboard.QUICK_ACTIONS_SHOWN]:
            self.assertRegex(shown, rf"</svg>\s*{label}</a>")
        self.assertRegex(more, r"</svg>\s*Place a hold</a>")

    def test_every_card_is_a_link_with_its_figure(self):
        body = self.page().content.decode()
        tiles = re.findall(r'<li class="home-tile">(.*?)</li>', body, re.S)
        self.assertGreater(len(tiles), 8)
        for tile in tiles:
            self.assertRegex(tile, r'^<a class="home-tile-link" href="/inventory/[^"]*">')
            self.assertRegex(tile, r'home-tile-value tabular">[^<]+</span>')

    def test_one_failed_figure_leaves_the_others_and_its_list_reachable(self):
        with (
            mock.patch.object(
                dashboard_data.discrepancies, "visible_discrepancies", side_effect=DatabaseError
            ),
            self.assertLogs("cya.inventory.home_views", "ERROR"),
        ):
            response = self.page()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Some dashboard summaries are temporarily unavailable.")
        self.assertRegex(
            response.content.decode(),
            r'href="/inventory/discrepancies/"><span class="home-tile-value tabular">Unavailable<',
        )
        self.assertContains(response, "items in stock")

    def test_a_hidden_widget_is_not_read(self):
        layout = {
            "order": list(dashboard.WIDGET_BY_KEY),
            "hidden": ["finance"],
        }
        with (
            mock.patch("cya.inventory.dashboard_preferences.get_layout", return_value=layout),
            mock.patch.object(dashboard_data.costs, "valuation") as valuation,
        ):
            response = self.page()
        valuation.assert_not_called()
        self.assertNotContains(response, "stock value")
