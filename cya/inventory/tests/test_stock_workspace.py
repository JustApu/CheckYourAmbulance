"""The stock page's grouping, filters, totals and paging (issue #792)."""

import re
from unittest import mock

from django.test import RequestFactory

from cya.inventory import catalog, stock_workspace
from cya.inventory.models import CatalogItem
from cya.inventory.stock_views import stock_list
from cya.inventory.tests.test_holds import HoldCase
from cya.inventory.tests.test_thresholds import ThresholdCase
from cya.inventory.tests.test_two_stage_transfers import TwoStageCase
from cya.routing.modules import INVENTORY, test_agency_modules


class WorkspaceCase(ThresholdCase):
    def item(self, name, category="", **extra):
        extra.setdefault("internal_id", "SKU-" + name.upper().replace(" ", "-"))
        return self.create_item(name=name, category=category, **extra)

    def build(self, user=None, **filters):
        return stock_workspace.build(user or self.admin, stock_workspace.Filters(**filters))

    def listed(self, user=None, **filters):
        """``{section: [(item, usable, total)]}``"""
        return {
            section.label: [(row.item.name, row.usable, row.total) for row in section.items]
            for section in self.build(user, **filters).sections
        }

    def names(self, user=None, **filters):
        return [name for rows in self.listed(user, **filters).values() for name, _u, _t in rows]

    def open(self, user=None, **query):
        request = RequestFactory().get("/inventory/stock/", query)
        request.cya_user = user or self.admin
        with test_agency_modules({INVENTORY}):
            return stock_list(request)


class GroupingTests(WorkspaceCase):
    def test_items_are_listed_once_under_their_category_and_uncategorized_last(self):
        bandage = self.item("Synthetic bandage", "Dressings")
        airway = self.item("Synthetic airway", "Airway")
        loose = self.item("Synthetic loose thing")
        for item in (bandage, airway, loose):
            self.receive(self.shelf, 2, item_id=item)
            self.receive(self.cabinet, 3, item_id=item)
        found = self.listed()
        labels = list(found)
        self.assertLess(labels.index("Airway"), labels.index("Dressings"))
        self.assertEqual(labels[-1], "Uncategorized")
        self.assertEqual(found["Dressings"], [("Synthetic bandage", 5, 5)])

    def test_variants_are_under_their_item_and_its_total_adds_them(self):
        gowns = self.item("Synthetic gown", "Gowns")
        small = self.add_variant(gowns, "GWN-S", {"Size": "S"})
        large = self.add_variant(gowns, "GWN-L", {"Size": "L"})
        self.receive(self.shelf, 2, item_id=gowns, variant_id=small)
        self.receive(self.shelf, 7, item_id=gowns, variant_id=large)
        (section,) = self.build(item=gowns).sections
        (row,) = section.items
        self.assertEqual((row.total, row.usable, row.location_count), (9, 9, 1))
        self.assertEqual(
            [(found.variant.attributes, len(found.groups)) for found in row.variants],
            [({"Size": "L"}, 1), ({"Size": "S"}, 1)],
        )

    def test_grouping_by_location_counts_each_item_at_each_location(self):
        self.receive(self.shelf, 2)
        self.receive(self.cabinet, 3)
        page = self.build(view="location")
        self.assertEqual(page.count, 2)
        self.assertEqual(
            [(section.label, section.items[0].total) for section in page.sections],
            [("Synthetic cabinet", 3), ("Synthetic supply shelf", 2)],
        )


class FilterTests(WorkspaceCase):
    def test_filters_combine(self):
        mask = self.item("Synthetic mask", "Airway", alternate_names=["Oxygen face piece"])
        tube = self.item("Synthetic tube", "Airway")
        self.receive(self.shelf, 1, item_id=mask, lot="MASKLOT")
        self.receive(self.cabinet, 1, item_id=mask)
        self.receive(self.shelf, 1, item_id=tube)
        self.receive(self.shelf, 1)
        airway = stock_workspace.category_value("Airway")
        self.assertEqual(self.names(category=airway), ["Synthetic mask", "Synthetic tube"])
        self.assertEqual(self.names(category=airway, q="oxygen"), ["Synthetic mask"])
        self.assertEqual(self.names(q="masklot"), ["Synthetic mask"])
        self.assertEqual(
            self.listed(category=airway, q="mask", location=self.cabinet),
            {"Airway": [("Synthetic mask", 1, 1)]},
        )
        self.assertEqual(self.names(category=airway, location=self.cabinet, q="tube"), [])

    def test_a_location_filter_includes_the_locations_beneath_it(self):
        bin_id = self.child("Synthetic bin", self.shelf)
        self.receive(bin_id, 4)
        self.receive(self.cabinet, 5)
        (rows,) = self.listed(location=self.shelf).values()
        self.assertEqual(rows[0][1:], (4, 4))
        self.assertIn(
            (bin_id, "Synthetic supply shelf › Synthetic bin"),
            stock_workspace.locations(self.admin),
        )

    def test_an_internal_id_is_searched_only_with_catalog_access(self):
        hidden = self.item("Synthetic splint", internal_id="ZZQ-77")
        self.receive(self.shelf, 1, item_id=hidden)
        self.allow("view_stock", self.shelf)
        self.assertEqual(self.names(q="ZZQ-77"), ["Synthetic splint"])
        self.assertEqual(self.names(self.supervisor, q="ZZQ-77"), [])
        self.assertEqual(self.names(self.supervisor, q="splint"), ["Synthetic splint"])

    def test_items_without_stock_can_be_found(self):
        empty = self.item("Synthetic empty thing", "Airway")
        retired = self.item("Synthetic retired thing")
        self.invoke(catalog.set_item_active, item_id=retired, revision=1, active=False)
        self.receive(self.shelf, 1)
        self.assertNotIn("Synthetic empty thing", self.names())
        self.assertIn("Synthetic empty thing", self.names(availability="none"))
        self.assertNotIn("Synthetic retired thing", self.names(availability="none"))
        stocked = CatalogItem.objects.get(pk=self.item_id).name
        self.assertNotIn(stocked, self.names(availability="none"))
        both = self.names(availability="all")
        self.assertIn(stocked, both)
        self.assertIn("Synthetic empty thing", both)
        page = self.open(item=empty, availability="all")
        self.assertContains(page, "No stock at the locations you may view")

    def test_a_threshold_filter_also_finds_items_with_nothing_left(self):
        self.put(minimum=5)
        self.assertEqual(self.names(), [])
        name = CatalogItem.objects.get(pk=self.item_id).name
        self.assertEqual(self.names(threshold="OUT_OF_STOCK"), [name])
        self.assertEqual(self.names(threshold="BELOW_MINIMUM"), [name])
        self.receive(self.shelf, 1)
        self.assertEqual(self.build().sections[0].items[0].warnings, ("below minimum",))
        self.receive(self.shelf, 6)
        self.assertEqual(self.names(threshold="BELOW_MINIMUM"), [])

    def test_unknown_filter_values_are_ignored(self):
        self.receive(self.shelf, 1)
        response = self.open(
            category="x", location="x", expiry="x", threshold="x", item="x", view="x", page="-3"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "1 item.")
        self.assertNotContains(response, "Clear filters")

    def test_items_without_stock_are_grouped_by_category_and_the_page_says_so(self):
        self.item("Synthetic empty thing", "Airway")
        self.receive(self.shelf, 1)
        for availability in ("none", "all"):
            with self.subTest(availability=availability):
                response = self.open(view="location", availability=availability)
                self.assertContains(response, "<h2>Airway</h2>", html=True)
                self.assertContains(response, "grouped by category")
                self.assertContains(response, '<option value="category" selected>')
        self.assertNotContains(self.open(view="location"), "grouped by category")


class UsabilityFilterTests(HoldCase):
    def found(self, availability):
        page = stock_workspace.build(self.admin, stock_workspace.Filters(availability=availability))
        return [(row.usable, row.total) for section in page.sections for row in section.items]

    def test_held_stock_is_not_usable(self):
        self.post("RECEIPT", [self.line(self.shelf, 4), self.line(self.shelf, 6, lot="L2")])
        self.assertEqual((self.found("usable"), self.found("unusable")), ([(10, 10)], []))
        self.place(target_kind="LOT", lot="L2")
        self.assertEqual((self.found("usable"), self.found("unusable")), ([(4, 4)], [(0, 6)]))

    def test_too_much_stock_to_judge_asks_for_a_narrower_filter(self):
        self.post("RECEIPT", [self.line(self.shelf, 4), self.line(self.shelf, 6, lot="L2")])
        for query in ({}, {"availability": "usable"}, {"view": "location"}):
            request = RequestFactory().get("/inventory/stock/", query)
            request.cya_user = self.admin
            with (
                test_agency_modules({INVENTORY}),
                mock.patch.object(stock_workspace, "MAX_JUDGED", 1),
            ):
                response = stock_list(request)
            self.assertContains(
                response, "Search, or choose a location or a category", status_code=400
            )


class ScopeTests(WorkspaceCase):
    def test_counts_totals_and_choices_leave_out_what_the_viewer_may_not_see(self):
        other = self.item("Synthetic unseen thing", "Airway")
        self.receive(self.shelf, 2)
        self.receive(self.cabinet, 5)
        self.receive(self.cabinet, 5, item_id=other)
        self.allow("view_stock", self.shelf)
        page = self.build(self.supervisor)
        self.assertEqual((page.count, page.sections[0].items[0].total), (1, 2))
        self.assertEqual(
            stock_workspace.locations(self.supervisor), [(self.shelf, "Synthetic supply shelf")]
        )
        response = self.open(self.supervisor, view="location")
        self.assertNotContains(response, "Synthetic cabinet")

    def test_a_parent_the_viewer_may_not_see_is_not_named(self):
        bin_id = self.child("Synthetic bin", self.shelf)
        self.allow("view_stock", bin_id)
        self.assertEqual(stock_workspace.locations(self.supervisor), [(bin_id, "Synthetic bin")])

    def test_actions_follow_the_permissions_at_the_location(self):
        self.receive(self.shelf, 2)
        self.allow("view_stock", self.shelf)
        page = self.open(self.supervisor)
        for label in ("Issue", "Transfer", "Receive more", "Dispose", "Count", "Hold"):
            self.assertNotContains(page, f">{label}</a>")
        self.allow("withdraw", self.shelf)
        response = self.open(self.supervisor)
        self.assertContains(response, ">Issue</a>")
        self.assertNotContains(response, ">Transfer</a>")
        self.assertContains(self.open(), ">Hold</a>")


class PagingTests(WorkspaceCase):
    def test_pages_keep_the_filters_and_cover_every_item_once(self):
        for number in range(5):
            item = self.item(f"Synthetic thing {number}", "Airway")
            self.receive(self.shelf, 1, item_id=item)
        with mock.patch.object(stock_workspace, "PAGE_ITEMS", 2):
            seen = []
            for number in (1, 2, 3):
                page = self.build(q="thing", page=number)
                self.assertEqual((page.count, page.pages, page.number), (5, 3, number))
                seen += [row.item.name for section in page.sections for row in section.items]
            self.assertEqual(seen, [f"Synthetic thing {number}" for number in range(5)])
            self.assertEqual(self.build(q="thing", page=99).number, 3)
            response = self.open(q="thing", page=2)
        body = response.content.decode()
        self.assertRegex(body, r'rel="prev" href="/inventory/stock/\?q=thing"')
        self.assertRegex(body, r'rel="next" href="/inventory/stock/\?q=thing&amp;page=3"')

    def test_the_number_of_queries_does_not_grow_with_the_items(self):
        def add(names):
            for name in names:
                self.receive(self.shelf, 1, item_id=self.item(name, "Airway"))

        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def queries():
            with CaptureQueriesContext(
                connection,
            ) as found:
                self.open()
            return len(found)

        add(["Synthetic one", "Synthetic two"])
        before = queries()
        add([f"Synthetic more {number}" for number in range(6)])
        self.assertEqual(queries(), before)

    def test_a_long_item_lists_its_first_groups_and_counts_them_all(self):
        for number in range(4):
            self.receive(self.shelf, 1, lot=f"LOT{number}")
        with mock.patch.object(stock_workspace, "SHOWN_GROUPS", 3):
            response = self.open()
        self.assertContains(response, "4 usable of 4")
        self.assertContains(response, "1 more stock group of this item is counted above")
        self.assertEqual(len(re.findall(r"<td>LOT\d</td>", response.content.decode())), 3)


class InTransitTests(TwoStageCase):
    def test_stock_in_transit_offers_no_action(self):
        self.dispatched()
        page = stock_workspace.build(self.admin, stock_workspace.Filters())
        (row,) = page.sections[0].items
        self.assertEqual((row.usable, row.total), (0, 4))
        self.assertEqual(row.warnings, ("4 in transit",))
        self.assertEqual(row.variants[0].groups[0][2], [])
