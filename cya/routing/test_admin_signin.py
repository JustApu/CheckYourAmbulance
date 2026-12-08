"""System-administrator identity binding and request authorization (SPEC TEN-8, issue #366)."""

import time
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.integrations import IdentityRejected, VerifiedIdentity
from cya.routing import admin_signin, admin_views
from cya.routing.admin_lifecycle import (
    AdminLifecycleRefused,
    add_system_administrator,
    bootstrap_system_administrator,
    deactivate_system_administrator,
    recover_system_administrator,
)
from cya.routing.admin_middleware import (
    SESSION_ADMIN_AUTH_TIME_KEY,
    SESSION_ADMIN_ID_KEY,
    SystemAdministratorMiddleware,
)
from cya.routing.admin_signin import (
    SystemAdminSignInRefused,
    bind_or_find,
    system_admin_google_config,
    verify_identity,
)
from cya.routing.admin_views import sign_out
from cya.routing.context import ROUTING_ALIAS
from cya.routing.middleware import SESSION_AGENCY_KEY, AgencyMiddleware
from cya.routing.models import RoutingAuditEvent, SystemAdministrator
from cya.routing.tests import RoutingAuditCleanup

DOMAIN = "system.example.test"
ISSUER = "https://accounts.google.com"


def identity(email="person@system.example.test", subject="google-subject"):
    return VerifiedIdentity(
        issuer=ISSUER,
        subject=subject,
        email=email,
        display_name="Synthetic Admin",
        hosted_domain=DOMAIN,
    )


class SystemAdminConfigTests(SimpleTestCase):
    @override_settings(
        CYA_SYSTEM_ADMIN_DOMAIN=DOMAIN,
        CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID="admin-client-id",
        CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_SECRET="synthetic-secret",
        CYA_SYSTEM_ADMIN_GOOGLE_REDIRECT_URI="https://app.example.test/system-admin/callback/",
    )
    def test_admin_oauth_uses_its_own_domain_and_callback_configuration(self):
        config = system_admin_google_config()
        self.assertEqual(config.hosted_domain, DOMAIN)
        self.assertEqual(config.client_id, "admin-client-id")
        self.assertEqual(config.redirect_uri, "https://app.example.test/system-admin/callback/")

    @override_settings(
        CYA_SYSTEM_ADMIN_DOMAIN=DOMAIN,
        CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID="admin-client-id",
        CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_SECRET="synthetic-secret",
        CYA_SYSTEM_ADMIN_GOOGLE_REDIRECT_URI="http://public.example.test/callback/",
    )
    def test_public_http_callback_is_refused(self):
        with self.assertRaises(RuntimeError):
            system_admin_google_config()

    @override_settings(
        CYA_SYSTEM_ADMIN_DOMAIN=DOMAIN,
        CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID="admin-client-id",
    )
    def test_email_domain_must_match_even_when_the_hosted_domain_matches(self):
        claims = identity("person@agency.example.test")
        with mock.patch(
            "cya.routing.admin_signin.GoogleIdTokenVerifier.verify", return_value=claims
        ):
            with self.assertRaises(IdentityRejected) as caught:
                verify_identity("synthetic-token", nonce="nonce", key_provider=object())
        self.assertEqual(caught.exception.reason, "wrong_email_domain")

    @override_settings(
        CYA_SYSTEM_ADMIN_DOMAIN=DOMAIN,
        CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID="admin-client-id",
    )
    def test_matching_email_is_canonicalized_before_lookup(self):
        claims = identity("Person@SYSTEM.EXAMPLE.TEST")
        with mock.patch(
            "cya.routing.admin_signin.GoogleIdTokenVerifier.verify", return_value=claims
        ):
            result = verify_identity("synthetic-token", nonce="nonce", key_provider=object())
        self.assertEqual(result.email, "person@system.example.test")


class AdminMiddlewareTests(SimpleTestCase):
    def test_admin_path_hides_agency_identity_and_skips_agency_selection(self):
        request = RequestFactory().get("/system-admin/sign-in/")
        request.session = SessionStore()
        request.session["cya_user_id"] = new_id()
        request.session["cya_auth_time"] = int(time.time())
        request.session[SESSION_AGENCY_KEY] = new_id()
        request.session.modified = False
        original_user_id = request.session["cya_user_id"]

        def handle(inner_request):
            self.assertTrue(inner_request.cya_system_admin_route)
            self.assertNotIn("cya_user_id", inner_request.session)
            self.assertNotIn(SESSION_AGENCY_KEY, inner_request.__dict__)
            return HttpResponse("ok")

        response = SystemAdministratorMiddleware(AgencyMiddleware(handle))(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(request.session["cya_user_id"], original_user_id)
        self.assertFalse(request.session.modified)

    def test_agency_only_session_is_redirected_from_protected_admin_route(self):
        request = RequestFactory().get(
            "/system-admin/administrators/00000000-0000-7000-8000-000000000001/deactivate/"
        )
        request.session = SessionStore()
        request.session["cya_user_id"] = new_id()
        request.session["cya_auth_time"] = int(time.time())
        request.session[SESSION_AGENCY_KEY] = new_id()
        response = SystemAdministratorMiddleware(
            lambda _request: self.fail("agency identity reached the protected admin view")
        )(request)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/system-admin/sign-in/")


@override_settings(CYA_SYSTEM_ADMIN_DOMAIN=DOMAIN)
class SystemAdminRoutingCase(RoutingAuditCleanup, TransactionTestCase):
    databases = {ROUTING_ALIAS}

    def test_invitation_binds_once_and_records_the_binding(self):
        invite = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="person@system.example.test"
        )
        result = bind_or_find(identity(), operation_id=new_id(), correlation_id=new_id())
        self.assertEqual(result.pk, invite.pk)
        self.assertEqual((result.issuer, result.subject), (ISSUER, "google-subject"))
        bound_event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(
            action="SYSTEM_ADMIN_BOUND"
        )
        signin_event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(
            action="SYSTEM_ADMIN_SIGN_IN"
        )
        self.assertEqual(bound_event.actor_kind, RoutingAuditEvent.SYSTEM_ADMIN)
        self.assertEqual(bound_event.actor_id, invite.pk)
        self.assertEqual(bound_event.target_id, invite.pk)
        self.assertEqual(signin_event.actor_id, invite.pk)
        self.assertEqual(signin_event.target_id, invite.pk)
        self.assertEqual(signin_event.actor_kind, RoutingAuditEvent.SYSTEM_ADMIN)
        self.assertEqual(signin_event.outcome, "SUCCEEDED")
        self.assertIsNone(signin_event.agency_id)
        # Once bound, changing the email no longer changes the identity key.
        second_identity = identity("other@system.example.test")
        self.assertEqual(
            bind_or_find(second_identity, operation_id=new_id(), correlation_id=new_id()).pk,
            invite.pk,
        )
        self.assertEqual(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action="SYSTEM_ADMIN_SIGN_IN", outcome="SUCCEEDED")
            .count(),
            2,
        )

    @override_settings(
        CYA_SYSTEM_ADMIN_DOMAIN=DOMAIN,
        CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID="synthetic-admin-client",
        CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_SECRET="synthetic-admin-secret",
        CYA_SYSTEM_ADMIN_GOOGLE_REDIRECT_URI="https://testserver/system-admin/callback/",
    )
    def test_a_successful_callback_signs_in_and_opens_the_console(self):
        # The whole callback through the URL and middleware, with only Google stubbed: the
        # success page once raised TypeError (format_html without arguments), so every
        # successful sign-in answered 500 after it was bound and audited (#371 cutover).
        invite = SystemAdministrator.objects.using(ROUTING_ALIAS).create(email=identity().email)
        start = self.client.get("/system-admin/sign-in/", secure=True)
        self.assertEqual(start.status_code, 302)
        state = parse_qs(urlparse(start["Location"]).query)["state"][0]
        provider = mock.Mock()
        provider.exchange_code.return_value = "synthetic-id-token"
        with (
            mock.patch.object(admin_views, "get_system_admin_oidc_provider", return_value=provider),
            mock.patch.object(admin_signin, "verify_identity", return_value=identity()),
        ):
            response = self.client.get(
                f"/system-admin/callback/?state={state}&code=synthetic-code", secure=True
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<a href="/system-admin/">Continue</a>', html=True)
        self.assertEqual(self.client.session.get(SESSION_ADMIN_ID_KEY), str(invite.pk))
        # The one-time transaction cookie is removed, so a replayed callback cannot reuse it
        # (Codex suggestion 7451003535).
        removed = response.cookies[admin_views.COOKIE_NAME]
        self.assertEqual((removed.value, removed["max-age"]), ("", 0))
        self.assertEqual(removed["path"], admin_views.COOKIE_PATH)
        console = self.client.get("/system-admin/", secure=True)
        self.assertEqual(console.status_code, 200)

    def test_signin_audit_failure_rolls_back_first_binding(self):
        invite = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="person@system.example.test"
        )

        with (
            mock.patch(
                "cya.routing.admin_signin.record_successful_authentication",
                side_effect=RuntimeError("synthetic audit failure"),
            ),
            self.assertRaises(RuntimeError),
        ):
            bind_or_find(identity(), operation_id=new_id(), correlation_id=new_id())

        invite.refresh_from_db(using=ROUTING_ALIAS)
        self.assertIsNone(invite.issuer)
        self.assertIsNone(invite.subject)
        self.assertFalse(RoutingAuditEvent.objects.using(ROUTING_ALIAS).exists())

    def test_sign_out_is_audited_before_session_identity_is_removed(self):
        administrator = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="person@system.example.test", issuer=ISSUER, subject="google-subject"
        )
        request = RequestFactory().post("/system-admin/sign-out/")
        request.session = SessionStore()
        request.session[SESSION_ADMIN_ID_KEY] = str(administrator.pk)
        request.session[SESSION_ADMIN_AUTH_TIME_KEY] = int(time.time())
        request.cya_system_admin = administrator

        response = sign_out(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/system-admin/sign-in/")
        self.assertNotIn(SESSION_ADMIN_ID_KEY, request.session)
        self.assertNotIn(SESSION_ADMIN_AUTH_TIME_KEY, request.session)
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action="SYSTEM_ADMIN_SIGN_OUT")
        self.assertEqual(event.actor_id, administrator.pk)
        self.assertEqual(event.target_id, administrator.pk)
        self.assertEqual(event.outcome, "SUCCEEDED")
        self.assertIsNone(event.agency_id)

    def test_sign_out_without_admin_session_writes_no_audit_event(self):
        request = RequestFactory().post("/system-admin/sign-out/")
        request.session = SessionStore()
        request.cya_system_admin = None

        response = sign_out(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/system-admin/sign-in/")
        self.assertFalse(RoutingAuditEvent.objects.using(ROUTING_ALIAS).exists())

    def test_sign_out_clears_session_when_audit_write_fails(self):
        administrator = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="person@system.example.test", issuer=ISSUER, subject="google-subject"
        )
        request = RequestFactory().post("/system-admin/sign-out/")
        request.session = SessionStore()
        request.session[SESSION_ADMIN_ID_KEY] = str(administrator.pk)
        request.session[SESSION_ADMIN_AUTH_TIME_KEY] = int(time.time())
        request.cya_system_admin = administrator

        with mock.patch(
            "cya.routing.admin_views.admin_signin.record_successful_authentication",
            side_effect=RuntimeError("synthetic audit failure"),
        ):
            response = sign_out(request)

        self.assertEqual(response.status_code, 503)
        self.assertNotIn(SESSION_ADMIN_ID_KEY, request.session)
        self.assertNotIn(SESSION_ADMIN_AUTH_TIME_KEY, request.session)

    def test_unknown_email_is_refused_and_audited(self):
        with self.assertRaises(SystemAdminSignInRefused) as caught:
            bind_or_find(identity(), operation_id=new_id(), correlation_id=new_id())
        self.assertEqual(caught.exception.reason, "administrator_not_invited")
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(event.outcome, "DENIED")
        self.assertEqual(event.reason_code, "ADMINISTRATOR_NOT_INVITED")

    def test_inactive_bound_identity_is_refused_and_audited(self):
        administrator = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="person@system.example.test",
            issuer=ISSUER,
            subject="google-subject",
            active=False,
            deactivated_at=timezone.now(),
        )
        with self.assertRaises(SystemAdminSignInRefused) as caught:
            bind_or_find(identity(), operation_id=new_id(), correlation_id=new_id())
        self.assertEqual(caught.exception.reason, "administrator_inactive")
        self.assertTrue(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(target_id=administrator.pk, outcome="DENIED")
            .exists()
        )

    def test_protected_admin_request_rechecks_active_state(self):
        administrator = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="person@system.example.test",
            issuer=ISSUER,
            subject="google-subject",
        )
        factory = RequestFactory()
        request = factory.get("/system-admin/")
        request.session = SessionStore()
        request.session[SESSION_ADMIN_ID_KEY] = str(administrator.pk)
        request.session[SESSION_ADMIN_AUTH_TIME_KEY] = int(time.time())
        middleware = SystemAdministratorMiddleware(lambda req: HttpResponse("admin"))
        self.assertEqual(middleware(request).status_code, 200)

        administrator.active = False
        administrator.deactivated_at = timezone.now()
        administrator.save(using=ROUTING_ALIAS, update_fields=("active", "deactivated_at"))
        request = factory.get("/system-admin/")
        request.session = SessionStore()
        request.session[SESSION_ADMIN_ID_KEY] = str(administrator.pk)
        request.session[SESSION_ADMIN_AUTH_TIME_KEY] = int(time.time())
        self.assertEqual(middleware(request).status_code, 302)
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action="SYSTEM_ADMIN_REQUEST")
        self.assertEqual(event.reason_code, "ADMINISTRATOR_INACTIVE")

    def test_malformed_administrator_session_is_audited_and_cleared(self):
        request = RequestFactory().get("/system-admin/")
        request.session = SessionStore()
        request.session[SESSION_ADMIN_ID_KEY] = "not-a-uuid"
        request.session[SESSION_ADMIN_AUTH_TIME_KEY] = int(time.time())

        response = SystemAdministratorMiddleware(lambda req: HttpResponse("admin"))(request)

        self.assertEqual(response.status_code, 302)
        self.assertNotIn(SESSION_ADMIN_ID_KEY, request.session)
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action="SYSTEM_ADMIN_REQUEST")
        self.assertEqual(event.reason_code, "INVALID_ADMIN_SESSION")


@override_settings(CYA_SYSTEM_ADMIN_DOMAIN=DOMAIN)
class SystemAdminLifecycleTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {ROUTING_ALIAS}

    def test_bootstrap_is_operator_audited_and_refuses_a_second_entry(self):
        administrator = bootstrap_system_administrator(
            "first@system.example.test",
            operator_label="bootstrap_system_administrator by synthetic-operator",
        )
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(event.action, "SYSTEM_ADMIN_BOOTSTRAPPED")
        self.assertEqual(event.actor_kind, RoutingAuditEvent.OPERATOR)
        self.assertIn("synthetic-operator", event.actor_label)
        with self.assertRaises(AdminLifecycleRefused) as caught:
            bootstrap_system_administrator(
                "second@system.example.test", operator_label="synthetic-operator"
            )
        self.assertEqual(caught.exception.args[0], "system_admin_already_bootstrapped")
        self.assertEqual(SystemAdministrator.objects.using(ROUTING_ALIAS).count(), 1)
        self.assertEqual(administrator.email, "first@system.example.test")

    def test_bootstrap_refuses_when_an_inactive_entry_already_exists(self):
        SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="inactive@system.example.test",
            active=False,
            deactivated_at=timezone.now(),
        )

        with self.assertRaises(AdminLifecycleRefused) as caught:
            bootstrap_system_administrator(
                "new@system.example.test", operator_label="synthetic-operator"
            )

        self.assertEqual(caught.exception.args[0], "system_admin_already_bootstrapped")
        self.assertEqual(SystemAdministrator.objects.using(ROUTING_ALIAS).count(), 1)
        self.assertFalse(RoutingAuditEvent.objects.using(ROUTING_ALIAS).exists())

    def test_adding_an_invitation_is_attributed_and_audited(self):
        actor = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="actor@system.example.test"
        )
        administrator_id = new_id()

        added = add_system_administrator(
            "invite@system.example.test",
            actor_id=actor.pk,
            operation_id=new_id(),
            administrator_id=administrator_id,
        )

        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action="SYSTEM_ADMIN_ADDED")
        self.assertEqual(added.pk, administrator_id)
        self.assertEqual(event.actor_id, actor.pk)
        self.assertEqual(event.target_id, administrator_id)
        self.assertEqual(
            event.new_snapshot,
            {"email": "invite@system.example.test", "active": True},
        )

    def test_add_refuses_unknown_or_inactive_actor(self):
        inactive = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="inactive@system.example.test",
            active=False,
            deactivated_at=timezone.now(),
        )
        for actor_id in (new_id(), inactive.pk):
            with (
                self.subTest(actor_id=actor_id),
                self.assertRaises(AdminLifecycleRefused) as caught,
            ):
                add_system_administrator(
                    "invite@system.example.test",
                    actor_id=actor_id,
                    operation_id=new_id(),
                    administrator_id=new_id(),
                )
            self.assertEqual(caught.exception.args[0], "system_admin_actor_inactive")
        self.assertFalse(
            SystemAdministrator.objects.using(ROUTING_ALIAS)
            .filter(email="invite@system.example.test")
            .exists()
        )
        self.assertFalse(RoutingAuditEvent.objects.using(ROUTING_ALIAS).exists())

    def test_recovery_audit_records_operator_and_reason(self):
        administrator = recover_system_administrator(
            "recovered@system.example.test",
            operator_label=(
                "recover_system_administrator by synthetic-operator; reason: lost access"
            ),
        )
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(event.action, "SYSTEM_ADMIN_RECOVERED")
        self.assertEqual(event.actor_kind, RoutingAuditEvent.OPERATOR)
        self.assertIn("synthetic-operator", event.actor_label)
        self.assertIn("lost access", event.actor_label)
        self.assertEqual(event.target_id, administrator.pk)

    def test_last_active_admin_cannot_be_deactivated(self):
        last = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="last@system.example.test"
        )
        with self.assertRaises(AdminLifecycleRefused) as caught:
            deactivate_system_administrator(last.pk, actor_id=last.pk, operation_id=new_id())
        self.assertEqual(caught.exception.args[0], "cannot_deactivate_last_system_admin")
        self.assertTrue(SystemAdministrator.objects.using(ROUTING_ALIAS).get(pk=last.pk).active)

    def console(self, administrator, path="/system-admin/", data=None):
        factory = RequestFactory()
        request = factory.get(path) if data is None else factory.post(path, data)
        request.cya_system_admin = administrator
        return request

    def test_the_console_offers_deactivate_only_while_another_admin_is_active(self):
        # #472: the last active administrator has no Deactivate button, and the page says why.
        last = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="last@system.example.test"
        )
        # A deactivated administrator doesn't count as another one.
        SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="former@system.example.test", active=False, deactivated_at=timezone.now()
        )
        body = admin_views.home(self.console(last)).content.decode()
        self.assertNotIn(f"/system-admin/administrators/{last.pk}/deactivate/", body)
        self.assertIn("The last active administrator can't be deactivated.", body)
        other = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="other@system.example.test"
        )
        body = admin_views.home(self.console(last)).content.decode()
        self.assertIn(f"/system-admin/administrators/{last.pk}/deactivate/", body)
        self.assertIn(f"/system-admin/administrators/{other.pk}/deactivate/", body)
        self.assertNotIn("administrator can't be deactivated.", body)

    def test_deactivating_the_last_admin_anyway_explains_the_refusal_in_words(self):
        last = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="last@system.example.test"
        )
        path = f"/system-admin/administrators/{last.pk}/deactivate/"
        response = admin_views.deactivate_administrator(
            self.console(last, path, {"operation_id": new_id()}), str(last.pk)
        )
        body = response.content.decode()
        self.assertEqual(response.status_code, 409)
        self.assertIn("The last active system administrator can&#x27;t be deactivated.", body)
        self.assertNotIn("cannot_deactivate_last_system_admin", body)
        self.assertTrue(SystemAdministrator.objects.using(ROUTING_ALIAS).get(pk=last.pk).active)

    def test_an_unmapped_refusal_shows_a_sentence_not_a_code(self):
        administrator = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="admin@system.example.test"
        )
        response = admin_views._home(self.console(administrator), error="some_new_code", status=409)
        body = response.content.decode()
        self.assertIn("The requested change was refused.", body)
        self.assertNotIn("some_new_code", body)

    def test_deactivation_is_audited_and_keeps_another_admin_active(self):
        first = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="first@system.example.test"
        )
        second = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="second@system.example.test"
        )
        actor_id = second.pk
        result = deactivate_system_administrator(first.pk, actor_id=actor_id, operation_id=new_id())
        self.assertFalse(result.active)
        self.assertTrue(SystemAdministrator.objects.using(ROUTING_ALIAS).get(pk=second.pk).active)
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(event.action, "SYSTEM_ADMIN_DEACTIVATED")
        self.assertEqual(event.actor_id, actor_id)

    def test_deactivate_refuses_unknown_or_inactive_actor(self):
        target = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="target@system.example.test"
        )
        SystemAdministrator.objects.using(ROUTING_ALIAS).create(email="other@system.example.test")
        inactive = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            email="inactive@system.example.test",
            active=False,
            deactivated_at=timezone.now(),
        )
        for actor_id in (new_id(), inactive.pk):
            with (
                self.subTest(actor_id=actor_id),
                self.assertRaises(AdminLifecycleRefused) as caught,
            ):
                deactivate_system_administrator(target.pk, actor_id=actor_id, operation_id=new_id())
            self.assertEqual(caught.exception.args[0], "system_admin_actor_inactive")
        self.assertTrue(SystemAdministrator.objects.using(ROUTING_ALIAS).get(pk=target.pk).active)
        self.assertFalse(RoutingAuditEvent.objects.using(ROUTING_ALIAS).exists())
