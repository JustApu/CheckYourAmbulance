"""Troubleshooting access reads only its scope, only read-only (SPEC TEN-8; issue #369 part B).

The required test (TEN-8) walks every route under /system-admin/troubleshoot/<access-id>/ with ids
outside the scope, another scope kind's pages, another administrator's access, and an expired or
ended access: each answers 404 and nothing is written. A route added there fails the test until it
is classified in SCOPE_ROUTES, and no export, download or search route is allowed.
"""

import time
from contextlib import contextmanager
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.management import call_command
from django.db import DatabaseError, connections
from django.http import HttpResponse
from django.test import Client, RequestFactory, TransactionTestCase
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization, User
from cya.core.models import AuditEvent
from cya.notifications.models import MailRelay
from cya.routing import names, offboarding, troubleshoot
from cya.routing import troubleshoot_read as read
from cya.routing.admin_middleware import SESSION_ADMIN_AUTH_TIME_KEY, SESSION_ADMIN_ID_KEY
from cya.routing.context import ROUTING_ALIAS, _session_read_only, use_agency
from cya.routing.middleware import AgencyMiddleware
from cya.routing.models import (
    Agency,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    SystemAdministrator,
    TroubleshootAccess,
    TroubleshootEnd,
)
from cya.routing.schema import code_migrations
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.agency import TEST_AGENCY_ID
from cya.testing.installed import installed, requires_module

if installed("vehicle_checks"):
    from cya.checklists.models import Vehicle

REASON = "Checks are missing for the night shift vehicles."
PREFIX = "/system-admin/troubleshoot/"
# Every route under <access_id>/, by name: the scope kind it serves and its id parameter.
SCOPE_ROUTES = {
    "system-admin-troubleshoot-access": (None, None),
    "system-admin-troubleshoot-configuration": ("CONFIGURATION", None),
    "system-admin-troubleshoot-vehicle": ("VEHICLES", "vehicle_id"),
    "system-admin-troubleshoot-user": ("USER", "user_id"),
    "system-admin-troubleshoot-end": ("POST", None),
}
FORBIDDEN_WORDS = ("export", "download", "search", "csv", "print", "find")
SECRET = "ciphertext-sentinel-must-never-appear"
FREE_TEXT_KEYS = {
    "password_ciphertext",
    "summary",
    "description",
    "explanation",
    "restrictions",
    "confirmation_explanation",
    "new_snapshot",
    "prior_snapshot",
}


def troubleshoot_routes():
    """(route, name) for every route under /system-admin/troubleshoot/."""

    def walk(resolver, prefix):
        for entry in resolver.url_patterns:
            if isinstance(entry, URLResolver):
                yield from walk(entry, prefix + str(entry.pattern))
            elif isinstance(entry, URLPattern):
                yield prefix + str(entry.pattern), entry.name

    return [
        (route, name)
        for route, name in walk(get_resolver(), "")
        if route.startswith("system-admin/troubleshoot/")
    ]


def admin_client(administrator):
    store = SessionStore()
    store[SESSION_ADMIN_ID_KEY] = str(administrator.pk)
    store[SESSION_ADMIN_AUTH_TIME_KEY] = int(time.time())
    store.save()
    client = Client()
    client.cookies[settings.SESSION_COOKIE_NAME] = store.session_key
    return client


def make_admin():
    return SystemAdministrator.objects.using(ROUTING_ALIAS).create(
        id=new_id(), email=f"admin-{new_id()[:8]}@system.example.test"
    )


@requires_module("vehicle_checks")
class ScopeCase(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        # The test agency, routed: its routing row records every migration, so the TEN-11 check
        # passes as it does for a migrated agency.
        self.agency = Agency.objects.using(ROUTING_ALIAS).create(
            id=TEST_AGENCY_ID,
            name="Agency 369 for tests",
            database_name=names.database_name(TEST_AGENCY_ID),
            applied_migrations=[list(pair) for pair in sorted(code_migrations())],
        )
        self.org = Organization.objects.create(
            id=TEST_AGENCY_ID, name="Agency 369 for tests", station_zone="UTC"
        )
        self.vehicles = [
            Vehicle.objects.create(organization=self.org, display_name=f"Unit {n}", number=f"M{n}")
            for n in range(3)
        ]
        self.users = [
            User.objects.create(
                organization=self.org,
                idp_issuer="https://accounts.google.com",
                idp_subject=f"subject-{n}-{new_id()}",
                email=f"crew{n}@example.test",
                display_name=f"Crew {n}",
            )
            for n in range(2)
        ]
        MailRelay.objects.create(
            organization=self.org,
            host="relay.example.test",
            port=587,
            tls_mode="STARTTLS",
            auth_mode="PASSWORD",
            username="relay-user",
            password_ciphertext=SECRET,
            sender="alerts@example.test",
        )
        self.admin = make_admin()
        self.client = admin_client(self.admin)

    def tearDown(self):
        # TRUNCATE (reset_sequences): users refuse DELETE (they keep attribution).
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def open(self, kind, ids=(), administrator=None, now=None):
        return troubleshoot.open_access(
            administrator_id=str((administrator or self.admin).pk),
            agency_id=TEST_AGENCY_ID,
            scope_kind=kind,
            scope_ids=[str(i) for i in ids],
            reason=REASON,
            operation_id=new_id(),
            now=now,
        )

    def writes(self):
        return (
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).count(),
            TroubleshootAccess.objects.using(ROUTING_ALIAS).count(),
            TroubleshootEnd.objects.using(ROUTING_ALIAS).count(),
            AuditEvent.objects.count(),
        )


class ReadOnlyConnectionTests(ScopeCase):
    def test_every_write_through_the_reader_fails(self):
        with read.agency_reader(TEST_AGENCY_ID):
            with self.assertRaises(DatabaseError):
                Organization.objects.create(name="Should not exist", station_zone="UTC")
            for statement in (
                "UPDATE organization SET name = name",
                "DELETE FROM vehicle WHERE 1 = 0",
                "INSERT INTO organization (id, name, station_zone, active) "
                "VALUES (UUID(), 'x', 'UTC', 1)",
            ):
                with self.subTest(statement=statement), self.assertRaises(DatabaseError):
                    with connections["default"].cursor() as cursor:
                        cursor.execute(statement)
        self.assertFalse(Organization.objects.filter(name="Should not exist").exists())

    def test_the_read_only_option_always_opens_a_new_connection(self):
        before = connections["default"]
        with use_agency(TEST_AGENCY_ID, read_only=True):
            self.assertIsNot(connections["default"], before)
            with connections["default"].cursor() as cursor:
                self.assertEqual(int(_session_read_only(cursor)), 1)
        self.assertIs(connections["default"], before)

    def test_a_suspended_fenced_or_behind_agency_is_not_read(self):
        cases = [
            {"state": Agency.SUSPENDED},
            {"maintenance": True},
            {"applied_migrations": [["cya_accounts", "0001_initial"]], "schema_generation": 7},
        ]
        for change in cases:
            with self.subTest(change=change):
                Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(**change)
                with self.assertRaises(read.AgencyUnavailable):
                    with read.agency_reader(TEST_AGENCY_ID):
                        pass
                Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(
                    state=Agency.ACTIVE,
                    maintenance=False,
                    applied_migrations=[list(pair) for pair in sorted(code_migrations())],
                    schema_generation=0,
                )

    # Issue #509: the state is checked again under the lease (TEN-14: troubleshooting stays
    # limited to active agencies). Each change is made at the point it matters, by wrapping
    # request_lease, as cya/view_as/test_offboarding does; no threads race.

    @contextmanager
    def before_the_lease(self, change):
        """Run change once, after agency_reader looked the agency up and before its lease."""
        real_lease = read.request_lease
        leases = []

        @contextmanager
        def lease(agency_id):
            if not leases:
                change()
            leases.append(agency_id)
            with real_lease(agency_id) as live:
                yield live

        with mock.patch.object(read, "request_lease", lease):
            yield leases

    def start_offboarding(self):
        offboarding.start_offboarding(
            TEST_AGENCY_ID, actor_id=str(self.admin.pk), operation_id=new_id(), reason=REASON
        )

    def suspend(self):
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(state=Agency.SUSPENDED)

    def test_a_state_change_before_the_lease_refuses_the_read(self):
        # Suspension first: leaving OFFBOARDING needs a cancellation record (its trigger).
        for change in (self.suspend, self.start_offboarding):
            with self.subTest(change=change.__name__):
                Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(
                    state=Agency.ACTIVE
                )
                ran = []
                with self.before_the_lease(change) as leases:
                    with self.assertRaises(read.AgencyUnavailable) as caught:
                        with read.agency_reader(TEST_AGENCY_ID):
                            ran.append(Organization.objects.count())
                self.assertEqual(caught.exception.args, ("agency_not_active",))
                self.assertEqual((len(leases), ran), (1, []))

    def test_view_as_refuses_an_agency_that_left_active_before_the_lease(self):
        ran = []

        def send():
            request = RequestFactory().get("/")
            request.session = SessionStore()
            view = AgencyMiddleware(lambda r: ran.append(r.cya_agency_id) or HttpResponse("ok"))
            return view(request)

        view_as = mock.Mock(agency_id=TEST_AGENCY_ID)
        with mock.patch("cya.view_as.context.current", return_value=view_as):
            self.assertEqual(send().status_code, 200)
            self.assertEqual(ran, [TEST_AGENCY_ID])
            with self.before_the_lease(self.start_offboarding):
                response = send()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(ran, [TEST_AGENCY_ID])

    def test_the_read_functions_return_only_their_fixed_fields(self):
        with read.agency_reader(TEST_AGENCY_ID):
            data = [
                read.configuration(TEST_AGENCY_ID),
                read.vehicle(TEST_AGENCY_ID, str(self.vehicles[0].pk)),
                read.user(TEST_AGENCY_ID, str(self.users[0].pk)),
            ]

        def keys(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    yield key
                    yield from keys(item)
            elif isinstance(value, list):
                for item in value:
                    yield from keys(item)

        found = {key for item in data for key in keys(item)}
        self.assertFalse(found & FREE_TEXT_KEYS, found & FREE_TEXT_KEYS)
        self.assertTrue(data[0]["mail_relay"]["password_set"])
        self.assertNotIn(SECRET, repr(data))


class ScopePageTests(ScopeCase):
    def test_configuration_access_shows_the_configuration_and_never_the_password(self):
        access = self.open("CONFIGURATION")
        page = self.client.get(f"{PREFIX}{access.pk}/configuration/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "relay.example.test")
        self.assertContains(page, "Agency 369 for tests")
        self.assertNotContains(page, SECRET)
        self.assertContains(self.client.get(f"{PREFIX}{access.pk}/"), "/configuration/")

    def test_vehicle_and_user_access_show_only_the_named_records(self):
        vehicle = self.vehicles[0]
        access = self.open("VEHICLES", [vehicle.pk])
        page = self.client.get(f"{PREFIX}{access.pk}/vehicles/{vehicle.pk}/")
        self.assertContains(page, "Unit 0")
        self.assertNotContains(page, "Unit 1")
        troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        account = self.users[0]
        access = self.open("USER", [account.pk])
        page = self.client.get(f"{PREFIX}{access.pk}/users/{account.pk}/")
        self.assertContains(page, "crew0@example.test")
        self.assertNotContains(page, account.idp_subject)

    def test_each_scope_page_has_one_heading(self):
        # #438: the shell's title is each page's one <h1> (Codex review of PR #444).
        vehicle, account = self.vehicles[0], self.users[0]
        pages = {}
        access = self.open("CONFIGURATION")
        pages["access"] = f"{PREFIX}{access.pk}/"
        pages["configuration"] = f"{PREFIX}{access.pk}/configuration/"
        for name, path in list(pages.items()):
            pages[name] = self.client.get(path)
        troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        access = self.open("VEHICLES", [vehicle.pk])
        pages["vehicle"] = self.client.get(f"{PREFIX}{access.pk}/vehicles/{vehicle.pk}/")
        troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        access = self.open("USER", [account.pk])
        pages["user"] = self.client.get(f"{PREFIX}{access.pk}/users/{account.pk}/")
        for name, page in pages.items():
            with self.subTest(page=name):
                self.assertEqual(page.status_code, 200)
                self.assertEqual(page.content.decode().count("<h1"), 1)

    def test_a_suspended_agency_answers_503(self):
        access = self.open("CONFIGURATION")
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(state=Agency.SUSPENDED)
        self.assertEqual(self.client.get(f"{PREFIX}{access.pk}/configuration/").status_code, 503)


class OpenByNameTests(ScopeCase):
    """Vehicles and users are named exactly in the open, never looked up first (#410 review)."""

    def post_open(self, kind, operation_id=None, **fields):
        return self.client.post(
            f"{PREFIX}open/",
            {
                "operation_id": operation_id or new_id(),
                "agency_id": TEST_AGENCY_ID,
                "scope_kind": kind,
                "reason": REASON,
                **fields,
            },
        )

    def opened(self, outcome="SUCCEEDED"):
        return list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(
                action=troubleshoot.OPENED, outcome=outcome
            )
        )

    def test_the_home_page_has_no_lookup_and_ignores_lookup_parameters(self):
        page = self.client.get(
            PREFIX, {"agency_id": TEST_AGENCY_ID, "scope_kind": "VEHICLES", "q": "Unit"}
        )
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'method="get"')
        for vehicle in self.vehicles:
            self.assertNotContains(page, str(vehicle.pk))
            self.assertNotContains(page, vehicle.display_name)
        page = self.client.get(
            PREFIX, {"agency_id": TEST_AGENCY_ID, "scope_kind": "USER", "q": "crew1@example.test"}
        )
        self.assertNotContains(page, str(self.users[1].pk))
        self.assertNotContains(page, "Crew 1")

    def test_the_form_asks_each_scope_only_for_its_own_fields(self):
        # #469: each block names its scopes; the script shows only the chosen one's.
        page = self.client.get(PREFIX).content.decode()
        self.assertEqual(page.count('name="email"'), 1)
        self.assertNotIn("user_email", page)
        self.assertNotIn("target_email", page)
        self.assertIn('<div data-scopes="VEHICLES">', page)
        self.assertIn('<div data-scopes="USER VIEW_AS">', page)
        vehicles = page.index('<div data-scopes="VEHICLES">')
        view_as = page.index('<div data-scopes="VIEW_AS">')
        self.assertGreater(page.index('name="vehicles"'), vehicles)
        self.assertLess(
            page.index('name="vehicles"'), page.index('<div data-scopes="USER VIEW_AS">')
        )
        self.assertGreater(page.index("patient information entered by mistake"), view_as)
        self.assertIn('querySelectorAll("[data-scopes]")', page)

    def test_one_email_field_serves_a_user_account_scope(self):
        response = self.post_open("USER", email="CREW1@example.test", user_email="x@example.test")
        self.assertEqual(response.status_code, 302)

    def test_vehicles_named_by_exact_number_open_with_their_ids(self):
        response = self.post_open("VEHICLES", vehicles="M0," + chr(10) + " m1 ")
        self.assertRedirects(response, PREFIX, fetch_redirect_response=False)
        access = TroubleshootAccess.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(access.scope_ids, sorted(str(v.pk) for v in self.vehicles[:2]))
        self.assertEqual(len(self.opened()), 1)
        self.assertFalse(self.opened("DENIED"))

    def test_a_vehicle_can_be_named_by_its_vin_and_a_shared_number_is_refused(self):
        vin = "1FDXE4FS8KDC12345"
        Vehicle.objects.filter(pk=self.vehicles[2].pk).update(number=None, key=vin)
        response = self.post_open("VEHICLES", vehicles=f"{vin.lower()}, M0")
        self.assertRedirects(response, PREFIX, fetch_redirect_response=False)
        access = TroubleshootAccess.objects.using(ROUTING_ALIAS).get()
        expected = sorted(str(v.pk) for v in (self.vehicles[0], self.vehicles[2]))
        self.assertEqual(access.scope_ids, expected)
        troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        Vehicle.objects.filter(pk=self.vehicles[1].pk).update(number="M0")
        response = self.post_open("VEHICLES", vehicles="M0")
        self.assertEqual(response.status_code, 409)
        (event,) = self.opened("DENIED")
        self.assertEqual(event.reason_code, troubleshoot.SCOPE_NOT_FOUND)

    def test_a_user_named_by_exact_email_opens_with_their_id(self):
        response = self.post_open("USER", email="CREW1@example.test")
        self.assertRedirects(response, PREFIX, fetch_redirect_response=False)
        access = TroubleshootAccess.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(access.scope_ids, [str(self.users[1].pk)])

    def test_a_name_that_does_not_match_is_refused_and_audited_without_the_identifiers(self):
        operation_id = new_id()
        for _attempt in range(2):  # a resubmitted form is a second recorded attempt
            response = self.post_open(
                "USER", operation_id=operation_id, email="nobody@example.test"
            )
            self.assertEqual(response.status_code, 409)
            self.assertContains(response, "the attempt was recorded", status_code=409)
        self.assertFalse(TroubleshootAccess.objects.using(ROUTING_ALIAS).exists())
        first, event = self.opened("DENIED")
        # Nothing derived from the email is kept: each attempt has its own random id.
        self.assertNotEqual(first.operation_id, event.operation_id)
        self.assertNotIn(operation_id, (str(first.operation_id), str(event.operation_id)))
        self.assertEqual(event.reason_code, troubleshoot.SCOPE_NOT_FOUND)
        self.assertEqual(str(event.agency_id), TEST_AGENCY_ID)
        self.assertEqual(str(event.actor_id), str(self.admin.pk))
        self.assertEqual(event.new_snapshot["reason"], REASON)
        self.assertEqual(event.new_snapshot["requested"], 1)
        self.assertNotIn("matched", event.new_snapshot)
        self.assertNotIn("nobody", str(event.new_snapshot))
        self.assertTrue(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(event_id=event.pk).exists()
        )
        # A partial match is refused too, and names no vehicle.
        response = self.post_open("VEHICLES", vehicles="M0, M9")
        self.assertEqual(response.status_code, 409)
        self.assertFalse(TroubleshootAccess.objects.using(ROUTING_ALIAS).exists())
        denied = self.opened("DENIED")
        self.assertEqual(len(denied), 3)
        self.assertNotIn("M0", str([e.new_snapshot for e in denied]))
        self.assertNotIn("M9", str([e.new_snapshot for e in denied]))

    def test_the_agency_log_shows_a_refused_attempt_as_refused(self):
        from types import SimpleNamespace

        from cya.routing.troubleshoot_agency import _entry

        state = {"administrator_email": "a@system.example.test", "scope_kind": "USER"}
        state.update(reason=REASON, requested=1)
        refused = _entry(
            SimpleNamespace(
                action=troubleshoot.OPENED,
                outcome="DENIED",
                recorded_at=timezone.now(),
                reason_code=troubleshoot.SCOPE_NOT_FOUND,
                new_snapshot={"values": {"state": state}},
            ),
            {},
        )
        self.assertTrue(refused["refused"])
        self.assertFalse(refused["opened"])
        self.assertEqual((refused["requested"], refused["reason"]), (1, REASON))

    def test_a_reused_form_id_with_different_names_records_each_attempt(self):
        operation_id = new_id()
        for email in ("nobody@example.test", "someone@example.test", "nobody@example.test"):
            response = self.post_open("USER", operation_id=operation_id, email=email)
            self.assertEqual(response.status_code, 409)
        denied = self.opened("DENIED")
        # Every attempt is its own event, a repeat of the first included.
        self.assertEqual(len(denied), 3)
        self.assertEqual(len({str(event.operation_id) for event in denied}), 3)
        self.assertNotIn(operation_id, {str(event.operation_id) for event in denied})
        outboxes = RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(
            event_id__in=[event.pk for event in denied]
        )
        self.assertEqual(outboxes.count(), 3)
        for event in denied:
            self.assertEqual(event.new_snapshot["requested"], 1)
            self.assertNotIn("nobody", str(event.new_snapshot))
            self.assertNotIn("someone", str(event.new_snapshot))
        # The same names under different form ids are different attempts too.
        self.post_open("VEHICLES", vehicles="X1")
        self.post_open("VEHICLES", vehicles="X1")
        self.assertEqual(len(self.opened("DENIED")), 5)

    def test_a_form_id_reused_for_a_different_match_is_refused_and_audited(self):
        operation_id = new_id()
        self.assertEqual(
            self.post_open("VEHICLES", operation_id=operation_id, vehicles="M0").status_code, 302
        )
        access = TroubleshootAccess.objects.using(ROUTING_ALIAS).get()
        troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        response = self.post_open("VEHICLES", operation_id=operation_id, vehicles="M1")
        self.assertEqual(response.status_code, 409)
        (event,) = self.opened("DENIED")
        self.assertEqual(event.reason_code, "OPERATION_ID_CONFLICT")
        self.assertNotIn("M1", str(event.new_snapshot))
        self.assertEqual(TroubleshootAccess.objects.using(ROUTING_ALIAS).count(), 1)

    def test_a_refusal_after_the_read_is_recorded_even_if_the_administrator_was_deactivated(self):
        SystemAdministrator.objects.using(ROUTING_ALIAS).filter(pk=self.admin.pk).update(
            active=False, deactivated_at=timezone.now()
        )
        troubleshoot.refuse_open(
            administrator_id=str(self.admin.pk),
            agency_id=TEST_AGENCY_ID,
            scope_kind="USER",
            reason=REASON,
            operation_id=new_id(),
            named=["nobody@example.test"],
        )
        (event,) = self.opened("DENIED")
        self.assertEqual(str(event.actor_id), str(self.admin.pk))
        self.assertNotIn("nobody", str(event.new_snapshot))

    def test_malformed_names_are_refused_before_the_agency_is_read_and_record_nothing(self):
        many = ",".join(f"M{n}" for n in range(11))
        for kind, fields in (
            ("VEHICLES", {"vehicles": ""}),
            ("VEHICLES", {"vehicles": many}),
            ("VEHICLES", {"vehicles": "M" * 51}),
            ("USER", {"email": ""}),
            ("USER", {"email": "not-an-email"}),
        ):
            with self.subTest(kind=kind, fields=fields):
                self.assertEqual(self.post_open(kind, **fields).status_code, 409)
        self.assertFalse(RoutingAuditEvent.objects.using(ROUTING_ALIAS).exists())

    def test_names_are_not_resolved_while_access_is_open(self):
        self.open("CONFIGURATION")
        response = self.post_open("USER", email="crew0@example.test")
        self.assertContains(response, "already have open access", status_code=409)
        self.assertFalse(self.opened("DENIED"))

    def test_no_name_ever_appears_in_a_url(self):
        responses = [
            self.post_open("USER", email="crew0@example.test"),
            self.post_open("VEHICLES", vehicles="M0"),
        ]
        for response in responses:
            location = response.get("Location", "")
            self.assertNotIn("crew0", location)
            self.assertNotIn("M0", location)
        self.assertNotContains(self.client.get(PREFIX), 'method="get"')


class RequiredOutOfScopeTests(ScopeCase):
    """SPEC TEN-8: out-of-scope attempts are refused, and nothing is returned or written."""

    def test_the_routes_are_classified_and_none_exports_downloads_or_searches(self):
        routes = troubleshoot_routes()
        scoped = {name for route, name in routes if "<str:access_id>" in route}
        self.assertEqual(scoped, set(SCOPE_ROUTES))
        for route, name in routes:
            with self.subTest(route=route):
                for word in FORBIDDEN_WORDS:
                    self.assertNotIn(word, route.lower())
                    self.assertNotIn(word, (name or "").lower())

    def urls(self, access, vehicle_ids, user_ids):
        """Every scoped GET URL of the access, with the given ids filled in."""
        out = []
        for name, (kind, parameter) in SCOPE_ROUTES.items():
            if kind == "POST":
                continue
            base = f"{PREFIX}{access.pk}/"
            if name.endswith("-access"):
                out.append((name, base))
            elif name.endswith("-configuration"):
                out.append((name, base + "configuration/"))
            elif parameter == "vehicle_id":
                out.extend((name, f"{base}vehicles/{v}/") for v in vehicle_ids)
            else:
                out.extend((name, f"{base}users/{u}/") for u in user_ids)
        return out

    def assert_refused_without_writes(self, client, urls):
        before = self.writes()
        for name, url in urls:
            with self.subTest(name=name, url=url):
                response = client.get(url)
                self.assertEqual(response.status_code, 404)
                for secret in (SECRET, "relay.example.test", "Unit ", "crew"):
                    self.assertNotContains(response, secret, status_code=404)
                self.assertEqual(client.post(url).status_code, 405)
        self.assertEqual(self.writes(), before)

    def test_every_scoped_route_refuses_what_the_access_does_not_cover(self):
        v0, v1, v2 = (str(v.pk) for v in self.vehicles)
        u0, u1 = (str(u.pk) for u in self.users)
        unknown = new_id()
        vehicles = self.open("VEHICLES", [v0])
        # Positive control: the access does work for what it covers.
        self.assertEqual(self.client.get(f"{PREFIX}{vehicles.pk}/vehicles/{v0}/").status_code, 200)
        self.assert_refused_without_writes(
            self.client,
            [
                (n, u)
                for n, u in self.urls(vehicles, [v1, v2, unknown, u0], [u0, v0, unknown])
                if not n.endswith("-access")
            ],
        )
        troubleshoot.end_access(vehicles.pk, administrator_id=str(self.admin.pk))

        user = self.open("USER", [u0])
        self.assertEqual(self.client.get(f"{PREFIX}{user.pk}/users/{u0}/").status_code, 200)
        self.assert_refused_without_writes(
            self.client,
            [
                (n, u)
                for n, u in self.urls(user, [v0, u0], [u1, unknown, v0])
                if not n.endswith("-access")
            ],
        )
        troubleshoot.end_access(user.pk, administrator_id=str(self.admin.pk))

        configuration = self.open("CONFIGURATION")
        self.assertEqual(
            self.client.get(f"{PREFIX}{configuration.pk}/configuration/").status_code, 200
        )
        self.assert_refused_without_writes(
            self.client,
            [
                (n, u)
                for n, u in self.urls(configuration, [v0], [u0])
                if not n.endswith(("-access", "-configuration"))
            ],
        )

    def test_another_administrators_access_and_unknown_ids_are_refused(self):
        theirs = self.open("CONFIGURATION", administrator=make_admin())
        v0, u0 = str(self.vehicles[0].pk), str(self.users[0].pk)
        self.assert_refused_without_writes(self.client, self.urls(theirs, [v0], [u0]))
        made_up = TroubleshootAccess(id=new_id())
        self.assert_refused_without_writes(self.client, self.urls(made_up, [v0], [u0]))

    def test_an_ended_or_expired_access_is_refused(self):
        v0 = str(self.vehicles[0].pk)
        ended = self.open("VEHICLES", [v0])
        troubleshoot.end_access(ended.pk, administrator_id=str(self.admin.pk))
        self.assert_refused_without_writes(self.client, self.urls(ended, [v0], []))
        expired = self.open("VEHICLES", [v0], now=timezone.now() - timedelta(hours=4, minutes=1))
        # The first request that finds it expired records its end; then nothing more is written.
        self.assertEqual(self.client.get(f"{PREFIX}{expired.pk}/").status_code, 404)
        self.assertTrue(
            TroubleshootEnd.objects.using(ROUTING_ALIAS).filter(access_id=expired.pk).exists()
        )
        self.assert_refused_without_writes(self.client, self.urls(expired, [v0], []))

    def test_signed_out_requests_never_reach_the_routes(self):
        access = self.open("CONFIGURATION")
        for _name, url in self.urls(access, [str(self.vehicles[0].pk)], []):
            with self.subTest(url=url):
                response = Client().get(url)
                self.assertIn(response.status_code, (302, 303))
                self.assertNotContains(response, "relay.example.test", status_code=302)
