"""Read-only access for an offboarding agency's Administrators (SPEC 14.0.0 TEN-14, AC-44(1), (2)
and (6); issue #335 part B).

End to end against the test agency, which gets a routing row and a verified domain
(cya.testing.stubs.register_stub_agency), with the offline Google stub. Whether a user holds the
Administrator role is decided by a patched is_administrator (role grants have their own tests):
accounts whose email starts with "admin" are Administrators.
"""

import inspect
from contextlib import contextmanager
from datetime import timedelta
from unittest import mock

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.middleware import SESSION_USER_KEY
from cya.routing import middleware, offboarding
from cya.routing.audit import RoutingActor
from cya.routing.context import ROUTING_ALIAS
from cya.routing.middleware import SESSION_AGENCY_KEY
from cya.routing.models import RoutingAuditEvent, RoutingAuditOutbox
from cya.routing.test_domains import make_admin
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.agency import TEST_AGENCY_ID
from cya.testing.stubs import STUB_HOSTED_DOMAIN, stub_google_settings
from cya.tests.test_agency_signin import AgencySignInMixin
from cya.view_as import routes
from cya.view_as.context import current_frame, guard_effect
from cya.view_as.offboarding import (
    ENDED_TEXT,
    OffboardingAuditMiddleware,
    OffboardingMiddleware,
)

REASON = "The agency's subscription ended on 2026-12-31."
ADMIN_EMAIL = f"admin@{STUB_HOSTED_DOMAIN}"
CREW_EMAIL = f"crew@{STUB_HOSTED_DOMAIN}"


def _is_administrator(user):
    return user.email.startswith("admin")


class OffboardingAccessCase(RoutingAuditCleanup, AgencySignInMixin, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.start_stubs(auto_enroll=True)
        self.system_admin = make_admin()
        self.admin = self.account(ADMIN_EMAIL, sub="admin-1")
        self.crew = self.account(CREW_EMAIL, sub="crew-1")
        patcher = mock.patch(
            "cya.view_as.offboarding.is_administrator", side_effect=_is_administrator
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        # TRUNCATE (reset_sequences): users refuse DELETE (they keep attribution).
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def start_offboarding(self, now=None):
        return offboarding.start_offboarding(
            TEST_AGENCY_ID,
            actor_id=str(self.system_admin.pk),
            operation_id=new_id(),
            reason=REASON,
            now=now,
        )

    def cancel_offboarding(self):
        return offboarding.cancel_offboarding(
            TEST_AGENCY_ID,
            actor_id=str(self.system_admin.pk),
            operation_id=new_id(),
            reason=REASON,
        )

    def offboarding_starts_before_the_lease(self):
        """Offboarding starts after the agency was selected as active, before its request lease."""
        real_lease = middleware.request_lease
        started = []

        @contextmanager
        def lease(agency_id):
            if not started:
                started.append(self.start_offboarding())
            with real_lease(agency_id) as live:
                yield live

        return mock.patch.object(middleware, "request_lease", lease)

    def denials(self):
        return self.routing_events("OFFBOARDING_DENIED")

    def routing_events(self, action):
        return list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action=action)
            .order_by("recorded_at", "id")
        )

    def assert_recorded_in_routing(self, action, record):
        [event] = self.routing_events(action)
        self.assertEqual(event.actor_kind, RoutingAuditEvent.AGENCY_USER)
        self.assertEqual(event.actor_id, str(self.admin.pk))
        self.assertEqual(event.outcome, "SUCCEEDED")
        self.assertEqual((event.target_type, event.target_id), ("agency_offboarding", record.pk))
        self.assertEqual(str(event.agency_id), TEST_AGENCY_ID)
        self.assertTrue(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(event=event).exists()
        )


@override_settings(**stub_google_settings())
class OffboardingSignInTests(OffboardingAccessCase):
    def test_an_administrator_signs_in_and_reads(self):
        record = self.start_offboarding()
        response = self.sign_in("admin-1", client=self.client)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session[SESSION_AGENCY_KEY], TEST_AGENCY_ID)
        self.assertEqual(self.client.get("/auth/status/").status_code, 200)
        self.assertEqual(self.denials(), [])
        # The agency's database is read-only: the sign-in is recorded in the routing audit log,
        # with a copy queued for the agency's own log (TEN-9), and not by the agency's sink.
        self.assert_recorded_in_routing("OFFBOARDING_SIGN_IN", record)
        self.assertNotIn("SIGN_IN", self.actions())

    def test_every_other_user_is_refused_with_the_service_ended(self):
        self.start_offboarding()
        response = self.sign_in("crew-1", client=self.client)
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "service has ended", status_code=403)
        # Recorded in the routing audit log: the agency's database is read-only.
        self.assertEqual(self.agency_refusals(), [])
        self.assertEqual(self.routing_refusals(), ["AGENCY_SERVICE_ENDED"])
        self.assertNotIn(SESSION_USER_KEY, self.client.session)

    def test_no_account_is_bound_or_enrolled_while_offboarding(self):
        self.start_offboarding()
        unbound = self.account(f"admin-unbound@{STUB_HOSTED_DOMAIN}")
        response = self.sign_in(
            "admin-2", client=self.client, email=f"admin-unbound@{STUB_HOSTED_DOMAIN}"
        )
        self.assertEqual(response.status_code, 403)
        unbound.refresh_from_db()
        self.assertIsNone(unbound.idp_subject)
        response = self.sign_in("new-1", client=self.client, email=f"new@{STUB_HOSTED_DOMAIN}")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(type(self.admin).objects.filter(idp_subject="new-1").exists())

    def test_once_the_drop_is_due_even_an_administrator_is_refused(self):
        # Started 91 days ago: the drop is due though it has not run (AC-44(6)).
        self.start_offboarding(now=timezone.now() - timedelta(days=91))
        response = self.sign_in("admin-1", client=self.client)
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "service has ended", status_code=403)
        # No agency was selected, so the refusal is recorded in the routing database (TEN-5).
        self.assertEqual(self.routing_refusals(), ["AGENCY_SERVICE_ENDED"])

    def test_a_sign_in_that_selected_the_agency_active_gets_the_offboarding_rules(self):
        with self.offboarding_starts_before_the_lease():
            response = self.sign_in("crew-1", client=self.client)
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "service has ended", status_code=403)
        self.assertNotIn(SESSION_USER_KEY, self.client.session)

    def test_an_administrator_whose_sign_in_selected_active_signs_in_read_only(self):
        with self.offboarding_starts_before_the_lease():
            self.assertEqual(self.sign_in("admin-1", client=self.client).status_code, 200)
        self.assertEqual(self.client.post(reverse("api-view-preferences"), {}).status_code, 403)
        self.assertEqual(self.client.get("/auth/status/").status_code, 200)

    def test_cancelling_lets_every_user_sign_in_again(self):
        self.start_offboarding()
        self.cancel_offboarding()
        self.assertEqual(self.sign_in("crew-1", client=self.client).status_code, 200)


@override_settings(**stub_google_settings())
class OffboardingSessionTests(OffboardingAccessCase):
    def test_another_users_session_ends_when_offboarding_starts(self):
        self.assertEqual(self.sign_in("crew-1", client=self.client).status_code, 200)
        self.start_offboarding()
        response = self.client.get("/auth/status/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.content.decode(), ENDED_TEXT)
        self.assertNotIn(SESSION_USER_KEY, self.client.session)

    def test_an_administrators_session_continues_read_only(self):
        self.assertEqual(self.sign_in("admin-1", client=self.client).status_code, 200)
        self.start_offboarding()
        self.assertEqual(self.client.get("/auth/status/").status_code, 200)

    def test_a_write_is_refused_and_recorded_as_the_administrators_denied_action(self):
        self.assertEqual(self.sign_in("admin-1", client=self.client).status_code, 200)
        record = self.start_offboarding()
        response = self.client.post(reverse("api-view-preferences"), {})
        self.assertEqual(response.status_code, 403)
        [event] = self.denials()
        self.assertEqual(event.actor_kind, RoutingAuditEvent.AGENCY_USER)
        self.assertEqual(event.actor_id, str(self.admin.pk))
        self.assertEqual(event.outcome, "DENIED")
        self.assertEqual(event.reason_code, "METHOD_NOT_READ_ONLY")
        self.assertEqual((event.target_type, event.target_id), ("agency_offboarding", record.pk))
        self.assertEqual(str(event.agency_id), TEST_AGENCY_ID)
        self.assertEqual(event.new_snapshot["route_name"], "api-view-preferences")
        self.assertEqual(event.new_snapshot["user_id"], str(self.admin.pk))

    def test_signing_out_ends_the_session_and_is_recorded(self):
        self.assertEqual(self.sign_in("admin-1", client=self.client).status_code, 200)
        record = self.start_offboarding()
        response = self.client.post("/auth/logout/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SESSION_USER_KEY, self.client.session)
        self.assert_recorded_in_routing("OFFBOARDING_SIGN_OUT", record)
        self.assertNotIn("SIGN_OUT", self.actions())
        self.assertEqual(self.denials(), [])

    def test_the_offboarding_agency_connection_is_never_writable(self):
        # TEN-14: the agency database is reached only through a read-only, screened connection,
        # for sign-in (admitted and refused), reads, a refused write and sign-out alike.
        self.assertNotIn("writable", inspect.signature(middleware.agency_request).parameters)
        real_use_agency = middleware.use_agency
        connections_used = []

        def use_agency(agency_id, database_name, **options):
            connections_used.append(options)
            return real_use_agency(agency_id, database_name, **options)

        self.start_offboarding()
        with mock.patch.object(middleware, "use_agency", use_agency):
            self.assertEqual(self.sign_in("crew-1", client=self.client).status_code, 403)
            self.assertEqual(self.sign_in("admin-1", client=self.client).status_code, 200)
            self.assertEqual(self.client.get("/auth/status/").status_code, 200)
            self.assertEqual(self.client.post(reverse("api-view-preferences"), {}).status_code, 403)
            self.assertEqual(self.client.post("/auth/logout/").status_code, 200)
        self.assertGreaterEqual(len(connections_used), 5)
        for options in connections_used:
            self.assertEqual(options, {"read_only": True, "guard_statements": True})

    def test_a_request_that_selected_the_agency_active_gets_the_offboarding_rules(self):
        self.assertEqual(self.sign_in("crew-1", client=self.client).status_code, 200)
        with self.offboarding_starts_before_the_lease():
            response = self.client.get("/auth/status/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.content.decode(), ENDED_TEXT)
        self.assertNotIn(SESSION_USER_KEY, self.client.session)

    def test_an_administrators_request_that_selected_active_is_read_only(self):
        self.assertEqual(self.sign_in("admin-1", client=self.client).status_code, 200)
        with self.offboarding_starts_before_the_lease():
            response = self.client.post(reverse("api-view-preferences"), {})
        self.assertEqual(response.status_code, 403)
        [event] = self.denials()
        self.assertEqual(event.reason_code, "METHOD_NOT_READ_ONLY")

    def test_once_the_drop_is_due_the_session_is_refused(self):
        self.assertEqual(self.sign_in("admin-1", client=self.client).status_code, 200)
        self.start_offboarding(now=timezone.now() - timedelta(days=91))
        self.assertEqual(self.client.get("/auth/status/").status_code, 403)
        self.assertNotIn(SESSION_AGENCY_KEY, self.client.session)


class OffboardingFrameTests(RoutingAuditCleanup, TransactionTestCase):
    """The two middlewares around a stub view: effects, downloads and a missing audit layer."""

    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        from cya.accounts.models import Organization
        from cya.testing.stubs import register_stub_agency

        Organization.objects.create(name="Sample Agency", station_zone="UTC")
        register_stub_agency()
        self.record = offboarding.start_offboarding(
            TEST_AGENCY_ID,
            actor_id=str(make_admin().pk),
            operation_id=new_id(),
            reason=REASON,
        )
        self.user = mock.Mock(pk=new_id(), email=ADMIN_EMAIL)
        patcher = mock.patch(
            "cya.view_as.offboarding.is_administrator", side_effect=_is_administrator
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def request(self, method="get", path=None):
        request = getattr(RequestFactory(), method)(path or reverse("fleet-readiness"))
        request.session = SessionStore()
        request.cya_agency_id = TEST_AGENCY_ID
        request.cya_offboarding_id = str(self.record.pk)
        request.cya_user = self.user
        return request

    def run_stack(self, request, view):
        inner = OffboardingMiddleware(view)
        return OffboardingAuditMiddleware(inner)(request)

    def denials(self):
        return list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(action="OFFBOARDING_DENIED")
        )

    def test_a_read_runs_inside_a_frame(self):
        seen = []

        def view(request):
            seen.append(current_frame() is not None)
            return HttpResponse("ok")

        response = self.run_stack(self.request(), view)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen, [True])
        self.assertIsNone(current_frame())

    def test_an_export_download_is_allowed(self):
        def view(request):
            response = HttpResponse("a,b\n", content_type="text/csv")
            response["Content-Disposition"] = 'attachment; filename="records.csv"'
            return response

        response = self.run_stack(self.request(), view)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.denials(), [])

    def test_sending_email_is_refused_and_recorded(self):
        def view(request):
            guard_effect("SMTP_SEND")
            return HttpResponse("sent")

        response = self.run_stack(self.request(), view)
        self.assertEqual(response.status_code, 403)
        [event] = self.denials()
        self.assertEqual(event.reason_code, "SMTP_SEND")
        self.assertEqual(event.actor_id, str(self.user.pk))

    def test_a_route_not_marked_readable_is_refused(self):
        with mock.patch(
            "cya.view_as.offboarding.route_is_readable_while_offboarding", return_value=False
        ):
            response = self.run_stack(self.request(), lambda request: HttpResponse("ok"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual([e.reason_code for e in self.denials()], ["ROUTE_NOT_READABLE"])

    def test_a_non_administrator_is_refused_and_signed_out(self):
        self.user.email = CREW_EMAIL
        request = self.request()
        request.session[SESSION_USER_KEY] = str(self.user.pk)
        called = []
        response = self.run_stack(request, lambda r: called.append(r) or HttpResponse("ok"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(called, [])
        self.assertNotIn(SESSION_USER_KEY, request.session)
        self.assertEqual(self.denials(), [])

    def test_without_the_audit_middleware_it_fails_closed(self):
        response = OffboardingMiddleware(lambda request: HttpResponse("ok"))(self.request())
        self.assertEqual(response.status_code, 503)

    def test_a_request_of_an_agency_not_offboarding_is_untouched(self):
        request = self.request()
        request.cya_offboarding_id = None
        response = self.run_stack(request, lambda r: HttpResponse("ok", status=201))
        self.assertEqual(response.status_code, 201)


class OffboardingMarksTests(TransactionTestCase):
    databases = set()

    def test_the_readable_routes_are_agency_routes_from_the_inventory(self):
        self.assertTrue(routes.READABLE_WHILE_OFFBOARDING <= routes.URL_ROUTE_NAMES)
        for name in routes.READABLE_WHILE_OFFBOARDING:
            # The console's routes; system-administrator-access is the agency's own page.
            self.assertFalse(name.startswith("system-admin-"), name)
        for name in ("sign-in", "sign-in-callback", "sign-out", "contact-intake"):
            self.assertNotIn(name, routes.READABLE_WHILE_OFFBOARDING)
        self.assertNotIn("vehicle-live-updates", routes.READABLE_WHILE_OFFBOARDING)
        self.assertIn("api-deficiency-photos", routes.READABLE_WHILE_OFFBOARDING)
        self.assertIn("api-deficiency-photo-image", routes.READABLE_WHILE_OFFBOARDING)
        # Exports stay readable so the agency can take its records.
        for name in ("kit-library-export", "vehicle-file-export", "inspection-vehicle-print"):
            self.assertTrue(routes.route_is_readable_while_offboarding(name), name)
        self.assertFalse(routes.route_is_readable_while_offboarding("no-such-route"))

    def test_an_agency_user_actor_is_named_by_id(self):
        user_id = new_id()
        actor = RoutingActor.agency_user(user_id)
        self.assertEqual((actor.kind, actor.id), (RoutingAuditEvent.AGENCY_USER, user_id))
        with self.assertRaises(ValueError):
            RoutingActor(RoutingAuditEvent.AGENCY_USER, None)
