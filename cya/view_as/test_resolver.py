"""How an administrator's open view-as access reaches their agency requests (TEN-15, #417)."""

import time

from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from cya.accounts.middleware import view_as_target
from cya.accounts.models import User
from cya.core.models import AuditEvent
from cya.routing import troubleshoot
from cya.routing.admin_middleware import SESSION_ADMIN_AUTH_TIME_KEY, SESSION_ADMIN_ID_KEY
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import SystemAdministrator, TroubleshootEnd, TroubleshootRequest
from cya.routing.test_troubleshoot_view_as import ViewAsCase
from cya.view_as.context import ViewAsRefused, bind, from_access
from cya.view_as.resolver import TROUBLESHOOT_HOME, ViewAsResolverMiddleware


class ResolverTests(ViewAsCase):
    def request(self, path="/", *, admin=True, auth_time=None):
        request = RequestFactory().get(path)
        request.session = {}
        if admin:
            request.session[SESSION_ADMIN_ID_KEY] = str(self.admin.pk)
            request.session[SESSION_ADMIN_AUTH_TIME_KEY] = (
                int(time.time()) if auth_time is None else auth_time
            )
        return request

    def run_resolver(self, request):
        seen = []

        def downstream(req):
            seen.append(getattr(req, "cya_view_as_context", None))
            return "passed"

        return ViewAsResolverMiddleware(downstream)(request), seen

    def test_an_open_access_binds_the_target_to_agency_requests(self):
        access = self.open_view_as()
        response, seen = self.run_resolver(self.request())
        self.assertEqual(response, "passed")
        self.assertEqual(seen, [from_access(access, str(self.admin.pk))])

    def test_no_session_no_access_or_stale_session_binds_nothing(self):
        self.assertEqual(self.run_resolver(self.request(admin=False))[1], [None])
        self.assertEqual(self.run_resolver(self.request())[1], [None])
        self.open_view_as()
        stale = int(time.time()) - 10**7
        self.assertEqual(self.run_resolver(self.request(auth_time=stale))[1], [None])
        SystemAdministrator.objects.using(ROUTING_ALIAS).filter(pk=self.admin.pk).update(
            active=False, deactivated_at=timezone.now()
        )
        self.assertEqual(self.run_resolver(self.request())[1], [None])

    def test_only_ending_and_signing_out_are_outside_view_as(self):
        access = self.open_view_as()
        context = from_access(access, str(self.admin.pk))
        for path in (
            reverse("system-admin-troubleshoot-end", args=[str(access.pk)]),
            reverse("system-admin-sign-out"),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.run_resolver(self.request(path))[1], [None])
        for name in ("system-admin-home", "system-admin-troubleshoot", "system-admin-agencies"):
            with self.subTest(name=name):
                self.assertEqual(self.run_resolver(self.request(reverse(name)))[1], [context])

    def test_an_access_that_stops_qualifying_ends_and_returns_to_troubleshooting(self):
        access = self.open_view_as()
        User.objects.filter(pk=self.users[0].pk).update(active=False)
        response, seen = self.run_resolver(self.request())
        self.assertEqual(seen, [])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], TROUBLESHOOT_HOME)
        end = TroubleshootEnd.objects.using(ROUTING_ALIAS).get(access_id=access.pk)
        self.assertEqual(end.how, TroubleshootEnd.TARGET_INELIGIBLE)

    def test_the_target_is_the_request_user_and_must_still_qualify(self):
        access = self.open_view_as()
        context = from_access(access, str(self.admin.pk))
        with bind(context, request=object()):
            self.assertEqual(view_as_target(context).pk, self.users[0].pk)
            User.objects.filter(pk=self.users[0].pk).update(active=False)
            with self.assertRaises(ViewAsRefused):
                view_as_target(context)


class ViewAsRequestLogTests(ViewAsCase):
    """End to end: the administrator's own client, with no injected context."""

    def test_each_request_is_logged_and_marked(self):
        access = self.open_view_as()
        response = self.client.get(reverse("status"))
        self.assertIn(response.status_code, (200, 302))
        self.assertEqual(response["X-CYA-View-As-Access"], str(access.pk))
        refused = self.client.post(reverse("status"))
        self.assertEqual(refused.status_code, 403)
        rows = TroubleshootRequest.objects.using(ROUTING_ALIAS).filter(access_id=access.pk)
        self.assertEqual(
            sorted((row.route_name, row.method, row.outcome) for row in rows),
            sorted(
                [
                    ("status", "GET", "SHOWN" if response.status_code == 200 else "REDIRECTED"),
                    ("status", "POST", "REFUSED"),
                ]
            ),
        )

    def test_an_ended_access_returns_to_troubleshooting_unlogged(self):
        access = self.open_view_as()
        troubleshoot.end_access(str(access.pk), administrator_id=str(self.admin.pk))
        response = self.client.get(reverse("status"))
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("X-CYA-View-As-Access", response)
        self.assertFalse(
            TroubleshootRequest.objects.using(ROUTING_ALIAS).filter(access_id=access.pk).exists()
        )

    def test_every_page_carries_the_banner_with_an_end_button(self):
        access = self.open_view_as()
        response = self.client.get(reverse("status"))
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertIn('class="view-as-banner"', page)
        self.assertIn(self.users[0].display_name, page)
        self.assertIn(self.agency.name, page)
        self.assertIn(self.admin.email, page)
        end = reverse("system-admin-troubleshoot-end", args=[str(access.pk)])
        self.assertIn(f'action="{end}"', page)
        self.assertNotIn(f'action="{reverse("sign-out")}"', page)

    def test_the_console_cannot_act_during_the_access_and_its_requests_are_logged(self):
        access = self.open_view_as()
        page = self.client.get(reverse("system-admin-agencies"))
        self.assertEqual(page.status_code, 403)
        add = self.client.post(
            reverse("system-admin-add"), {"email": "another@system.example.test"}
        )
        self.assertEqual(add.status_code, 403)
        self.assertEqual(SystemAdministrator.objects.using(ROUTING_ALIAS).count(), 1)
        rows = TroubleshootRequest.objects.using(ROUTING_ALIAS).filter(access_id=access.pk)
        self.assertEqual(
            sorted((row.route_name, row.method, row.outcome) for row in rows),
            [
                ("system-admin-add", "POST", "REFUSED"),
                ("system-admin-agencies", "GET", "REFUSED"),
            ],
        )
        ended = self.client.post(reverse("system-admin-troubleshoot-end", args=[str(access.pk)]))
        self.assertEqual(ended.status_code, 302)
        self.assertTrue(
            TroubleshootEnd.objects.using(ROUTING_ALIAS).filter(access_id=access.pk).exists()
        )
        self.assertEqual(self.client.get(reverse("system-admin-agencies")).status_code, 200)

    def test_a_permission_the_target_lacks_is_the_administrators_denied_action(self):
        from cya.routing.models import RoutingAuditEvent

        access = self.open_view_as()
        agency_audit = AuditEvent.objects.count()
        # In production the inner middleware turns the refusal into an error response, which
        # ViewAsMiddleware replaces with 403; the test client would otherwise re-raise it.
        self.client.raise_request_exception = False
        response = self.client.get(reverse("vehicle-admin-list"))
        self.assertEqual(response.status_code, 403)
        (event,) = RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(action="VIEW_AS_DENIED")
        self.assertEqual(event.new_snapshot["refusal_code"], "NOT_PERMITTED")
        self.assertEqual(event.new_snapshot["access_id"], str(access.pk))
        self.assertEqual(event.new_snapshot["target_user_id"], str(self.users[0].pk))
        self.assertEqual(event.new_snapshot["method"], "GET")
        self.assertEqual(AuditEvent.objects.count(), agency_audit)
