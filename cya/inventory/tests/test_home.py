"""Inventory navigation: workspaces, Administration and who is offered what (issues #717, #789)."""

import re
import time
from unittest.mock import patch

from django.db import DatabaseError
from django.template.loader import render_to_string
from django.test import Client
from django.urls import reverse

from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY
from cya.authorization.custom_roles import assign_custom_role, create_custom_role
from cya.authorization.inventory_bootstrap import bootstrap_inventory_access
from cya.inventory import navigation
from cya.inventory.commands import create_location, retire_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import INVENTORY_GRANT_PERMISSIONS, INVENTORY_ROOT_PERMISSIONS
from cya.inventory.tests.test_catalog import CatalogCase
from cya.inventory.urls import urlpatterns
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
from cya.testing.agency_case import AgencyCase
from cya.testing.installed import requires_module

PROPERTY_FOR_ALL = ["My property", "Property incidents"]


def pages(user, workspace="property"):
    """The labels of ``workspace``'s pages as ``user`` is offered them; [] when it is hidden."""
    group = next(group for group in navigation.WORKSPACES if group.key == workspace)
    with test_agency_modules({INVENTORY}):
        offered = navigation.available_links(user)
    return [navigation._LINKS[name][0] for name in group.names if name in offered]


def administration(user):
    """``{group key: [page labels]}`` of the configuration pages offered to ``user``."""
    with test_agency_modules({INVENTORY}):
        groups = navigation.administration_groups(user)
    return {group["key"]: [link["label"] for link in group["links"]] for group in groups}


class NavigationTableTests(CatalogCase):
    def test_every_link_belongs_to_exactly_one_workspace_or_administration_group(self):
        groups = (*navigation.WORKSPACES, *navigation.ADMINISTRATION)
        grouped = [name for group in groups for name in group.names]
        self.assertEqual(len(grouped), len(set(grouped)))
        self.assertEqual(set(grouped), {name for name, *_rest in navigation.LINKS})

    def test_every_inventory_route_has_a_place(self):
        links = {name for name, *_rest in navigation.LINKS}
        placed = [
            *links,
            *navigation.SUBPAGES,
            *navigation.WORKSPACE_PAGES,
            *navigation.NOT_PAGES,
        ]
        self.assertEqual(len(placed), len(set(placed)))
        self.assertEqual(set(placed), {route.name for route in urlpatterns})
        self.assertLessEqual(set(navigation.SUBPAGES.values()), links)
        configuration = {name for group in navigation.ADMINISTRATION for name in group.names}
        self.assertLessEqual(set(navigation.CONFIGURED_BY), links - configuration)
        self.assertLessEqual(set(navigation.CONFIGURED_BY.values()), configuration)

    def test_workspaces_follow_the_inventory_workflow(self):
        self.assertEqual(
            [group.label for group in navigation.WORKSPACES],
            [
                "Overview",
                "Stock",
                "Transactions",
                "Stock control",
                "Replenishment",
                "Property",
                "Reports",
            ],
        )
        for workspace, expected in {
            "overview": ["Overview"],
            "stock": ["Stock", "Scan a code", "Labels"],
            "transactions": ["Receiving", "Withdrawals", "Transfers", "Returns", "Dispositions"],
            "control": ["Counts", "Discrepancies", "Holds", "Recall trace"],
            "replenishment": ["Replenishment", "Thresholds"],
            "property": [
                "Property",
                "Find property",
                "Property audits",
                "Property recovery",
                "Entitlements",
                "Recipients",
                *PROPERTY_FOR_ALL,
            ],
            "reports": ["Inventory reports", "Stock value", "Inventory export"],
        }.items():
            with self.subTest(workspace=workspace):
                self.assertEqual(pages(self.admin, workspace), expected)

    def test_configuration_is_grouped_in_administration(self):
        self.assertEqual(
            administration(self.admin),
            {
                "inventory-catalog": ["Catalog", "Suppliers"],
                "inventory-settings": [
                    "Storage locations",
                    "Receipt types",
                    "Withdrawal destinations",
                    "Disposition reasons",
                    "Backdating window",
                ],
                "inventory-property": [
                    "Eligibility groups",
                    "Issuance templates",
                    "Return policies",
                    "Property confirmations",
                    "Property conditions",
                ],
                "inventory-records": [
                    "Manage Inventory access",
                    "Inventory import",
                    "Archive and legal holds",
                ],
            },
        )
        self.assertEqual(administration(self.crew), {})

    def test_shared_cards_keep_responsive_grid_and_48px_targets(self):
        css = render_to_string("shell/shell.css")
        grid = re.search(r"\.admin-cards \{[^}]*\}", css).group(0)
        self.assertIn("display: grid", grid)
        self.assertIn("minmax(min(100%, 16rem), 1fr)", grid)
        for selector in (r"\.admin-card \{ display: flex", r"\.module-nav-row a \{ display: flex"):
            with self.subTest(selector=selector):
                self.assertIn("min-height: 48px", re.search(selector + r"[^}]*\}", css).group(0))


class NavigationPermissionTests(CatalogCase):
    def allow(self, permission, location_id=None, effect="ALLOW", role="SUPERVISOR"):
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role=role,
                permission=permission,
                location_id=location_id,
                effect=effect,
                **self.context(self.admin),
            )

    def shelf(self, name="Synthetic navigation shelf"):
        return self.invoke(create_location, name=name, kind="ORDINARY").body["location_id"]

    def test_activity_feed_uses_overview_workspace_navigation(self):
        with test_agency_modules({INVENTORY}):
            module_nav = navigation.workspace_navigation(self.admin, "inventory-activity")

        self.assertIsNotNone(module_nav)
        overview = next(item for item in module_nav["workspaces"] if item["label"] == "Overview")
        self.assertTrue(overview["current"])

    def test_without_grants_only_the_personal_property_pages_are_offered(self):
        for group in navigation.WORKSPACES:
            with self.subTest(workspace=group.key):
                expected = {"overview": ["Overview"], "property": PROPERTY_FOR_ALL}
                self.assertEqual(pages(self.crew, group.key), expected.get(group.key, []))

    def test_storage_locations_follow_scoped_page_access(self):
        self.allow("manage_storage", self.shelf())
        self.assertEqual(
            administration(self.supervisor),
            {
                "inventory-settings": ["Storage locations"],
                "inventory-records": ["Inventory import"],
            },
        )

    def test_holds_follow_stock_visibility_not_adjust(self):
        location_id = self.shelf()
        self.allow("adjust", location_id)
        self.assertEqual(pages(self.supervisor, "transactions"), ["Dispositions"])
        self.assertEqual(pages(self.supervisor, "control"), [])
        self.allow("view_stock", location_id)
        self.assertIn("Holds", pages(self.supervisor, "control"))

    def test_retired_location_grants_leave_history_but_no_dead_workflow_links(self):
        location_id = self.shelf()
        for permission in ("view_stock", "property", "manage_access"):
            self.allow(permission, location_id)
        self.invoke(retire_location, location_id=location_id)
        self.assertIn("Stock", pages(self.supervisor, "stock"))
        self.assertEqual(
            pages(self.supervisor, "control"), ["Discrepancies", "Holds", "Recall trace"]
        )
        self.assertEqual(pages(self.supervisor, "transactions"), [])
        self.assertEqual(pages(self.supervisor, "replenishment"), [])
        self.assertIn("Property", pages(self.supervisor))
        self.assertNotIn("Property audits", pages(self.supervisor))
        self.assertEqual(administration(self.supervisor), {})

    def test_scan_and_labels_follow_their_own_page_permissions(self):
        self.allow("withdraw", self.shelf())
        self.assertEqual(pages(self.supervisor, "stock"), ["Scan a code"])

    def test_a_deny_at_the_location_wins_over_a_root_allow(self):
        location_id = self.shelf()
        self.allow("manage_stock")
        self.allow("view_stock", location_id, "DENY")
        flags = navigation.permissions(self.supervisor)
        self.assertTrue(flags["can_manage_stock"])
        self.assertFalse(flags["can_count_workflow"])

    def test_an_inactive_user_is_offered_nothing_granted(self):
        self.admin.active = False
        self.assertFalse(any(navigation.permissions(self.admin).values()))

    def test_the_flags_take_a_fixed_number_of_queries(self):
        def queries():
            from django.db import connection
            from django.test.utils import CaptureQueriesContext

            with CaptureQueriesContext(connection) as captured:
                navigation.permissions(self.admin)
            return len(captured)

        before = queries()
        for number in range(4):
            self.shelf(f"Synthetic shelf {number}")
        self.assertEqual(queries(), before)
        self.assertLessEqual(before, 5)


class NavigationPageTests(AgencyCase):
    """The rendered navigation, through the real routes and middleware."""

    def setUp(self):
        super().setUp()
        self.enterContext(test_agency_modules({INVENTORY}))
        bootstrap_inventory_access(str(self.org.pk))

    def client_get(self, user, url):
        client = Client()
        session = client.session
        session[SESSION_USER_KEY] = str(user.pk)
        session[SESSION_AUTH_TIME_KEY] = int(time.time())
        session.save()
        client.cookies["cya_session"] = session.session_key
        return client.get(url)

    def nav(self, response):
        found = re.search(r'<nav class="module-nav".*?</nav>', response.content.decode(), re.S)
        return found.group(0) if found else ""

    def marked(self, html):
        """``[(aria-current, label)]`` of the marked links."""
        return re.findall(r'aria-current="(\w+)">(?:<svg.*?</svg>)?([^<]+)<', html, re.S)

    def allow(self, permission, location_id=None, role="SUPERVISOR"):
        set_inventory_grant(
            built_in_role=role,
            permission=permission,
            location_id=location_id,
            effect="ALLOW",
            **self.context(self.admin),
        )

    def test_the_navigation_marks_the_workspace_and_the_page(self):
        create_location(name="Synthetic shelf", kind="ORDINARY", **self.context(self.admin))
        for name, marked in (
            ("inventory-home", [("page", "Overview")]),
            ("inventory-receipts", [("true", "Transactions"), ("page", "Receiving")]),
            ("inventory-receipt-new", [("true", "Transactions"), ("true", "Receiving")]),
            ("inventory-count-spot", [("true", "Stock control"), ("true", "Counts")]),
        ):
            with self.subTest(page=name):
                response = self.client_get(self.admin, reverse(name))
                self.assertEqual(response.status_code, 200)
                html = self.nav(response)
                self.assertIn('aria-label="Inventory"', html)
                self.assertEqual(self.marked(html), marked)

    def test_the_overview_has_no_page_directory(self):
        response = self.client_get(self.admin, reverse("inventory-home"))
        self.assertNotContains(response, "Browse all Inventory pages")
        self.assertNotContains(response, 'module-nav-pages"')
        self.assertNotIn("/inventory/catalog/", self.nav(response))

    def test_a_workspace_opens_its_first_permitted_page(self):
        response = self.client_get(self.crew, reverse("inventory-home"))
        html = self.nav(response)
        self.assertEqual(
            re.findall(r'href="([^"]+)"', html), ["/inventory/", "/inventory/my-property/"]
        )

    def test_a_page_links_to_its_settings_only_for_people_who_may_change_them(self):
        self.allow("view_stock")
        url = reverse("inventory-receipts")
        admin = self.nav(self.client_get(self.admin, url))
        self.assertIn('<a href="/inventory/receipt-types/">Settings: Receipt types</a>', admin)
        self.assertNotIn("Settings:", self.nav(self.client_get(self.supervisor, url)))

    def test_a_configuration_page_belongs_to_administration(self):
        response = self.client_get(self.admin, reverse("inventory-catalog"))
        self.assertEqual(self.nav(response), "")
        self.assertContains(
            response, '<p class="breadcrumb"><a href="/administration/">&larr; Administration</a>'
        )
        nav = response.context["cya_nav"]
        self.assertFalse(any(tab["current"] for tab in nav["tabs"]))
        self.assertEqual(
            [item["key"] for item in nav["more"] if item["current"]], ["administration"]
        )

    def test_a_refused_configuration_page_offers_no_administration(self):
        response = self.client_get(self.crew, reverse("inventory-catalog"))
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "/administration/", status_code=403)

    def test_a_person_without_any_role_sees_no_navigation(self):
        with (
            patch("cya.shell.navigation.roles_for", return_value=frozenset()),
            patch("cya.shell.navigation.has_custom_inventory_role", return_value=False),
        ):
            response = self.client_get(self.crew, reverse("inventory-home"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.nav(response), "")

    @requires_module("vehicle_checks")
    def test_the_agency_home_page_has_no_inventory_navigation(self):
        self.assertEqual(self.nav(self.client_get(self.admin, "/")), "")

    def test_other_pages_have_no_inventory_navigation(self):
        for path in ("/administration/", "/contact/"):
            with self.subTest(path=path):
                self.assertEqual(self.nav(self.client_get(self.admin, path)), "")

    def test_delegated_configuration_needs_no_administration_role(self):
        self.assertEqual(self.client_get(self.crew, "/administration/").status_code, 403)
        self.allow("catalog", role="CREW")
        response = self.client_get(self.crew, "/administration/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            re.findall(
                r'class="admin-card"><span class="admin-card-title">([^<]+)',
                response.content.decode(),
            ),
            [
                "Catalog",
                "Suppliers",
                "Receipt types",
                "Return policies",
                "Inventory import",
            ],
        )
        self.assertNotContains(response, "Role administration")
        nav = response.context["cya_nav"]
        self.assertIn("administration", [item["key"] for item in nav["more"]])
        # Hints about setting up vehicles stay with the agency's administration roles.
        self.assertIsNone(response.context["cya_admin_url"])

    def test_a_custom_role_reaches_its_own_configuration(self):
        role = create_custom_role(name="Synthetic catalog keepers", **self.context(self.admin))
        role_id = role.body["custom_role_id"]
        assign_custom_role(
            custom_role_id=role_id,
            user_id=str(self.crew.pk),
            assigned=True,
            **self.context(self.admin),
        )
        set_inventory_grant(
            custom_role_id=role_id,
            permission="inventory_settings",
            effect="ALLOW",
            **self.context(self.admin),
        )
        response = self.client_get(self.crew, "/administration/")
        self.assertContains(response, "Backdating window")
        self.assertNotContains(response, ">Catalog<")

    def test_an_agency_without_inventory_keeps_only_inventory_access(self):
        with test_agency_modules({VEHICLE_CHECKS}):
            self.assertEqual(
                [
                    link["url_name"]
                    for group in navigation.administration_groups(self.admin)
                    for link in group["links"]
                ],
                ["inventory-access"],
            )
            self.assertEqual(navigation.administration_groups(self.crew), [])

    def test_a_failed_lookup_hides_the_links_and_says_so(self):
        with patch("cya.inventory.navigation.Access", side_effect=DatabaseError):
            home = self.client_get(self.admin, reverse("inventory-home"))
            page = self.client_get(self.admin, "/administration/")
        self.assertEqual(home.status_code, 200)
        self.assertEqual(self.nav(home), "")
        self.assertContains(page, "Some administration pages could not be listed.")
        self.assertContains(page, "Role administration")
        self.assertNotContains(page, "Backdating window")

    def test_a_link_is_offered_exactly_when_its_page_opens(self):
        location_id = create_location(
            name="Synthetic gate shelf", kind="ORDINARY", **self.context(self.admin)
        ).body["location_id"]
        cases = [(None, None)]
        for permission in INVENTORY_GRANT_PERMISSIONS:
            if permission not in INVENTORY_ROOT_PERMISSIONS:
                cases.append((permission, location_id))
            cases.append((permission, None))
        for permission, place in cases:
            if permission:
                self.allow(permission, place)
            offered = navigation.available_links(self.supervisor)
            for name, *_rest in navigation.LINKS:
                with self.subTest(permission=permission, root=place is None, page=name):
                    status = self.client_get(self.supervisor, reverse(name)).status_code
                    self.assertEqual(status, 200 if name in offered else 403)
            if permission:
                set_inventory_grant(
                    built_in_role="SUPERVISOR",
                    permission=permission,
                    location_id=place,
                    effect="NONE",
                    **self.context(self.admin),
                )
