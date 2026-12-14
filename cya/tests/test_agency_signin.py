"""Agency sign-in by verified domain, account binding and auto-enrollment (SPEC 9.0.0 TEN-5,
TEN-6, AUTH-1, AUTH-3, AUTH-6; issue #365).

Offline Google stub, real MariaDB test databases. The test agency gets a routing row and a verified
domain (cya.testing.stubs.register_stub_agency); the identity's domain chooses it.
"""

import json

from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings

from cya.accounts.models import Organization, User
from cya.accounts.views import SIGNIN_COOKIE, SIGNIN_COOKIE_SALT
from cya.routing.context import ROUTING_ALIAS, no_agency
from cya.routing.middleware import SESSION_AGENCY_KEY
from cya.routing.models import Agency, AgencyDomain, RoutingAuditEvent
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.agency import TEST_AGENCY_ID
from cya.testing.stubs import (
    AUDIT,
    ROLE_GRANTER,
    SIGN_IN_EMAIL,
    STUB_HOSTED_DOMAIN,
    activate_stub_google,
    register_stub_agency,
    stub_google_settings,
)

ISSUER = "https://accounts.google.com"


class AgencySignInMixin:
    def start_stubs(self, *, auto_enroll=False):
        self.google = activate_stub_google()
        AUDIT.events.clear()
        AUDIT.fail = False
        AUDIT.fail_with = None
        ROLE_GRANTER.grants.clear()
        ROLE_GRANTER.fail = False
        ROLE_GRANTER.fail_with = None
        self.organization = Organization.objects.create(name="Sample Agency", station_zone="UTC")
        self.agency = register_stub_agency(auto_enroll=auto_enroll)

    def sign_in(self, sub, client=None, **claims):
        client = client or Client()
        response = client.post("/auth/login/", {"email": SIGN_IN_EMAIL})
        request = RequestFactory().get("/")
        request.COOKIES[SIGNIN_COOKIE] = response.cookies[SIGNIN_COOKIE].value
        transaction = json.loads(request.get_signed_cookie(SIGNIN_COOKIE, salt=SIGNIN_COOKIE_SALT))
        code = self.google.issue_code(
            self.google.id_token(sub=sub, nonce=transaction["nonce"], **claims)
        )
        return client.get("/auth/callback/", {"state": transaction["state"], "code": code})

    def routing_refusals(self):
        return list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action="AGENCY_SIGN_IN", outcome="DENIED")
            .values_list("reason_code", flat=True)
        )

    def agency_refusals(self):
        return [e.reason_code for e in AUDIT.events if e.outcome == "REFUSED"]

    def actions(self):
        return [e.action for e in AUDIT.events if e.outcome == "SUCCEEDED"]

    def account(self, email, *, sub=None, active=True, name="Pat Example"):
        return User.objects.create(
            organization=self.organization,
            idp_issuer=ISSUER if sub else None,
            idp_subject=sub,
            email=email,
            display_name=name,
            active=active,
        )


@override_settings(**stub_google_settings())
class AgencyDomainTests(AgencySignInMixin, TestCase):
    """TEN-5: the hd claim and the email's domain both equal one verified domain of an active
    agency; otherwise the refusal is recorded in the routing database."""

    def setUp(self):
        self.start_stubs(auto_enroll=True)

    def assert_refused_in_routing(self, response, reason):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.routing_refusals(), [reason.upper()])
        self.assertEqual(self.agency_refusals(), [])
        self.assertFalse(User.objects.exists())
        self.assertNotIn(SESSION_AGENCY_KEY, self.client.session)
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action="AGENCY_SIGN_IN")
        self.assertEqual(event.actor_kind, RoutingAuditEvent.ANONYMOUS)
        self.assertEqual(event.new_snapshot, {"reason": reason.upper()})

    def test_a_matching_domain_selects_its_agency_for_the_session(self):
        response = self.sign_in("crew-1", client=self.client)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session[SESSION_AGENCY_KEY], TEST_AGENCY_ID)
        self.assertEqual(self.client.get("/auth/status/").status_code, 200)
        self.assertEqual(self.routing_refusals(), [])

    def test_the_email_domain_must_equal_the_hosted_domain(self):
        response = self.sign_in("crew-1", client=self.client, email="crew-1@elsewhere.example")
        self.assert_refused_in_routing(response, "wrong_email_domain")

    def test_an_unknown_domain_is_refused(self):
        response = self.sign_in(
            "crew-1", client=self.client, hd="unknown.example", email="crew-1@unknown.example"
        )
        self.assert_refused_in_routing(response, "domain_not_verified")

    def test_an_unverified_domain_is_refused(self):
        AgencyDomain.objects.using(ROUTING_ALIAS).create(
            agency=self.agency, domain="pending.example", verification_token="t" * 43
        )
        response = self.sign_in(
            "crew-1", client=self.client, hd="pending.example", email="crew-1@pending.example"
        )
        self.assert_refused_in_routing(response, "domain_not_verified")

    def test_a_suspended_agency_is_refused(self):
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(state=Agency.SUSPENDED)
        response = self.sign_in("crew-1", client=self.client)
        self.assert_refused_in_routing(response, "domain_not_verified")

    def test_a_personal_account_is_refused_in_routing(self):
        response = self.sign_in("crew-1", client=self.client, omit=("hd",))
        self.assert_refused_in_routing(response, "not_workspace_account")

    def test_the_domain_comparison_ignores_case(self):
        response = self.sign_in(
            "crew-1",
            client=self.client,
            hd=STUB_HOSTED_DOMAIN.upper(),
            email=f"Crew-1@{STUB_HOSTED_DOMAIN.upper()}",
        )
        self.assertEqual(response.status_code, 200)

    def test_an_agency_behind_its_schema_is_unavailable_and_recorded_in_routing(self):
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(
            applied_migrations=[], schema_generation=7
        )
        response = self.sign_in("crew-1", client=self.client)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(User.objects.exists())
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action="AGENCY_SIGN_IN")
        self.assertEqual((event.outcome, event.reason_code), ("FAILED", "AGENCY_UNAVAILABLE"))
        self.assertEqual((event.target_type, str(event.target_id)), ("agency", TEST_AGENCY_ID))


@override_settings(**stub_google_settings())
class AccountBindingTests(AgencySignInMixin, TestCase):
    """TEN-5: issuer and subject identify an account; a first sign-in binds to the one unbound
    account with the verified email; duplicates and reused addresses are refused and audited."""

    def setUp(self):
        self.start_stubs(auto_enroll=False)

    def test_a_first_sign_in_binds_the_one_unbound_account_with_that_email(self):
        account = self.account("Pat@Agency.Example")
        response = self.sign_in("pat-1", email="pat@agency.example", name="Pat Example")
        self.assertEqual(response.status_code, 200)
        account.refresh_from_db()
        self.assertEqual((account.idp_issuer, account.idp_subject), (ISSUER, "pat-1"))
        self.assertEqual(account.email, "pat@agency.example")  # captured at sign-in (AUTH-3)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(self.actions(), ["USER_BOUND", "USER_PROFILE_UPDATED", "SIGN_IN"])
        self.assertEqual(ROLE_GRANTER.grants, [])  # binding grants nothing

    def test_a_later_sign_in_matches_the_subject_and_a_changed_email_keeps_the_binding(self):
        account = self.account("pat@agency.example", sub="pat-1")
        response = self.sign_in("pat-1", email="pat.renamed@agency.example", name="Pat Example")
        self.assertEqual(response.status_code, 200)
        account.refresh_from_db()
        self.assertEqual(account.email, "pat.renamed@agency.example")
        self.assertEqual(account.idp_subject, "pat-1")
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(self.actions(), ["USER_PROFILE_UPDATED", "SIGN_IN"])

    def test_two_unbound_accounts_with_the_email_are_refused(self):
        first = self.account("pat@agency.example")
        second = self.account("PAT@agency.example")
        response = self.sign_in("pat-1", email="pat@agency.example")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.agency_refusals(), ["duplicate_email"])
        for account in (first, second):
            account.refresh_from_db()
            self.assertIsNone(account.idp_subject)

    def test_an_address_bound_to_another_subject_is_refused(self):
        self.account("pat@agency.example", sub="pat-old")
        unbound = self.account("pat@agency.example")
        response = self.sign_in("pat-new", email="pat@agency.example")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.agency_refusals(), ["email_reused"])
        unbound.refresh_from_db()
        self.assertIsNone(unbound.idp_subject)
        self.assertEqual(User.objects.count(), 2)

    def test_a_retired_reused_address_binds_the_new_account(self):
        old = self.account("pat@agency.example", sub="pat-old", active=False)
        new = self.account("pat@agency.example")
        response = self.sign_in("pat-new", email="pat@agency.example", name="Pat Example")
        self.assertEqual(response.status_code, 200)
        new.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual(new.idp_subject, "pat-new")
        self.assertEqual(old.idp_subject, "pat-old")

    def test_an_inactive_unbound_account_is_refused_and_stays_unbound(self):
        account = self.account("pat@agency.example", active=False)
        response = self.sign_in("pat-1", email="pat@agency.example")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.agency_refusals(), ["user_inactive"])
        account.refresh_from_db()
        self.assertIsNone(account.idp_subject)

    def test_an_inactive_bound_account_is_refused(self):
        self.account("pat@agency.example", sub="pat-1", active=False)
        response = self.sign_in("pat-1", email="pat@agency.example")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.agency_refusals(), ["user_inactive"])

    def test_an_unverified_email_is_refused_before_any_account_is_read(self):
        account = self.account("pat@agency.example")
        response = self.sign_in("pat-1", email="pat@agency.example", email_verified=False)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.routing_refusals(), ["EMAIL_NOT_VERIFIED"])
        account.refresh_from_db()
        self.assertIsNone(account.idp_subject)


@override_settings(**stub_google_settings())
class AutoEnrollmentTests(AgencySignInMixin, TestCase):
    """TEN-6, AUTH-6: with no account, the agency's auto-enrollment setting decides."""

    def setUp(self):
        self.start_stubs(auto_enroll=False)

    def test_auto_enrollment_is_off_for_a_new_organization(self):
        self.assertFalse(Organization.objects.create(name="New", station_zone="UTC").auto_enroll)

    def test_with_auto_enrollment_off_a_person_without_an_account_is_refused(self):
        response = self.sign_in("crew-1")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.agency_refusals(), ["no_account"])
        self.assertFalse(User.objects.exists())
        self.assertEqual(ROLE_GRANTER.grants, [])

    def test_with_auto_enrollment_on_a_new_person_is_created_with_crew_only(self):
        Organization.objects.filter(pk=self.organization.pk).update(auto_enroll=True)
        response = self.sign_in("crew-1")
        self.assertEqual(response.status_code, 200)
        user = User.objects.get()
        self.assertEqual((user.idp_issuer, user.idp_subject), (ISSUER, "crew-1"))
        self.assertEqual([(g[0], g[1]) for g in ROLE_GRANTER.grants], [(str(user.pk), "CREW")])
        self.assertEqual(self.actions(), ["USER_PROVISIONED", "SIGN_IN"])

    def test_auto_enrollment_never_creates_beside_a_reused_address(self):
        Organization.objects.filter(pk=self.organization.pk).update(auto_enroll=True)
        self.account("crew-1@agency.example", sub="someone-else")
        response = self.sign_in("crew-1")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.agency_refusals(), ["email_reused"])
        self.assertEqual(User.objects.count(), 1)


@override_settings(**stub_google_settings())
class SignInWithoutAnAgencyTests(RoutingAuditCleanup, AgencySignInMixin, TransactionTestCase):
    """As in production, nothing is selected before sign-in: the callback selects the agency of
    the identity's domain itself, and the session then names it (TEN-4, TEN-5)."""

    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.start_stubs(auto_enroll=True)

    def tearDown(self):
        # TRUNCATE (reset_sequences): users refuse DELETE (they keep attribution).
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def test_the_callback_selects_the_domain_agency_with_nothing_selected(self):
        with no_agency():
            response = self.sign_in("crew-1", client=self.client)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session[SESSION_AGENCY_KEY], TEST_AGENCY_ID)
        self.assertTrue(User.objects.filter(idp_subject="crew-1").exists())

    def test_a_refusal_with_nothing_selected_is_recorded_in_routing(self):
        with no_agency():
            response = self.sign_in("crew-1", client=self.client, omit=("hd",))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.routing_refusals(), ["NOT_WORKSPACE_ACCOUNT"])
        self.assertFalse(User.objects.exists())
