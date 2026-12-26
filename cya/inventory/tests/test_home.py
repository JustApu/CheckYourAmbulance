"""Inventory landing-page navigation, grouping and permission visibility (issue #717)."""

import re
from unittest.mock import patch

from django.db import DatabaseError
from django.template.loader import render_to_string
from django.test import RequestFactory

from cya.inventory.commands import create_location, retire_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.home_views import INVENTORY_GROUPS, INVENTORY_LINKS
from cya.inventory.home_views import home as inventory_home
from cya.inventory.location_management import LocationTreeTooLarge
from cya.inventory.tests.test_catalog import CatalogCase
from cya.routing.modules import INVENTORY, test_agency_modules


class InventoryHomePageTests(CatalogCase):
    def page(self, user):
        request = RequestFactory().get("/inventory/")
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            response = inventory_home(request)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def groups(self, html):
        return re.findall(
            r'<section class="admin-group" aria-labelledby="admin-group-([\w-]+)">'
            r'\s*<h2 id="admin-group-\1">([^<]+)</h2>(.*?)</section>',
            html,
            re.S,
        )

    def titles(self, html):
        return {
            key: re.findall(r'<span class="admin-card-title">([^<]+)</span>', body)
            for key, _label, body in self.groups(html)
        }

    def test_groups_follow_the_inventory_workflow(self):
        html = self.page(self.admin)
        self.assertEqual(
            [(key, label) for key, label, _body in self.groups(html)],
            [
                ("movement", "Stock and movement"),
                ("control", "Stock control and safety"),
                ("replenishment", "Replenishment"),
                ("reporting", "Reporting"),
                ("property", "Accountable property"),
                ("administration", "Administration"),
            ],
        )
        self.assertEqual(
            self.titles(html),
            {
                "movement": [
                    "Stock",
                    "Receiving",
                    "Withdrawals",
                    "Transfers",
                    "Returns",
                    "Dispositions",
                    "Scan a code",
                    "Labels",
                ],
                "control": ["Counts", "Discrepancies", "Holds", "Recall trace"],
                "replenishment": ["Thresholds", "Replenishment"],
                "reporting": ["Stock value", "Inventory reports", "Inventory export"],
                "property": [
                    "Property",
                    "Find property",
                    "Property audits",
                    "Property recovery",
                    "Entitlements",
                    "My property",
                    "Property incidents",
                    "Recipients",
                ],
                "administration": [
                    "Storage locations",
                    "Catalog",
                    "Suppliers",
                    "Receipt types",
                    "Return policies",
                    "Withdrawal destinations",
                    "Disposition reasons",
                    "Property confirmations",
                    "Eligibility groups",
                    "Issuance templates",
                    "Property conditions",
                    "Backdating window",
                    "Archive and legal holds",
                    "Inventory import",
                    "Manage Inventory access",
                ],
            },
        )

    def test_every_landing_entry_appears_in_exactly_one_group(self):
        grouped = [name for _key, _label, _summary, names in INVENTORY_GROUPS for name in names]
        self.assertEqual(len(grouped), len(set(grouped)))
        self.assertEqual(set(grouped), {name for name, *_rest in INVENTORY_LINKS})

    def test_landing_uses_shared_cards_wide_layout_and_no_placeholder(self):
        html = self.page(self.admin)
        self.assertIn('<main id="main" tabindex="-1" class="main-wide">', html)
        self.assertIn('<ul class="admin-cards">', html)
        self.assertIn('class="admin-card"', html)
        self.assertNotIn("Inventory is enabled", html)
        self.assertNotIn("Inventory tools will appear here as they are added", html)

    def test_shared_cards_keep_responsive_grid_and_48px_targets(self):
        css = render_to_string("shell/shell.css")
        grid = re.search(r"\.admin-cards \{[^}]*\}", css).group(0)
        self.assertIn("display: grid", grid)
        self.assertIn("minmax(min(100%, 16rem), 1fr)", grid)
        card = re.search(r"\.admin-card \{ display: flex[^}]*\}", css).group(0)
        self.assertIn("min-height: 48px", card)

    def test_groups_without_a_permitted_entry_are_omitted(self):
        titles = self.titles(self.page(self.crew))
        self.assertEqual(list(titles), ["property"])
        self.assertEqual(titles["property"], ["My property", "Property incidents"])

    def test_storage_locations_card_matches_scoped_page_access(self):
        location_id = self.invoke(
            create_location, name="Synthetic managed storage shelf", kind="ORDINARY"
        ).body["location_id"]
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="manage_storage",
                location_id=location_id,
                effect="ALLOW",
                **self.context(self.admin),
            )
        self.assertIn(
            "Storage locations", self.titles(self.page(self.supervisor))["administration"]
        )

    def test_inventory_home_fails_closed_if_permission_lookup_errors(self):
        request = RequestFactory().get("/inventory/")
        request.cya_user = self.admin
        with (
            test_agency_modules({INVENTORY}),
            patch("cya.inventory.access.current_entries", side_effect=DatabaseError),
        ):
            response = inventory_home(request)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Storage locations")

    def test_large_location_tree_does_not_hide_other_inventory_cards(self):
        location_id = self.invoke(
            create_location, name="Large tree managed shelf", kind="ORDINARY"
        ).body["location_id"]
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="manage_storage",
                location_id=location_id,
                effect="ALLOW",
                **self.context(self.admin),
            )
        with patch(
            "cya.inventory.location_management._location_rows",
            side_effect=LocationTreeTooLarge,
        ):
            titles = self.titles(self.page(self.supervisor))
        self.assertIn("Storage locations", titles["administration"])
        self.assertIn("My property", titles["property"])

    def test_holds_link_follows_stock_visibility_not_adjust(self):
        location_id = self.invoke(
            create_location, name="Synthetic holds shelf", kind="ORDINARY"
        ).body["location_id"]
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="adjust",
                location_id=location_id,
                effect="ALLOW",
                **self.context(self.admin),
            )
        titles = self.titles(self.page(self.supervisor))
        self.assertIn("Dispositions", titles["movement"])
        self.assertNotIn("Holds", titles.get("control", []))

        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="view_stock",
                location_id=location_id,
                effect="ALLOW",
                **self.context(self.admin),
            )
        self.assertIn("Holds", self.titles(self.page(self.supervisor))["control"])

    def test_retired_location_grants_do_not_leave_dead_workflow_cards(self):
        location_id = self.invoke(
            create_location, name="Synthetic retired shelf", kind="ORDINARY"
        ).body["location_id"]
        with test_agency_modules({INVENTORY}):
            for permission in ("view_stock", "property", "manage_access"):
                set_inventory_grant(
                    built_in_role="SUPERVISOR",
                    permission=permission,
                    location_id=location_id,
                    effect="ALLOW",
                    **self.context(self.admin),
                )
        self.invoke(retire_location, location_id=location_id)

        titles = self.titles(self.page(self.supervisor))
        self.assertIn("Stock", titles["movement"])
        self.assertIn("Property", titles["property"])
        for label in ("Discrepancies", "Holds", "Recall trace"):
            self.assertIn(label, titles["control"])
        for label in (
            "Receiving",
            "Withdrawals",
            "Transfers",
            "Returns",
            "Dispositions",
            "Counts",
            "Thresholds",
            "Replenishment",
            "Property audits",
            "Manage Inventory access",
        ):
            with self.subTest(label=label):
                self.assertNotIn(label, titles.get("movement", []))
                self.assertNotIn(label, titles.get("control", []))
                self.assertNotIn(label, titles.get("replenishment", []))
                self.assertNotIn(label, titles.get("property", []))
                self.assertNotIn(label, titles.get("administration", []))

    def test_scan_and_label_links_follow_their_own_page_permissions(self):
        location_id = self.invoke(
            create_location, name="Synthetic navigation shelf", kind="ORDINARY"
        ).body["location_id"]
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="withdraw",
                location_id=location_id,
                effect="ALLOW",
                **self.context(self.admin),
            )
        titles = self.titles(self.page(self.supervisor))["movement"]
        self.assertIn("Scan a code", titles)
        self.assertNotIn("Labels", titles)
