"""The signed-in Home screen (issue #194 items 3 and 11)."""

import re
from datetime import datetime
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from django.db import DatabaseError
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from cya.authorization.backend import AuthorizationUnavailable
from cya.checklists.models import Vehicle
from cya.inspections.tests.test_crew_ui import CrewUiCase
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.routing.registries import registered_hooks
from cya.shell import home, navigation
from cya.testing.installed import installed, requires_module


class GreetingTests(SimpleTestCase):
    def test_first_name_is_the_first_word_of_the_display_name(self):
        self.assertEqual(home.first_name(SimpleNamespace(display_name="  Sam  Example ")), "Sam")
        self.assertEqual(home.first_name(SimpleNamespace(display_name="")), "")

    def test_part_of_day_follows_station_time(self):
        user = SimpleNamespace(display_name="Sam Example")
        cases = {6: "Good morning, Sam", 13: "Good afternoon, Sam", 21: "Good evening, Sam"}
        with timezone.override(ZoneInfo("America/Chicago")):
            for hour, text in cases.items():
                with self.subTest(hour=hour):
                    now = datetime(2026, 11, 17, hour, tzinfo=ZoneInfo("America/Chicago"))
                    self.assertEqual(home.greeting(user, now)["text"], text)

    def test_no_name_still_greets(self):
        now = datetime(2026, 11, 17, 8, tzinfo=ZoneInfo("UTC"))
        with timezone.override(ZoneInfo("UTC")):
            self.assertEqual(
                home.greeting(SimpleNamespace(display_name=""), now)["text"], "Good morning"
            )


class HomeScreenTests(CrewUiCase):
    def page(self, client=None):
        response = (client or self.client).get("/")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_crew_home_greets_and_offers_one_primary_action(self):
        html = self.page()
        self.assertRegex(html, r"<h1>Good (morning|afternoon|evening)")
        # The day and time, with no zone label (owner, 2026-11-24).
        self.assertRegex(html, r'<p class="home-when">\w+, \w+ \d+ · \d\d:\d\d</p>')
        self.assertEqual(html.count('class="button primary"'), 1)
        self.assertIn('href="/inspection/">Start an inspection</a>', html)
        for heading in ("Due today", "Open problems"):
            self.assertIn(f">{heading}</h2>", html)
        self.assertNotIn("Needs you", html, "the supervisor sections are for supervisors")

    def test_home_warns_against_confidential_information(self):
        # Issue #333 (owner, 2026-11-29): one warning on the home screen covers every free-text
        # field; no per-field hints.
        html = self.page()
        self.assertEqual(html.count("data-home-privacy"), 1)
        self.assertIn(
            "Do not enter patient information, payment details or other confidential "
            "information anywhere in CheckYour. Describe equipment and vehicle problems only.",
            html,
        )

    def test_an_open_session_shows_in_progress_with_continue(self):
        opened = self.open()
        self.assertEqual(opened.status_code, 200, opened.content)
        session_id = opened.json()["result"]["session_id"]
        html = self.page()
        self.assertIn(">In progress</h2>", html)
        self.assertIn(self.vehicle.display_name, html)
        self.assertRegex(
            html,
            rf'class="button primary" href="/inspection/sessions/{session_id}/">Continue inspection',
        )
        self.assertIn("0 items checked", html)
        self.assertNotIn("Start an inspection", html)
        # Home always covers every vehicle (owner, 2026-11-17).
        self.assertIn(">Due today</h2>", html)
        self.assertIn(">Open problems</h2>", html)
        self.assertNotIn("your vehicles", html)

    def test_supervisor_home_adds_tiles_needs_you_and_vehicles(self):
        client, user = self.harness.sign_in("home-supervisor")
        self.grant(user, "SUPERVISOR")
        html = self.page(client)
        self.assertIn("vehicles ready", html)
        self.assertIn(">Needs you</h2>", html)
        self.assertIn("Nothing is waiting for you.", html)
        self.assertIn(">Vehicles</h2>", html)
        self.assertIn(self.vehicle.display_name, html)

    def test_each_summary_tile_links_to_its_detail_view(self):
        # Issue #238: the four figures open the page they summarize.
        client, user = self.harness.sign_in("home-tiles")
        self.grant(user, "SUPERVISOR")
        html = self.page(client)
        tiles = re.findall(r'<li class="home-tile"><a class="home-tile-link" href="([^"]+)">', html)
        self.assertEqual(
            tiles, ["/fleet/readiness/", "/inspection/", "/problems/", "#home-needs-you"]
        )
        self.assertIn('<h2 id="home-needs-you">Needs you</h2>', html, "the in-page target exists")
        css = render_to_string("shell/shell.css")
        rule = re.search(r"\.home-tile-link \{[^}]*\}", css).group(0)
        self.assertIn("min-height: 48px", rule)

    def test_needs_you_is_a_compact_grid_of_48_px_links(self):
        # Issue #238: no row padding or dividers; the links keep their 48 px targets.
        css = render_to_string("shell/shell.css")
        grid = re.search(r"\.home-needs-list \{[^}]*\}", css).group(0)
        self.assertIn("display: grid", grid)
        self.assertIn("minmax(min(100%, 16rem), 1fr)", grid, "one column on narrow screens")
        self.assertIn("padding: 0", re.search(r"\.home-needs-list > li \{[^}]*\}", css).group(0))

    def test_a_failing_section_says_so_and_the_page_still_renders(self):
        with mock.patch.object(home, "problems", side_effect=DatabaseError("synthetic")):
            with self.assertLogs("cya.shell.home", "ERROR") as logs:
                html = self.page()
        self.assertIn("Problems are unavailable right now.", html)
        self.assertIn(">Due today</h2>", html, "other sections still render")
        self.assertNotIn("synthetic", "\n".join(logs.output), "only the error class is logged")

    def test_home_targets_are_at_least_48_px(self):
        # Codex review of PR #201: Home's links and buttons keep the 48 px target rule.
        css = render_to_string("shell/shell.css")
        rule = re.search(r"\.home-list a \{[^}]*\}", css).group(0)
        self.assertIn("min-height: 48px", rule)

    def test_a_bounded_fleet_is_disclosed_not_presented_as_the_total(self):
        client, user = self.harness.sign_in("home-truncated")
        self.grant(user, "SUPERVISOR")
        with mock.patch("cya.attention.readiness.VEHICLE_LIMIT", 1):
            html = self.page(client)
        fleet = Vehicle.objects.filter(organization=self.org, active=True).count()
        self.assertGreater(fleet, 1, "the fixture has more vehicles than the patched limit")
        self.assertIn("Only the first 1 vehicles are shown here.", html)
        self.assertIn('href="/inspection/">See every vehicle in Inspect</a>', html)
        self.assertIn(f"counting the first 1 of {fleet}", html)

    def test_layout_pages_use_their_width_and_styles(self):
        # Issue #194 layouts: dashboards are wide, and the Inspect list loads its card styles.
        self.assertIn('<main id="main" tabindex="-1" class="main-wide">', self.page())
        inspect = self.client.get("/inspection/").content.decode()
        self.assertIn(
            '<main id="main" tabindex="-1">', inspect, "a plain list keeps the reading width"
        )
        self.assertIn(".vehicle-list {", inspect, "the vehicle cards are styled")
        css = render_to_string("shell/shell.css")
        self.assertIn("main.main-wide { max-width: 90rem; }", css)

    def test_fleet_readiness_markup_is_balanced(self):
        client, user = self.harness.sign_in("home-readiness")
        self.grant(user, "SUPERVISOR")
        html = client.get("/fleet/readiness/").content.decode()
        main = html[html.index("<main") : html.index("</main>")]
        self.assertEqual(main.count("<div"), main.count("</div>"))

    def test_home_shows_no_scores_or_rankings(self):
        page = self.page()
        html = page[page.index("<main") : page.index("</main>")]  # the page content only
        for word in ("rank", "score", "leaderboard"):
            self.assertNotIn(word, html.lower())


class EmptyStateTests(CrewUiCase):
    """Issue #194 item 9: an empty list says what it means and offers the next step."""

    def test_the_component_shows_message_hint_and_one_action(self):
        html = render_to_string(
            "shell/empty_state.html",
            {
                "message": "Nothing yet.",
                "hint": "Do this.",
                "action_url": "/x/",
                "action_label": "Go",
            },
        )
        self.assertIn('<p class="empty-state-message">Nothing yet.</p>', html)
        self.assertIn('<p class="empty-state-hint">Do this.</p>', html)
        self.assertIn('<a class="button" href="/x/">Go</a>', html)
        bare = render_to_string("shell/empty_state.html", {"message": "Nothing yet."})
        self.assertNotIn("empty-state-hint", bare)
        self.assertNotIn("<a ", bare)

    def test_no_vehicles_asks_crew_to_contact_an_administrator(self):
        Vehicle.objects.update(active=False)
        html = self.client.get(reverse("inspection")).content.decode()
        self.assertIn("No active vehicles are set up yet.", html)
        self.assertIn("Ask an administrator to add your agency", html)
        self.assertNotIn(">Open Administration</a>", html)

    def test_no_vehicles_links_an_administrator_to_set_them_up(self):
        Vehicle.objects.update(active=False)
        admin, user = self.harness.sign_in("empty-admin")
        self.grant(user, "ADMINISTRATOR")
        html = admin.get(reverse("inspection")).content.decode()
        self.assertIn("No active vehicles are set up yet.", html)
        self.assertIn(
            f'<a class="button" href="{reverse("administration")}">Open Administration</a>', html
        )

    def test_an_empty_problem_list_explains_and_offers_the_next_step(self):
        html = self.client.get(reverse("deficiencies")).content.decode()
        self.assertIn("No open problems right now.", html)
        self.assertIn(f'<a class="button" href="{reverse("inspection")}">Go to Inspect</a>', html)
        filtered = self.client.get(
            reverse("deficiencies"), {"q": "no-such-problem"}
        ).content.decode()
        self.assertIn("No problems match these filters.", filtered)
        self.assertIn(
            f'<a class="button" href="{reverse("deficiencies")}">Clear filters</a>', filtered
        )

    def test_a_vehicle_without_inspections_says_how_to_start_one(self):
        html = self.client.get(
            reverse("inspection-vehicle", args=[self.vehicle.pk])
        ).content.decode()
        self.assertIn("No inspections on this vehicle yet.", html)
        self.assertIn("Start one with the button above.", html)


class KeyboardShortcutTests(CrewUiCase):
    """Issue #194 item 12: keyboard shortcuts with visible hints and an off switch."""

    def test_each_place_has_its_own_letter(self):
        from cya.shell import navigation

        letters = list(navigation.SHORTCUTS.values())
        self.assertEqual(len(letters), len(set(letters)))
        self.assertTrue(all(len(letter) == 1 and letter.isalpha() for letter in letters))
        self.assertNotIn("g", letters)  # G starts every place shortcut
        self.assertFalse({"n", "s"} & set(letters))  # the checklist's own keys

    def test_crew_pages_carry_shortcuts_hints_and_the_list(self):
        html = self.client.get(reverse("home")).content.decode()
        self.assertIn('data-shortcut-go="h" aria-keyshortcuts="g h"', html)
        self.assertIn('<kbd class="shortcut-hint" aria-hidden="true">G P</kbd>', html)
        self.assertIn('<dialog id="shortcuts-dialog"', html)
        self.assertIn('<input type="checkbox" id="shortcuts-enabled" checked>', html)
        self.assertIn('id="shortcuts-open"', html)
        self.assertIn("<dd>Go to Problems</dd>", html)
        # The list names only places this person can open.
        self.assertNotIn("Go to Administration", html)

    def test_an_administrator_also_gets_administration(self):
        admin, user = self.harness.sign_in("shortcut-admin")
        self.grant(user, "ADMINISTRATOR")
        html = admin.get(reverse("home")).content.decode()
        self.assertIn("<dd>Go to Administration</dd>", html)
        self.assertIn('data-shortcut-go="a" aria-keyshortcuts="g a"', html)


class ProblemsBadgeTests(CrewUiCase):
    """Issue #194: the Problems tab shows the open-problem count."""

    def nav(self):
        html = self.client.get(reverse("home")).content.decode()
        return re.search(r'<nav class="app-nav".*?</nav>', html, re.S).group(0)

    def test_the_count_matches_home_open_problems(self):
        self.assertEqual(home.open_problem_count(self.user), home.problems(self.user)["total"])

    def test_the_badge_shows_the_count_and_is_announced(self):
        with mock.patch("cya.shell.home.open_problem_count", return_value=7):
            nav = self.nav()
        self.assertIn(
            '<span class="app-nav-label">Problems</span><span class="app-nav-badge" aria-hidden="true">7</span>',
            nav,
        )
        self.assertEqual(nav.count("app-nav-badge"), 1)
        # The name starts with the visible label (WCAG 2.5.3) and says the count once.
        self.assertIn('aria-label="Problems, 7 open"', nav)

    def test_large_counts_are_capped_but_announced_in_full(self):
        with mock.patch("cya.shell.home.open_problem_count", return_value=120):
            nav = self.nav()
        self.assertIn('aria-label="Problems, 120 open"', nav)
        self.assertIn('<span class="app-nav-badge" aria-hidden="true">99+</span>', nav)

    def test_no_badge_without_open_problems_or_when_unreadable(self):
        for value in (0, None):
            with (
                self.subTest(value=value),
                mock.patch("cya.shell.home.open_problem_count", return_value=value),
            ):
                self.assertNotIn("app-nav-badge", self.nav())

    def test_an_unreadable_count_is_logged_and_the_page_still_renders(self):
        with (
            mock.patch(
                "cya.deficiencies.models.DeficiencyProjection.objects.filter",
                side_effect=DatabaseError,
            ),
            self.assertLogs("cya.shell.home", level="ERROR"),
        ):
            self.assertIsNone(home.open_problem_count(self.user))


class HomePanelHookTests(CrewUiCase):
    """Home reads the Vehicle checks panels through the HOME_PANELS hook (issue #739)."""

    PANELS = {
        "in_progress",
        "readiness",
        "due_today",
        "problems",
        "expiring",
        "open_problem_count",
        "last_check",
        "supervisor",
        "mine",
        "vehicle_choices",
        "zone_of",
        "message_for",
    }

    def test_every_panel_is_registered_and_callable(self):
        hooks = registered_hooks("HOME_PANELS")
        expected = set(self.PANELS)
        if installed(VEHICLE_MAINTENANCE):
            expected.add("vehicle_maintenance_attention")
        if installed(EQUIPMENT_MAINTENANCE):
            expected |= {"equipment_maintenance_attention", "equipment_maintenance_checks"}
        self.assertEqual(set(hooks), expected)
        for name, hook in hooks.items():
            with self.subTest(panel=name):
                self.assertTrue(callable(hook))

    def test_an_agency_without_vehicle_checks_calls_no_panel(self):
        with (
            test_agency_modules({INVENTORY}),
            mock.patch.object(home, "panel", side_effect=AssertionError("no panel")) as panel,
        ):
            context = home.build(self.user)
        panel.assert_not_called()
        self.assertFalse(context["vehicle_checks"])
        self.assertTrue(context["inventory"])
        self.assertEqual(
            set(context),
            {"greeting", "vehicle_checks", "inventory", "maintenance", "maintenance_attention"},
        )

    def test_a_custom_inventory_role_calls_no_panel(self):
        with (
            # Vehicle checks is installed, so only the custom-role return can keep panels out.
            test_agency_modules({INVENTORY, VEHICLE_CHECKS}),
            mock.patch.object(navigation, "roles_for", return_value=frozenset()),
            mock.patch.object(navigation, "has_custom_inventory_role", return_value=True),
            mock.patch.object(home, "panel", side_effect=AssertionError("no panel")) as panel,
        ):
            context = home.build(self.user)
        panel.assert_not_called()
        self.assertFalse(context["vehicle_checks"])
        self.assertEqual(
            set(context),
            {"greeting", "vehicle_checks", "inventory", "maintenance", "maintenance_attention"},
        )

    @requires_module("vehicle_maintenance")
    def test_custom_maintenance_role_sees_attention_without_vehicle_checks(self):
        tab = next(tab for tab in navigation.MAINTENANCE_TABS if tab.key == VEHICLE_MAINTENANCE)
        attention = {
            "key": VEHICLE_MAINTENANCE,
            "title": "Vehicle maintenance",
            "url_name": "vehicle-maintenance",
            "rows": [
                {
                    "rule": "Oil and filter",
                    "vehicle": "Medic 1",
                    "state": "Overdue",
                    "due_on": "2026-07-31",
                    "url": "/vehicle-maintenance/rules/00000000-0000-4000-8000-000000000001/",
                }
            ],
            "total": 1,
        }
        now = datetime(2026, 8, 1, tzinfo=ZoneInfo("UTC"))
        with (
            test_agency_modules({VEHICLE_MAINTENANCE}),
            mock.patch.object(navigation, "roles_for", return_value=frozenset()),
            mock.patch.object(navigation, "has_custom_inventory_role", return_value=True),
            mock.patch.object(navigation, "maintenance_tabs", return_value=[tab]),
            mock.patch.object(home, "panel", return_value=lambda _user, _now: attention) as reader,
        ):
            context = home.build(self.user, now=now)
            html = render_to_string("shell/home.html", {"home": context})

        self.assertFalse(context["vehicle_checks"])
        self.assertEqual(context["maintenance_attention"], [attention])
        reader.assert_called_once_with("vehicle_maintenance_attention")
        self.assertIn("Vehicle maintenance needs attention", html)
        self.assertIn("Oil and filter", html)
        self.assertIn("Overdue", html)
        self.assertNotIn(">Due today</h2>", html)

    @requires_module("vehicle_maintenance")
    def test_maintenance_attention_shows_unavailable_when_authorization_is_unavailable(self):
        tab = next(tab for tab in navigation.MAINTENANCE_TABS if tab.key == VEHICLE_MAINTENANCE)

        def unavailable(_user, _now):
            raise AuthorizationUnavailable("synthetic authorization outage")

        with (
            test_agency_modules({VEHICLE_MAINTENANCE}),
            mock.patch.object(navigation, "roles_for", return_value=frozenset()),
            mock.patch.object(navigation, "has_custom_inventory_role", return_value=True),
            mock.patch.object(navigation, "maintenance_tabs", return_value=[tab]),
            mock.patch.object(home, "panel", return_value=unavailable),
        ):
            context = home.build(self.user, now=datetime(2026, 8, 1, tzinfo=ZoneInfo("UTC")))
            html = render_to_string("shell/home.html", {"home": context})

        self.assertTrue(context["maintenance_attention"][0].unavailable)
        self.assertEqual(context["maintenance_attention"][0].title, tab.title)
        self.assertIn("Vehicle maintenance due information is unavailable", html)

    @requires_module("inventory")
    def test_the_home_page_of_an_inventory_only_agency_reads_only_the_crew_message(self):
        asked = []
        real = home.panel

        def record(name):
            asked.append(name)
            return real(name)

        with test_agency_modules({INVENTORY}), mock.patch.object(home, "panel", record):
            self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(asked, ["message_for"])

    def test_a_panel_that_cannot_be_read_takes_down_only_its_own_section(self):
        real = home.panel

        def flaky(name):
            if name == "expiring":
                raise DatabaseError("synthetic")
            return real(name)

        with mock.patch.object(home, "panel", flaky), self.assertLogs("cya.shell.home", "ERROR"):
            response = self.client.get("/")
        html = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("Expiration warnings are unavailable right now.", html)
        self.assertIn(">Due today</h2>", html)
        self.assertIn(">Open problems</h2>", html)
