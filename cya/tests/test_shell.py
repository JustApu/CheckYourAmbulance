"""Application shell: navigation by role, server-side enforcement, accessibility markers."""

import pathlib
import re
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from django.http import HttpResponse
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from cya.accounts.middleware import (
    SESSION_AUTH_TIME_KEY,
    SESSION_USER_KEY,
    OrganizationTimezoneMiddleware,
)
from cya.accounts.models import Organization, User
from cya.accounts.returns import sign_in_location
from cya.authorization.tests.stubs import configure_backend
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
from cya.shell import navigation
from cya.shell.context import _station_zone
from cya.shell.templatetags.station_time import station_strftime
from cya.shell.zone_rules import page_zone_rules, zone_offsets
from cya.testing.installed import installed, requires_full_install, requires_module

if installed("vehicle_checks"):
    from cya.operations.crew_views import when as crew_when

ROLES = {}  # user id -> role names, read by the injected lookup below
LOOKUP = "cya.tests.test_shell.lookup"


class StationTimeFilterTests(SimpleTestCase):
    """Issue #235 C1: station time without a zone, except in the repeated fall-back hour."""

    def render(self, instant, precision=None):
        arg = f':"{precision}"' if precision else ""
        template = Template("{% load station_time %}{{ instant|station_time" + arg + " }}")
        return template.render(Context({"instant": instant}))

    def test_ordinary_times_show_no_zone(self):
        with timezone.override(ZoneInfo("America/New_York")):
            self.assertEqual(
                self.render(datetime(2026, 6, 1, 16, 0, tzinfo=UTC)), "2026-06-01 12:00"
            )
            self.assertEqual(
                self.render(datetime(2026, 6, 1, 16, 0, 5, tzinfo=UTC), "seconds"),
                "2026-06-01 12:00:05",
            )
            # The hour after a spring-forward gap exists once, so it needs no zone either.
            self.assertEqual(
                self.render(datetime(2025, 3, 9, 7, 0, tzinfo=UTC)), "2025-03-09 03:00"
            )
            # Just outside the repeated hour on fall-back day.
            self.assertEqual(
                self.render(datetime(2025, 11, 2, 4, 59, tzinfo=UTC)), "2025-11-02 00:59"
            )
            self.assertEqual(
                self.render(datetime(2025, 11, 2, 7, 0, tzinfo=UTC)), "2025-11-02 02:00"
            )

    def test_both_fall_back_instants_keep_distinct_zones(self):
        first = datetime(2025, 11, 2, 5, 30, tzinfo=UTC)
        second = datetime(2025, 11, 2, 6, 30, tzinfo=UTC)
        with timezone.override(ZoneInfo("America/New_York")):
            self.assertEqual(self.render(first), "2025-11-02 01:30 EDT")
            self.assertEqual(self.render(second), "2025-11-02 01:30 EST")
            self.assertEqual(self.render(first, "seconds"), "2025-11-02 01:30:00 EDT")
            # The short forms mark the repeated hour too (#484).
            self.assertEqual(self.render(first, "time"), "01:30 EDT")
            self.assertEqual(self.render(second, "time"), "01:30 EST")
            self.assertEqual(self.render(first, "weekday"), "Sun 01:30 EDT")
            self.assertEqual(self.render(datetime(2025, 11, 2, 7, 0, tzinfo=UTC), "time"), "02:00")

    @requires_module("vehicle_checks")
    def test_text_built_in_python_marks_the_repeated_hour(self):
        first = datetime(2025, 11, 2, 5, 30, tzinfo=UTC)
        second = datetime(2025, 11, 2, 6, 30, tzinfo=UTC)
        zone = ZoneInfo("America/New_York")
        # The crew "until" text and the kit messages (#484).
        self.assertEqual(crew_when(first, zone, first), "01:30 EDT")
        self.assertEqual(crew_when(second, zone, first), "01:30 EST")
        self.assertEqual(
            crew_when(second, zone, datetime(2025, 11, 1, 12, tzinfo=UTC)), "Sun 01:30 EST"
        )
        self.assertEqual(crew_when(datetime(2026, 6, 1, 16, tzinfo=UTC), zone, first), "Mon 12:00")
        with timezone.override(zone):
            self.assertEqual(station_strftime(second, "%Y-%m-%d %H:%M"), "2025-11-02 01:30 EST")
            self.assertEqual(station_strftime(datetime(2025, 11, 2, 5, 30), "%H:%M"), "")

    def test_an_unknown_form_is_an_error_not_a_silent_default(self):
        with self.assertRaises(KeyError):
            self.render(datetime(2026, 6, 1, 16, 0, tzinfo=UTC), "hours")

    def test_a_day_long_fall_back_keeps_both_occurrences_distinct(self):
        # Pacific/Kwajalein moved from UTC+11 to UTC-12 in 1969, repeating 23 hours of wall time
        # (review of PR #241); the browser formatter is checked against the same instants.
        with timezone.override(ZoneInfo("Pacific/Kwajalein")):
            first = datetime(1969, 9, 30, 1, 0, tzinfo=UTC)
            second = datetime(1969, 10, 1, 0, 0, tzinfo=UTC)
            self.assertEqual(self.render(first), "1969-09-30 12:00 +11")
            self.assertEqual(self.render(second), "1969-09-30 12:00 -12")
            self.assertEqual(
                self.render(datetime(1969, 10, 2, 0, 0, tzinfo=UTC)), "1969-10-01 12:00"
            )

    def test_utc_never_shows_a_zone(self):
        with timezone.override(ZoneInfo("UTC")):
            self.assertEqual(
                self.render(datetime(2025, 11, 2, 5, 30, tzinfo=UTC)), "2025-11-02 05:30"
            )


# Comments in templates and scripts are not shown, so they may name station time.
COMMENTS = re.compile(
    r"\{#.*?#\}|\{% comment %\}.*?\{% endcomment %\}|<!--.*?-->|/\*.*?\*/|(?<![:\w])//[^\n]*", re.S
)
STATION_TIME = re.compile(r"\bstation[\s-]+time\b", re.I)


def station_time_labels(text):
    """Every user-facing mention of "station time" in a template or script source."""
    return [match.group(0) for match in STATION_TIME.finditer(COMMENTS.sub("", text))]


DATE_FILTER = re.compile(r"""\|date:(['"])(.*?)\1""")
UTC_FILTER = re.compile(r"""\|utc\b(?!\|date:(['"])c\1)""")
UTC_TEXT = re.compile(r"\bUTC\b")
# Date formats an agency page may use besides 'c' (machine-readable). Each one shows a local value:
# input prefills in the agency's zone, a date without a time, and the view-as end time.
LOCAL_DATE_FORMATS = {
    ("inspections/templates/inspections/deficiency.html", r"Y-m-d\TH:i"),
    ("attention/templates/attention/readiness.html", r"Y-m-d\\TH:i"),
    ("shell/templates/shell/home.html", "l, F j"),
}
# |time formats a wall time of day that is not an instant (a schedule slot's time); anything else
# would bypass station_time's repeated-hour mark (#484).
TIME_FILTER = re.compile(r"\{\{\s*([\w.]+)\|time\b")
LOCAL_TIME_VALUES = {
    ("operations/templates/operations/admin_assignments.html", "s.wall_time"),
    ("operations/templates/operations/admin_bindings.html", "s.wall_time"),
    ("operations/templates/operations/admin_schedules.html", "row.current.wall_time"),
    ("operations/templates/operations/admin_schedules.html", "later.wall_time"),
}
# A |date with no format renders an instant in Django's DATE_FORMAT, without the repeated-hour mark.
BARE_DATE_FILTER = re.compile(r"\|date\b(?!:)")
# A Python strftime pattern with an hour. A UTC machine form ends in Z; a naive wall time of day
# entered on paper is not an instant. Every other instant goes through station_strftime (#484).
PYTHON_HOUR_FORMAT = re.compile(r"""strftime\((['"])([^'"]*%H[^'"]*)\1\)""")
PYTHON_WALL_TIMES = {"inspections/paper_views.py", "paper/commands.py"}


# A formatted instant in a Python string followed by a UTC label, as in "{at:%H:%M} UTC".
PYTHON_UTC_LABEL = re.compile(r"\}\s?UTC\b")
# A machine-readable datetime attribute, and the two forms that always give UTC (TIME-6): Django
# renders an aware value, and anything |date formats, in the active zone (Codex review of #479).
DATETIME_ATTR = re.compile(r'datetime="([^"]*)"')
UTC_ATTR_VALUE = re.compile(r"\{\{ [\w.]+(\|utc_iso|\|utc\|date:'c') \}\}")


def agency_python_lines():
    """(name, line number, line) of the Python that builds agency pages and their messages."""
    root = pathlib.Path(__file__).resolve().parents[1]
    for path in sorted(root.glob("*/**/*.py")):
        parts = set(path.relative_to(root).parts)
        if parts & {"routing", "tests", "testing", "migrations", "management"}:
            continue
        if path.name.startswith("test_") or path.name == "station_time.py":
            continue
        name = path.relative_to(root).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            yield name, number, line


def agency_sources():
    """Every template and script agency users see: all apps' templates but the console's."""
    root = pathlib.Path(__file__).resolve().parents[1]
    for path in sorted(root.glob("*/templates/**/*")):
        if path.suffix not in {".html", ".js", ".txt"} or "routing" in path.parts:
            continue
        yield path.relative_to(root).as_posix(), COMMENTS.sub("", path.read_text(encoding="utf-8"))


class AgencyLocalTimeTests(SimpleTestCase):
    """Agency pages show times only in the agency's zone (SPEC TIME-6, issue #477)."""

    def test_instants_are_formatted_through_station_time(self):
        found = []
        for name, text in agency_sources():
            for match in DATE_FILTER.finditer(text):
                if match.group(2) != "c" and (name, match.group(2)) not in LOCAL_DATE_FORMATS:
                    found.append(f"{name}: |date:{match.group(2)}")
        self.assertEqual(found, [], "use |station_time, which marks a repeated fall-back hour")

    def test_no_agency_page_formats_an_instant_with_time_or_a_bare_date(self):
        found = []
        for name, text in agency_sources():
            for match in TIME_FILTER.finditer(text):
                if (name, match.group(1)) not in LOCAL_TIME_VALUES:
                    found.append(f"{name}: {match.group(0)}")
            found += [f"{name}: |date" for _ in BARE_DATE_FILTER.finditer(text)]
        self.assertEqual(found, [], 'use |station_time:"time" or "weekday" (#484)')

    def test_no_agency_text_built_in_python_formats_an_hour_without_station_strftime(self):
        found = []
        for name, number, line in agency_python_lines():
            for match in PYTHON_HOUR_FORMAT.finditer(line):
                if match.group(2).endswith("Z") or name in PYTHON_WALL_TIMES:
                    continue
                found.append(f"{name}:{number}")
        self.assertEqual(found, [], "use station_strftime or local_strftime (#484)")

    def test_no_agency_page_converts_to_or_shows_utc(self):
        found = []
        for name, text in agency_sources():
            found += [f"{name}: |utc" for _ in UTC_FILTER.finditer(text)]
            if name != "shell/templates/shell/timezone.js":
                found += [f"{name}: UTC" for _ in UTC_TEXT.finditer(text)]
        self.assertEqual(found, [])

    def test_no_agency_message_built_in_python_labels_a_time_utc(self):
        # Refusals and import errors are built in Python and shown on agency pages (#477).
        found = [
            f"{name}:{number}"
            for name, number, line in agency_python_lines()
            if PYTHON_UTC_LABEL.search(line)
        ]
        self.assertEqual(found, [], "format the instant with station_time, without a UTC label")

    def test_machine_readable_datetime_attributes_stay_utc(self):
        found = []
        for name, text in agency_sources():
            for match in DATETIME_ATTR.finditer(text):
                if not UTC_ATTR_VALUE.fullmatch(match.group(1)):
                    found.append(f"{name}: {match.group(0)}")
        self.assertEqual(found, [], "render a datetime attribute with |utc_iso")

    def test_utc_iso_gives_utc_whatever_the_active_zone(self):
        at = datetime(2026, 6, 2, 10, 15, tzinfo=UTC)
        page = Template("{% load station_time %}{{ at|utc_iso }} {{ at|date:'c' }} {{ x|utc_iso }}")
        with timezone.override(ZoneInfo("America/New_York")):
            out = page.render(Context({"at": at, "x": datetime(2026, 6, 2, 10, 15)}))
        # |date:'c' alone would give the agency's offset; |utc_iso gives UTC, and nothing when naive.
        self.assertEqual(out, "2026-06-02T10:15:00+00:00 2026-06-02T06:15:00-04:00 ")

    def test_the_checks_catch_each_form(self):
        self.assertIsNone(UTC_ATTR_VALUE.fullmatch("{{ row.at|date:'c' }}"))
        self.assertIsNone(UTC_ATTR_VALUE.fullmatch("{{ row.at.isoformat }}"))
        self.assertIsNotNone(UTC_ATTR_VALUE.fullmatch("{{ row.at|utc_iso }}"))
        self.assertIsNotNone(UTC_ATTR_VALUE.fullmatch("{{ banner.ends_at|utc|date:'c' }}"))
        self.assertIsNotNone(PYTHON_UTC_LABEL.search('f"(effective {at:%Y-%m-%d %H:%M} UTC)"'))
        self.assertIsNone(PYTHON_UTC_LABEL.search("at.astimezone(UTC)"))
        self.assertEqual(DATE_FILTER.search('{{ at|date:"Y-m-d H:i" }}').group(2), "Y-m-d H:i")
        self.assertIsNone(UTC_FILTER.search("{{ at|utc|date:'c' }}"))
        self.assertIsNone(UTC_FILTER.search("{{ at|utc_iso }}"))
        self.assertIsNotNone(UTC_FILTER.search('{{ at|utc|date:"Y-m-d H:i" }}'))
        self.assertIsNotNone(UTC_TEXT.search("saved as 10:15 UTC."))
        self.assertEqual(TIME_FILTER.search('{{ row.at|time:"H:i" }}').group(1), "row.at")
        self.assertIsNone(TIME_FILTER.search('{{ row.at|station_time:"time" }}'))
        self.assertIsNotNone(BARE_DATE_FILTER.search("{{ row.at|date }}"))
        self.assertIsNone(BARE_DATE_FILTER.search("{{ row.at|date:'c' }}"))
        self.assertEqual(
            PYTHON_HOUR_FORMAT.search('local.strftime("%a %H:%M")').group(2), "%a %H:%M"
        )
        self.assertTrue(
            PYTHON_HOUR_FORMAT.search('at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")').group(2).endswith("Z")
        )
        self.assertIsNone(PYTHON_HOUR_FORMAT.search('local_strftime(local, "%H:%M")'))


class StationTimeLabelTests(SimpleTestCase):
    """Station time is the only zone shown, so no screen labels it (owner, 2026-11-24)."""

    def test_the_matcher_finds_every_spelling_outside_comments(self):
        for text in (
            "<label>Until (station time)</label>",
            "<label>Until station time</label>",
            '"Choose a due time in station time"',
            '"Choose a due time in station time."',
            "{{ now|time:'H:i' }} Station Time",
            "<th>When (station-time)</th>",
            '<a href="https://example.test/">Due at station time</a>',
        ):
            with self.subTest(text=text):
                self.assertEqual(len(station_time_labels(text)), 1)
        for text in (
            "{{ value|station_time }}",
            "{% load station_time %}",
            "{# station time is the only zone #}",
            "<!-- station time -->",
            "// Station time without a zone",
            "/* station time */",
        ):
            with self.subTest(text=text):
                self.assertEqual(station_time_labels(text), [])

    def test_no_template_or_script_labels_a_time_as_station_time(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        found = []
        for path in sorted(root.rglob("*")):
            if path.suffix not in {".html", ".js", ".txt"} or "tests" in path.parts:
                continue
            for label in station_time_labels(path.read_text(encoding="utf-8")):
                found.append(f"{path.relative_to(root)}: {label}")
        self.assertEqual(found, [])


class OrganizationTimezoneMiddlewareTests(TestCase):
    def test_station_zone_is_activated_and_anonymous_requests_reset_to_utc(self):
        middleware = OrganizationTimezoneMiddleware(
            lambda _request: HttpResponse(timezone.get_current_timezone_name())
        )
        signed_in = SimpleNamespace(
            cya_user=SimpleNamespace(organization=SimpleNamespace(station_zone="America/New_York"))
        )
        self.assertEqual(middleware(signed_in).content, b"America/New_York")
        self.assertEqual(middleware(SimpleNamespace(cya_user=None)).content, b"UTC")


def lookup(user):
    return ROLES.get(str(user.id), ())


def failing_lookup(user):
    raise RuntimeError("secret detail that must not be logged")


@override_settings(CYA_AUTHORIZATION_BACKEND="cya.authorization.tests.stubs.recording_backend")
class ShellTestCase(TestCase):
    def setUp(self):
        ROLES.clear()
        self.addCleanup(ROLES.clear)
        self.backend = configure_backend()
        self.organization = Organization.objects.create(
            name="Sample Agency", station_zone="America/New_York"
        )

    def make_user(self, subject="1", roles=(), name="Pat Example"):
        user = User.objects.create(
            organization=self.organization,
            idp_issuer="https://accounts.google.com",
            idp_subject=subject,
            email=f"user{subject}@example.test",
            display_name=name,
        )
        ROLES[str(user.id)] = tuple(roles)
        return user

    def client_for(self, user):
        client = Client()
        session = client.session
        session[SESSION_USER_KEY] = str(user.id)
        session[SESSION_AUTH_TIME_KEY] = int(time.time())
        session.save()
        client.cookies["cya_session"] = session.session_key
        return client


@requires_full_install
@override_settings(CYA_ROLE_LOOKUP=LOOKUP)
class NavigationTests(ShellTestCase):
    def nav(self, response):
        html = response.content.decode()
        found = re.search(r'<nav class="app-nav" aria-label="Main">.*?</nav>', html, re.S)
        return found.group(0) if found else ""

    def labels(self, response):
        """(tab labels including More, More's place links) as shown in the navigation."""
        nav = self.nav(response)
        return (
            re.findall(r'<span class="app-nav-label">([^<]+)</span>', nav),
            re.findall(r"</svg>\s*<span>([^<]+)</span>(?:<kbd [^>]*>[^<]*</kbd>)?</a>", nav),
        )

    def test_each_role_sees_the_same_tabs_and_its_more_items(self):
        tabs = ["Home", "Inspect", "Problems", "Vehicles", "More"]
        # Issue #539: Contact CheckYour is in More for every signed-in role.
        cases = {
            "CREW": ["Contact CheckYour"],
            "SUPERVISOR": ["Administration", "Contact CheckYour"],
            "SUPPLY_OFFICER": ["Administration", "Contact CheckYour"],
            "VEHICLE_OFFICER": ["Contact CheckYour"],
            "ADMINISTRATOR": ["Administration", "Contact CheckYour"],
        }
        for index, (role, more) in enumerate(cases.items()):
            with self.subTest(role=role):
                client = self.client_for(self.make_user(str(index), [role]))
                self.assertEqual(self.labels(client.get("/")), (tabs, more))

    def test_contact_link_is_in_more_and_marked_on_its_page(self):
        client = self.client_for(self.make_user(roles=["CREW"]))
        nav = self.nav(client.get("/"))
        self.assertRegex(nav, r'<a href="/contact/"[^>]*>[\s\S]*?<span>Contact CheckYour</span>')
        self.assertNotIn("is-current", nav)
        nav = self.nav(client.get("/contact/"))
        self.assertRegex(nav, r'<a href="/contact/" aria-current="page"[^>]*>')
        self.assertIn("app-nav-more is-current", nav)

    def test_kit_managers_go_to_administration(self):
        for index, role in enumerate(("SUPERVISOR", "SUPPLY_OFFICER", "ADMINISTRATOR")):
            with self.subTest(role=role):
                client = self.client_for(self.make_user(str(index), [role]))
                nav = self.nav(client.get("/"))
                self.assertRegex(
                    nav, r'<a href="/administration/"[^>]*>[\s\S]*?<span>Administration</span>'
                )
                self.assertNotRegex(nav, r"<span>Kits</span>")

    def test_inventory_navigation_and_landing_require_the_module(self):
        client = self.client_for(self.make_user(roles=["CREW"]))
        with test_agency_modules({INVENTORY}):
            self.assertEqual(client.get("/inventory/").status_code, 200)
            self.assertIn("Inventory", self.labels(client.get("/"))[0])
        with test_agency_modules({VEHICLE_CHECKS}):
            self.assertEqual(client.get("/inventory/").status_code, 404)
            self.assertNotIn("Inventory", self.labels(client.get("/"))[0])

    def test_custom_inventory_role_does_not_expose_ambulance_check_sections(self):
        client = self.client_for(self.make_user(roles=[]))
        with (
            test_agency_modules({INVENTORY}),
            mock.patch.object(navigation, "has_custom_inventory_role", return_value=True),
        ):
            self.assertEqual(
                self.labels(client.get("/")), (["Inventory", "More"], ["Contact CheckYour"])
            )
            self.assertEqual(client.get("/inventory/").status_code, 200)
            self.assertNotEqual(client.get("/status/").status_code, 200)
            self.assertNotEqual(client.get("/inspection/").status_code, 200)

    def test_legacy_emt_constant_aliases_crew(self):
        self.assertEqual(navigation.EMT, navigation.CREW)

    def test_roles_are_a_union(self):
        client = self.client_for(self.make_user(roles=["CREW", "ADMINISTRATOR"]))
        self.assertIn("Administration", self.labels(client.get("/"))[1])

    def test_current_place_is_marked_not_by_color_alone(self):
        client = self.client_for(self.make_user(roles=["CREW"]))
        cases = {
            "/": "Home",
            "/inspection/": "Inspect",
            "/problems/": "Problems",
            "/status/": "Vehicles",
            "/fleet/readiness/": "Vehicles",
        }
        for path, label in cases.items():
            with self.subTest(path=path):
                nav = self.nav(client.get(path))
                self.assertEqual(nav.count('aria-current="page"'), 1)
                self.assertRegex(
                    nav,
                    r'aria-current="page"[^>]*><svg [^>]*aria-hidden="true"[\s\S]*?</svg>[\s\S]*?'
                    rf'<span class="app-nav-label">{label}</span>',
                )

    def test_more_is_marked_when_one_of_its_places_is_current(self):
        client = self.client_for(self.make_user(roles=["ADMINISTRATOR"]))
        nav = self.nav(client.get("/administration/"))
        self.assertIn("app-nav-more is-current", nav)
        # The visible More button tells assistive technology the current page is in its group.
        more = re.search(r'<button id="app-nav-more".*?>', nav).group(0)
        self.assertIn('aria-current="true"', more)
        self.assertRegex(nav, r'<a href="/administration/" aria-current="page"[^>]*>')
        nav = self.nav(client.get("/administration/kits/"))
        self.assertRegex(nav, r'<a href="/administration/" aria-current="page"[^>]*>')
        nav = self.nav(client.get("/inspection/"))
        self.assertNotIn("is-current", nav)
        self.assertNotIn('aria-current="true"', nav)

    def test_administration_groups_its_pages_in_task_order(self):
        # Issue #894: people, vehicles and kits, what they share, the rules, then the system.
        # One vehicle's own settings are reached from that vehicle, not from cards of their own.
        html = (
            self.client_for(self.make_user(roles=["ADMINISTRATOR"]))
            .get("/administration/")
            .content.decode()
        )
        groups = re.findall(
            r'<section class="admin-group" aria-labelledby="admin-group-(\w+)">'
            r'\s*<h2 id="admin-group-\1">([^<]+)</h2>(.*?)</section>',
            html,
            re.S,
        )
        self.assertEqual(
            [(key, label) for key, label, _ in groups],
            [
                ("people", "People"),
                ("vehicles", "Vehicles and physical kits"),
                ("definitions", "Shared definitions"),
                ("rules", "Schedules and rules"),
                ("system", "System"),
            ],
        )
        titles = {
            key: re.findall(r'<span class="admin-card-title">([^<]+)</span>', body)
            for key, _, body in groups
        }
        # Issue #365: accounts are added before roles are given.
        self.assertEqual(titles["people"], ["Accounts", "Role administration"])
        self.assertEqual(titles["vehicles"], ["Vehicles", "Physical kits"])
        self.assertEqual(
            titles["definitions"],
            [
                "Kit definitions",
                "Kit definition files",
                "Checklists",
                "Item alternate names",
                "Deficiency categories and severity",
            ],
        )
        self.assertEqual(
            titles["rules"],
            [
                "Check schedules",
                "Kit and cabinet audits",
                "Expiration warnings",
                "Inspection sessions",
                "Crew assignments",
            ],
        )
        self.assertEqual(titles["system"], ["Outgoing mail", "System administrator access"])
        links = re.findall(r'<li><a href="(/administration/[^"]+)"', html)
        self.assertEqual(len(links), len(set(links)), "no page has two cards")

    def test_only_administrators_see_the_inspection_session_settings(self):
        # Issue #256 Part E: the resume limit is set by an Administrator only (SPEC 3.3, SES-8).
        html = (
            self.client_for(self.make_user(roles=["SUPERVISOR"]))
            .get("/administration/")
            .content.decode()
        )
        self.assertNotIn('href="/administration/inspection-sessions/"', html)
        self.assertNotIn('id="admin-group-system"', html)

    def test_administration_hides_groups_with_no_page_for_the_role(self):
        html = (
            self.client_for(self.make_user(roles=["SUPPLY_OFFICER"]))
            .get("/administration/")
            .content.decode()
        )
        self.assertEqual(
            re.findall(r'<h2 id="admin-group-\w+">([^<]+)</h2>', html),
            ["Vehicles and physical kits"],
        )
        self.assertIn('href="/administration/kit-instances/locations/"', html)

    def test_hidden_sections_are_still_denied_by_the_server(self):
        client = self.client_for(self.make_user(roles=["CREW"]))
        response = client.get("/administration/")
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("not available yet", response.content.decode())

    def test_administration_links_to_role_administration(self):
        client = self.client_for(self.make_user(roles=["ADMINISTRATOR"]))
        response = client.get("/administration/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="/administration/roles/"')

    def test_signed_out_visitors_go_to_sign_in_and_see_no_navigation(self):
        client = Client()
        for path in (
            "/",
            "/status/",
            "/fleet/readiness/",
            "/inspection/",
            "/problems/",
            "/administration/",
        ):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response["Location"], sign_in_location(path))

    def test_responses_are_not_cached(self):
        client = self.client_for(self.make_user(roles=["CREW"]))
        self.assertIn("no-store", client.get("/status/")["Cache-Control"])

    def test_only_get_is_allowed(self):
        client = self.client_for(self.make_user(roles=["CREW"]))
        self.assertEqual(client.post("/status/").status_code, 405)

    def test_old_fleet_placeholder_is_gone(self):
        # Fleet was merged into Vehicles (issue #194); readiness stays under /fleet/readiness/.
        client = self.client_for(self.make_user(roles=["CREW", "SUPERVISOR"]))
        self.assertEqual(client.get("/fleet/").status_code, 404)


@requires_full_install
class RoleLookupFailClosedTests(ShellTestCase):
    def test_unset_lookup_means_no_sections(self):
        with override_settings(CYA_ROLE_LOOKUP=None):
            client = self.client_for(self.make_user(roles=["ADMINISTRATOR"]))
            for path in ("/status/", "/administration/"):
                self.assertEqual(client.get(path).status_code, 403)
            with test_agency_modules({INVENTORY}):
                self.assertEqual(client.get("/inventory/").status_code, 403)
            home = client.get("/")
            self.assertNotContains(home, 'class="app-nav"')
            self.assertContains(home, 'action="/auth/logout/"')
            self.assertContains(home, '<input type="radio" name="theme" value="auto" checked>')
            self.assertContains(home, "No sections are available")

    def test_failing_lookup_means_no_sections_and_logs_only_the_class(self):
        user = self.make_user(roles=["ADMINISTRATOR"])
        with override_settings(CYA_ROLE_LOOKUP="cya.tests.test_shell.failing_lookup"):
            with self.assertLogs("cya.shell.navigation", "ERROR") as logs:
                response = self.client_for(user).get("/status/")
        self.assertEqual(response.status_code, 403)
        output = "\n".join(logs.output)
        self.assertIn("RuntimeError", output)
        self.assertNotIn("secret detail", output)

    def test_unknown_role_names_grant_nothing(self):
        with override_settings(CYA_ROLE_LOOKUP=LOOKUP):
            client = self.client_for(self.make_user(roles=["ROOT", "administrator"]))
            self.assertEqual(client.get("/administration/").status_code, 403)


@requires_full_install
@override_settings(CYA_ROLE_LOOKUP=LOOKUP)
class ShellMarkupTests(ShellTestCase):
    def page(self):
        return self.client_for(self.make_user(roles=["CREW"])).get("/status/").content.decode()

    def test_page_has_responsive_accessible_structure(self):
        html = self.page()
        self.assertIn('<html lang="en">', html)
        self.assertIn(
            'name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"',
            html,
        )
        self.assertIn('<a class="skip-link" href="#main">', html)
        self.assertIn('<body class="has-app-nav">', html)
        self.assertIn('<nav class="app-nav" aria-label="Main">', html)
        self.assertLess(html.index('class="site-header"'), html.index('<nav class="app-nav"'))
        self.assertLess(html.index('<nav class="app-nav"'), html.index('<main id="main"'))
        # More: a hamburger icon with a visible name, a real button that reports its state.
        more = re.search(r'<button id="app-nav-more".*?</button>', html, re.S).group(0)
        self.assertIn(
            'type="button" aria-label="More menu" aria-controls="app-nav-more-panel" '
            'aria-expanded="false"',
            more,
        )
        # #194 keeps "Menu" in the name; it starts with the visible label (WCAG 2.5.3).
        self.assertIn('<span class="app-nav-label">More</span>', more)
        self.assertIn('aria-hidden="true"', more)
        self.assertIn('id="app-nav-more-panel" class="app-nav-more-panel"', html)
        # Every icon is decorative; each place has a visible text label.
        self.assertEqual(html.count("<svg "), html.count('aria-hidden="true" focusable="false"'))
        self.assertEqual(html.count("<h1>"), 1)
        self.assertIn('<main id="main"', html)

    def test_theme_control_offers_auto_light_and_dark(self):
        html = self.page()
        # Issue #238: one compact radio group; each choice is named by its own label.
        self.assertIn('<fieldset class="theme-control">\n  <legend>Theme</legend>', html)
        for theme in ("auto", "light", "dark"):
            with self.subTest(theme=theme):
                self.assertRegex(
                    html,
                    rf'<label class="theme-choice"><input type="radio" name="theme" value="{theme}"'
                    rf"(?: checked)?><span>{theme.title()}</span></label>",
                )
        self.assertEqual(html.count('type="radio" name="theme"'), 3, "one theme group per page")
        css = render_to_string("shell/shell.css")
        rule = re.search(r"\.theme-choice \{[^}]*\}", css).group(0)
        self.assertIn("min-height: 48px", rule)
        self.assertLess(
            html.index('localStorage.getItem("cya-theme")'),
            html.index("<style>"),
            "saved theme must be applied before the page stylesheet can paint",
        )

    def test_connection_banner_is_an_alert_with_text(self):
        html = self.page()
        banner = re.search(r'<div id="connection-banner".*?</div>', html, re.S).group(0)
        self.assertIn('role="alert"', banner)
        self.assertIn("hidden", banner)
        self.assertIn("Connection lost.", banner)
        self.assertIn("Unconfirmed", banner)
        self.assertNotIn("not been recorded", banner)

    def test_touch_targets_and_responsive_css_are_present(self):
        css = render_to_string("shell/shell.css")
        self.assertGreaterEqual(css.count("min-height: 48px"), 4)
        self.assertIn("@media (min-width: 48rem)", css)
        self.assertIn("@media (min-width: 64rem)", css)
        self.assertIn("env(safe-area-inset-bottom)", css)
        self.assertIn("prefers-color-scheme: dark", css)
        self.assertIn(":focus-visible", css)

    def test_tablet_rail_lifts_its_more_panel_above_page_content(self):
        # PR #253 CI: without a z-index on the sticky rail, a positioned vehicle card painted over
        # the pop-out More panel at tablet width and took the theme and Sign out taps.
        css = render_to_string("shell/shell.css")
        rail = re.search(r"\.has-app-nav > \.app-nav \{[^}]*position: sticky[^}]*\}", css).group(0)
        self.assertIn("z-index: 20", rail)

    def test_signed_in_header_has_csrf_protected_sign_out(self):
        html = self.page()
        self.assertEqual(html.count('action="/auth/logout/"'), 1, "Sign out is in More, once")
        panel = html[html.index('id="app-nav-more-panel"') :]
        self.assertRegex(panel, r'<form method="post" action="/auth/logout/">')
        self.assertIn('name="theme"', panel)
        self.assertIn("csrfmiddlewaretoken", html)
        # Issue #238: the sidebar ends with who is signed in and a small Sign out link.
        account = panel[panel.index('<div class="nav-account">') :]
        self.assertRegex(account, r'<span class="nav-account-name">[^<]+</span>')
        self.assertIn('<button type="submit" class="link-button">Sign out</button>', account)
        self.assertLess(panel.index('id="shortcuts-open"'), panel.index('class="nav-account"'))
        self.assertIn('class="nav-quiet shortcuts-open"', panel)
        css = render_to_string("shell/shell.css")
        self.assertIn("min-height: 48px", re.search(r"\.link-button \{[^}]*\}", css).group(0))

    def test_user_text_is_escaped(self):
        user = self.make_user("9", ["CREW"], name="<script>alert(1)</script>")
        html = self.client_for(user).get("/status/").content.decode()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)


@requires_full_install
class SortableTableTemplateTests(TestCase):
    """Issue #194: these admin lists are marked for the shell's sort and filter enhancement."""

    TABLES = {
        "operations/admin_vehicles.html": "Filter this list",
        "operations/admin_templates.html": "Filter templates",
        "kits/admin_definitions.html": "Filter kits",
        "kits/kit_instances.html": "Filter kits on this vehicle",
    }

    def test_admin_lists_are_sortable_and_filterable(self):
        from django.template.loader import get_template

        for name, label in self.TABLES.items():
            with self.subTest(template=name):
                source = pathlib.Path(get_template(name).origin.name).read_text(encoding="utf-8")
                self.assertRegex(
                    source, rf'<table [^>]*data-sortable data-filter-label="{re.escape(label)}">'
                )

    def test_every_screen_table_has_a_name(self):
        # Issue #235 D6: a table found by table navigation is named like its scroll region.
        # The printed outage sheet is paper; its tables sit in labelled sections.
        templates = pathlib.Path(__file__).resolve().parents[1]
        for path in sorted(templates.rglob("templates/**/*.html")):
            if path.name == "vehicle_print.html":
                continue
            source = path.read_text(encoding="utf-8")
            for match in re.finditer(r"<table\b[^>]*>(\s*<caption)?", source):
                with self.subTest(template=path.name, at=match.start()):
                    tag = match.group(0)
                    self.assertTrue(
                        "aria-label" in tag or match.group(1),
                        f"{path.name}: unnamed table {tag[:80]}",
                    )

    def test_no_hidden_name_part_starts_with_an_ordinary_space(self):
        # Issues #553 and #560: NVDA in Chrome drops an ordinary space at the start of a visually
        # hidden part of a name, or just before it, and runs the words together ("Move upMedium").
        # A no-break space inside the hidden span keeps them apart: &nbsp; or \u00a0.
        root = pathlib.Path(__file__).resolve().parents[1]
        patterns = (
            re.compile(r'<span class="visually-hidden">[ \t\n]'),
            re.compile(r'[^>\s][ \t]+<span class="visually-hidden">'),
            re.compile(r'"visually-hidden",\s*"[ \t]'),
        )
        found = []
        for path in sorted(root.rglob("templates/**/*")):
            if path.suffix not in {".html", ".js"}:
                continue
            source = path.read_text(encoding="utf-8")
            for pattern in patterns:
                for match in pattern.finditer(source):
                    found.append(f"{path.relative_to(root)}: {match.group(0)!r}")
        self.assertEqual(found, [])

    def test_action_columns_are_not_sortable(self):
        from django.template.loader import get_template

        source = pathlib.Path(get_template("kits/kit_instances.html").origin.name).read_text(
            encoding="utf-8"
        )
        self.assertIn('<th scope="col" data-nosort>Change</th>', source)

    def test_script_reports_sort_state_and_filter_counts(self):
        js = render_to_string("shell/shell.js")
        for marker in (
            'setAttribute("aria-sort", direction)',
            'other.removeAttribute("aria-sort")',
            "Showing ",
            'th.hasAttribute("data-nosort")',
        ):
            self.assertIn(marker, js)


class BrandMarkTests(TestCase):
    """Owner phone check (#194): the app icon sits beside the name in the header."""

    def test_header_brand_shows_the_decorative_icon_beside_the_name(self):
        from django.template.loader import get_template

        html = render_to_string("shell/brand_mark.html")
        self.assertIn('aria-hidden="true"', html)
        self.assertIn('focusable="false"', html)
        base = pathlib.Path(get_template("shell/base.html").origin.name).read_text(encoding="utf-8")
        self.assertIn(
            '{% include "shell/brand_mark.html" %}<span class="brand-name">Check Your Ambulance</span>',
            base,
        )


class SafeAreaTests(TestCase):
    """Owner iPhone check (#194): without viewport-fit=cover iOS reports 0 safe-area insets and
    the tab bar ran into the rounded corners and home indicator."""

    def test_viewport_reports_safe_areas_and_the_shell_pads_by_them(self):
        from django.template.loader import get_template

        base = pathlib.Path(get_template("shell/base.html").origin.name).read_text(encoding="utf-8")
        self.assertIn(
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">',
            base,
        )
        css = render_to_string("shell/shell.css")
        for inset in ("top", "bottom", "left", "right"):
            self.assertIn(f"env(safe-area-inset-{inset})", css)
        self.assertIn("calc(6rem + env(safe-area-inset-left))", css)


class DateTimeFocusTests(TestCase):
    """Issue #194 evidence: date and time fields keep a focus ring while Tab moves through their parts."""

    def test_date_and_time_fields_show_a_ring_on_focus(self):
        css = render_to_string("shell/shell.css")
        self.assertIn('input[type="datetime-local"]:focus', css)
        self.assertIn('input[type="date"]:focus', css)
        # Chromium 157 matches only :focus-within while a part of the field has focus.
        self.assertIn('input[type="datetime-local"]:focus-within', css)


class SharedFormStyleTests(SimpleTestCase):
    """Issue #698: standalone forms use the application's established controls."""

    def test_form_fields_share_the_admin_form_control_styles(self):
        css = render_to_string("shell/shell.css")
        for selector in (
            ".admin-form input",
            ".form-fields input",
            ".admin-form select",
            ".form-fields select",
            ".admin-form textarea",
            ".form-fields textarea",
            '.admin-form [aria-invalid="true"]',
            '.form-fields [aria-invalid="true"]',
        ):
            with self.subTest(selector=selector):
                self.assertIn(selector, css)

    def test_sign_in_card_uses_tokens_and_keeps_a_48px_primary_action(self):
        css = render_to_string("shell/shell.css")
        self.assertIn(".sign-in-card", css)
        self.assertIn("border-radius: var(--radius-card)", css)
        self.assertIn(".sign-in-actions .button { width: 100%; }", css)
        self.assertIn(
            '.form-fields input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"])',
            css,
        )


class TapFeedbackTests(TestCase):
    """Issue #194 item 8: the shell's Saved toast and pressed state."""

    def test_toast_is_one_status_region_that_never_takes_focus(self):
        js = render_to_string("shell/shell.js")
        for marker in (
            'toastNode.setAttribute("role", "status")',
            "toast: showToast",
            "options.announce === false",
        ):
            self.assertIn(marker, js)
        self.assertNotIn("toastNode.focus", js)
        css = render_to_string("shell/shell.css")
        self.assertIn("pointer-events: none", css)
        self.assertIn("animation: none !important", css)
        self.assertIn(".button:active:not(:disabled)", css)


class SaveStateIndicatorTests(TestCase):
    STATES = {
        "pending": ("Saving", "save-state-pending"),
        "saved": ("Saved", "save-state-saved"),
        "failed": ("Not saved. Try again.", "save-state-failed"),
    }

    def test_every_state_has_text_and_an_icon_not_just_color(self):
        for state, (text, css_class) in self.STATES.items():
            with self.subTest(state=state):
                html = render_to_string("shell/save_state.html", {"state": state})
                self.assertIn(text, html)
                self.assertIn(css_class, html)
                self.assertIn('role="status"', html)
                self.assertRegex(
                    html, r'<span class="indicator-icon" aria-hidden="true">\S+</span>'
                )

    def test_states_use_distinct_icons(self):
        icons = {
            re.search(
                r'indicator-icon" aria-hidden="true">(\S+)<',
                render_to_string("shell/save_state.html", {"state": state}),
            ).group(1)
            for state in self.STATES
        }
        self.assertEqual(len(icons), 3)

    def test_script_treats_unknown_state_as_failed(self):
        js = render_to_string("shell/shell.js")
        self.assertIn('if (!labels[state]) { state = "failed"; }', js)


class SignInPagesUseTheShellTests(ShellTestCase):
    def test_sign_in_status_page_uses_the_shell(self):
        user = self.make_user()
        with override_settings(CYA_ROLE_LOOKUP=LOOKUP):
            response = self.client_for(user).get("/auth/status/")
        self.assertContains(response, 'class="skip-link"')
        self.assertContains(response, "Pat Example")

    def test_signed_out_page_does_not_look_signed_in(self):
        user = self.make_user()
        with mock.patch("cya.accounts.signin.record"):
            client = self.client_for(user)
            token = client.get("/auth/status/").cookies["csrftoken"].value
            response = client.post("/auth/logout/", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "/auth/logout/")
        self.assertNotContains(response, "Pat Example")


class AdministrationGroupTableTests(TestCase):
    def test_every_administration_page_is_in_exactly_one_group(self):
        from cya.shell.views import ADMINISTRATION_GROUPS, ADMINISTRATION_LINKS

        grouped = [name for _, _, _, names in ADMINISTRATION_GROUPS for name in names]
        self.assertEqual(len(grouped), len(set(grouped)))
        self.assertEqual(set(grouped), {name for name, *_ in ADMINISTRATION_LINKS})


class SectionTableTests(TestCase):
    def test_every_section_has_a_distinct_route_and_known_roles(self):
        keys = [s.key for s in navigation.SECTIONS]
        self.assertEqual(len(keys), len(set(keys)))
        for section in navigation.SECTIONS:
            self.assertTrue(section.roles and section.roles <= navigation.ALL_ROLES)
        self.assertEqual(
            navigation.section_by_key("administration").roles,
            frozenset({navigation.SUPERVISOR, navigation.SUPPLY_OFFICER, navigation.ADMINISTRATOR}),
        )


class SharedScriptDebugFlagTests(SimpleTestCase):
    """Shared shell scripts fail loudly on development pages (issue #314)."""

    def render(self):
        from django.test import RequestFactory

        return render_to_string(
            "shell/base.html", {"title": "Synthetic"}, request=RequestFactory().get("/")
        )

    def test_development_pages_carry_the_debug_flag_and_the_dialog_helper(self):
        with override_settings(DEBUG=True):
            html = self.render()
        self.assertIn('<html lang="en" data-cya-debug>', html)
        self.assertIn("root.CyaDialogs = api;", html)

    def test_production_pages_do_not(self):
        with override_settings(DEBUG=False):
            html = self.render()
        self.assertIn('<html lang="en">', html)
        self.assertNotIn('<html lang="en" data-cya-debug>', html)


def epoch_ms(text):
    return int(datetime.fromisoformat(text).timestamp()) * 1000


class ZoneRulesTests(SimpleTestCase):
    """The offsets a page carries for its browser to compare (TIME-6, issue #482)."""

    def offsets(self, name="America/New_York"):
        return zone_offsets(name, datetime(2026, 6, 1).date())

    def test_each_change_of_offset_has_its_last_second_before_and_first_after(self):
        offsets = dict(self.offsets())
        for change, before, after in (
            ("2025-11-02T06:00:00+00:00", -14400, -18000),
            ("2026-03-08T07:00:00+00:00", -18000, -14400),
            ("2026-11-01T06:00:00+00:00", -14400, -18000),
            ("2027-03-14T07:00:00+00:00", -18000, -14400),
        ):
            at = epoch_ms(change)
            self.assertEqual((offsets[at - 1000], offsets[at]), (before, after), change)

    def test_samples_span_the_past_year_and_the_next_about_monthly(self):
        instants = [at for at, _ in self.offsets("UTC")]
        self.assertLessEqual(instants[0], epoch_ms("2025-06-01T00:00:00+00:00"))
        self.assertGreaterEqual(instants[-1], epoch_ms("2027-06-01T00:00:00+00:00"))
        gaps = {later - earlier for earlier, later in zip(instants, instants[1:], strict=False)}
        self.assertEqual(gaps, {30 * 86400 * 1000})

    def test_every_offset_is_the_servers(self):
        zone = ZoneInfo("Australia/Lord_Howe")
        for at, offset in self.offsets("Australia/Lord_Howe"):
            instant = datetime.fromtimestamp(at / 1000, UTC)
            self.assertEqual(offset, instant.astimezone(zone).utcoffset().total_seconds())

    def test_no_rules_without_a_known_zone(self):
        self.assertIsNone(page_zone_rules(""))
        self.assertIsNone(page_zone_rules("Invalid/Zone"))
        rules = page_zone_rules("America/New_York", datetime(2026, 6, 1).date())
        self.assertEqual(rules["zone"], "America/New_York")
        self.assertEqual(rules["offsets"], [list(pair) for pair in self.offsets()])


@requires_full_install
@override_settings(CYA_ROLE_LOOKUP=LOOKUP)
class ZoneRulesMarkupTests(ShellTestCase):
    def test_agency_pages_carry_the_rules_before_the_shared_script(self):
        html = self.client_for(self.make_user(roles=["CREW"])).get("/status/").content.decode()
        match = re.search(
            r'<script id="cya-zone-rules" type="application/json">(.*?)</script>', html
        )
        self.assertIsNotNone(match)
        self.assertIn('"zone": "America/New_York"', match.group(1))
        self.assertLess(html.index('id="cya-zone-rules"'), html.index("CyaTimezones ="))

    def test_pages_without_an_agency_user_carry_none(self):
        self.assertEqual(_station_zone(None), "")
        self.assertEqual(_station_zone(SimpleNamespace(organization=None)), "")
        html = render_to_string("shell/base.html", {"title": "Signed out"})
        self.assertNotIn('id="cya-zone-rules"', html)
        self.assertIn("CyaTimezones =", html)
