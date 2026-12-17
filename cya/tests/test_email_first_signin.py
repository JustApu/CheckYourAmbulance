"""Email-first agency sign-in (SPEC 17.1.0 AUTH-7, issue #549): the required tests.

The page asks only for a work email; the address's domain chooses where sign-in starts (Google
for every agency in this version, with the address and domain as hints). The address is never
trusted, never remembered, and an unknown domain is not revealed: it takes the same path and is
refused after the provider returns.
"""

import json
import re
import urllib.parse
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.db import OperationalError
from django.test import Client, RequestFactory, TestCase, override_settings

from cya.accounts import signin
from cya.accounts.models import Organization, User
from cya.accounts.oidc import AUTHORIZATION_ENDPOINT
from cya.accounts.ratelimit import LIMITER
from cya.accounts.views import SIGNIN_COOKIE, SIGNIN_COOKIE_SALT
from cya.testing.stubs import (
    AUDIT,
    ROLE_GRANTER,
    STUB_HOSTED_DOMAIN,
    activate_stub_google,
    register_stub_agency,
    stub_google_settings,
)

UNKNOWN_DOMAIN = "not-a-customer.example"
PRIVACY_COMMITMENTS = Path(settings.BASE_DIR) / "docs" / "privacy-commitments.md"


@override_settings(**stub_google_settings())
class EmailFirstSignInTests(TestCase):
    def setUp(self):
        self.google = activate_stub_google()
        LIMITER.reset()
        AUDIT.events.clear()
        AUDIT.fail = False
        AUDIT.fail_with = None
        ROLE_GRANTER.grants.clear()
        ROLE_GRANTER.fail = False
        ROLE_GRANTER.fail_with = None
        self.organization = Organization.objects.create(name="Sample Agency", station_zone="UTC")
        register_stub_agency()

    # Helpers -----------------------------------------------------------------

    def start(self, email, client=None, **form):
        client = client or Client()
        response = client.post("/auth/login/", {"email": email, **form})
        return client, response

    def query(self, response):
        self.assertEqual(response.status_code, 302)
        location = response["Location"]
        self.assertTrue(location.startswith(AUTHORIZATION_ENDPOINT + "?"))
        return urllib.parse.parse_qs(urllib.parse.urlparse(location).query)

    def transaction(self, response):
        request = RequestFactory().get("/")
        request.COOKIES[SIGNIN_COOKIE] = response.cookies[SIGNIN_COOKIE].value
        return json.loads(request.get_signed_cookie(SIGNIN_COOKIE, salt=SIGNIN_COOKIE_SALT))

    def finish(self, client, response, sub, **claims):
        transaction = self.transaction(response)
        code = self.google.issue_code(
            self.google.id_token(sub=sub, nonce=transaction["nonce"], **claims)
        )
        return client.get("/auth/callback/", {"state": transaction["state"], "code": code})

    # The page ----------------------------------------------------------------

    def test_the_page_asks_only_for_a_labelled_work_email_and_names_no_provider(self):
        response = Client().get("/auth/login/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('<label for="signin-email">Work email address</label>', html)
        field = re.search(r'<input type="email" id="signin-email"[^>]*>', html).group(0)
        self.assertIn('name="email"', field)
        self.assertIn('autocomplete="username"', field)
        form = re.search(r'<form method="post" action="/auth/login/".*?</form>', html, re.S)
        self.assertEqual(len(re.findall(r"<input(?![^>]*type=\"hidden\")", form.group(0))), 1)
        self.assertNotIn("google", html.lower())
        self.assertNotIn(SIGNIN_COOKIE, response.cookies)  # nothing starts until the email

    def test_the_page_uses_the_shared_shell_form_and_button_styles(self):
        response = Client().get("/auth/login/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('<div class="sign-in-card">', html)
        self.assertIn('class="form-fields sign-in-form"', html)
        self.assertIn('<button type="submit" class="button primary">Continue</button>', html)
        # The stylesheet is inline in the shared shell, so it needs no authenticated page.
        self.assertIn("--accent: #14305c", html)
        self.assertIn(".sign-in-card", html)
        self.assertIn(":is(.admin-form, .form-fields) input", html)
        self.assertIn(":focus-visible", html)

    @override_settings(CYA_GOOGLE_CLIENT_ID="")
    def test_unavailable_sign_in_uses_the_shared_error_banner(self):
        response = Client().get("/auth/login/")
        self.assertEqual(response.status_code, 503)
        html = response.content.decode()
        self.assertIn('class="banner banner-error" role="alert"', html)
        self.assertIn("Sign-in is not available right now.", html)

    def test_a_malformed_address_is_refused_on_the_page_without_contacting_a_provider(self):
        for typed in ("", "no-at-sign", "@agency.example", "crew@", "crew@localhost", "a b@x.org"):
            with self.subTest(typed=typed):
                _, response = self.start(typed)
                self.assertEqual(response.status_code, 400)
                html = response.content.decode()
                self.assertIn('role="alert"', html)
                self.assertIn('aria-invalid="true"', html)
                self.assertIn('aria-describedby="signin-email-error"', html)
                self.assertIn('id="signin-email-error"', html)
                self.assertIn('class="field-error banner banner-error"', html)
                self.assertIn("Error: Enter your work email address", html)
                self.assertNotIn(SIGNIN_COOKIE, response.cookies)
                self.assertNotIn("Location", response)

    # Routing by domain -------------------------------------------------------

    def test_a_known_domain_starts_sign_in_with_both_hints(self):
        email = f"Crew.Member@{STUB_HOSTED_DOMAIN.upper()}"
        _, response = self.start(email)
        query = self.query(response)
        self.assertEqual(query["login_hint"], [f"Crew.Member@{STUB_HOSTED_DOMAIN}"])
        self.assertEqual(query["hd"], [STUB_HOSTED_DOMAIN])
        self.assertEqual(query["scope"], ["openid email profile"])

    def test_an_unknown_domain_gets_the_same_response_and_is_refused_after_the_callback(self):
        _, known = self.start(f"crew@{STUB_HOSTED_DOMAIN}")
        client, unknown = self.start(f"crew@{UNKNOWN_DOMAIN}")
        known_query, unknown_query = self.query(known), self.query(unknown)
        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(set(known_query), set(unknown_query))
        self.assertEqual(set(known.cookies), set(unknown.cookies))
        self.assertEqual(unknown_query["hd"], [UNKNOWN_DOMAIN])
        refused = self.finish(
            client, unknown, "outsider-1", hd=UNKNOWN_DOMAIN, email=f"outsider@{UNKNOWN_DOMAIN}"
        )
        self.assertEqual(refused.status_code, 403)
        self.assertIn("cannot sign in", refused.content.decode())
        self.assertIn('class="banner banner-error"', refused.content.decode())
        self.assertFalse(User.objects.filter(idp_subject="outsider-1").exists())

    def test_the_agency_is_looked_up_for_every_domain(self):
        real = signin.verified_agency_for_domain
        with mock.patch.object(signin, "verified_agency_for_domain", wraps=real) as lookup:
            self.start(f"crew@{STUB_HOSTED_DOMAIN}")
            self.start(f"crew@{UNKNOWN_DOMAIN}")
        self.assertEqual(
            [c.args for c in lookup.call_args_list], [(STUB_HOSTED_DOMAIN,), (UNKNOWN_DOMAIN,)]
        )
        self.assertTrue(
            all(c.kwargs == {"include_offboarding": True} for c in lookup.call_args_list)
        )

    def test_a_routing_failure_answers_the_same_for_every_domain(self):
        failing = mock.patch.object(
            signin, "verified_agency_for_domain", side_effect=OperationalError("routing down")
        )
        with failing, self.assertLogs("cya.accounts.views", "ERROR"):
            _, known = self.start(f"crew@{STUB_HOSTED_DOMAIN}")
            _, unknown = self.start(f"crew@{UNKNOWN_DOMAIN}")
        self.assertEqual((known.status_code, unknown.status_code), (503, 503))
        for response in (known, unknown):
            self.assertNotIn(SIGNIN_COOKIE, response.cookies)
            self.assertNotIn("routing down", response.content.decode())

    def test_the_returned_identity_alone_decides_who_signs_in(self):
        # Typed one address, chose another account of the agency at the provider.
        client, response = self.start(f"someone.else@{STUB_HOSTED_DOMAIN}")
        result = self.finish(client, response, "chosen-1")
        self.assertEqual(result.status_code, 200)
        user = User.objects.get(idp_subject="chosen-1")
        self.assertEqual(user.email, f"chosen-1@{STUB_HOSTED_DOMAIN}")
        self.assertFalse(User.objects.filter(email=f"someone.else@{STUB_HOSTED_DOMAIN}").exists())
        # Typed an unknown domain, but the provider returned an agency identity: it signs in.
        client, response = self.start(f"crew@{UNKNOWN_DOMAIN}")
        self.assertEqual(self.finish(client, response, "chosen-2").status_code, 200)
        self.assertTrue(User.objects.filter(idp_subject="chosen-2").exists())

    # Privacy -----------------------------------------------------------------

    def test_the_address_is_not_remembered_and_no_new_cookie_is_set(self):
        email = f"remember.me@{STUB_HOSTED_DOMAIN}"
        client = Client()
        page = client.get("/auth/login/")
        _, started = self.start(email, client=client)
        finished = self.finish(client, started, "privacy-1")
        set_names = set(page.cookies) | set(started.cookies) | set(finished.cookies)
        listed = set(
            re.findall(r"^\| `([a-z_]+)` \| cookie \|", PRIVACY_COMMITMENTS.read_text(), re.M)
        )
        self.assertLessEqual(set_names, listed)
        self.assertEqual(listed, {settings.SESSION_COOKIE_NAME, "csrftoken", SIGNIN_COOKIE})
        self.assertNotIn("email", self.transaction(started))
        for response in (page, started, finished):
            for morsel in response.cookies.values():
                self.assertNotIn("remember.me", urllib.parse.unquote(morsel.value))
        # Back on the page after signing out, the field is empty: only the browser may offer it.
        client.post("/auth/logout/")
        again = client.get("/auth/login/").content.decode()
        self.assertNotIn("remember.me", again)

    # Sessions and the requested page -------------------------------------------

    def test_an_existing_session_skips_the_page_and_keeps_the_requested_page(self):
        client, response = self.start(f"crew@{STUB_HOSTED_DOMAIN}", next="/status/")
        self.assertEqual(self.transaction(response)["return_to"], "/status/")
        self.assertEqual(self.finish(client, response, "session-1").status_code, 200)
        skipped = client.get("/auth/login/", {"next": "/status/"})
        self.assertEqual((skipped.status_code, skipped["Location"]), (302, "/status/"))
        # Submitting an address still starts a sign-in (signing in as someone else).
        posted = client.post("/auth/login/", {"email": f"x@{STUB_HOSTED_DOMAIN}"})
        self.query(posted)
        self.assertIn(SIGNIN_COOKIE, posted.cookies)

    def test_the_requested_page_is_carried_by_the_form(self):
        html = Client().get("/auth/login/", {"next": "/status/"}).content.decode()
        self.assertIn('<input type="hidden" name="next" value="/status/">', html)
        unsafe = Client().get("/auth/login/", {"next": "https://evil.example/"}).content.decode()
        self.assertNotIn('name="next"', unsafe)

    def test_an_expired_session_shows_the_page(self):
        client = Client()
        session = client.session
        session[signin_session_keys()[0]] = "00000000-0000-0000-0000-000000000001"
        session[signin_session_keys()[1]] = "00000000-0000-0000-0000-000000000002"
        session[signin_session_keys()[2]] = 1  # signed in in 1970
        session.save()
        self.assertEqual(client.get("/auth/login/").status_code, 200)

    # Limits ------------------------------------------------------------------

    def test_the_page_and_the_start_are_limited_separately(self):
        client = Client()
        with override_settings(CYA_SIGNIN_RATE_LIMIT=1):
            self.assertEqual(client.get("/auth/login/").status_code, 200)
            self.assertEqual(client.get("/auth/login/").status_code, 429)
            self.assertEqual(self.start(f"crew@{STUB_HOSTED_DOMAIN}", client)[1].status_code, 302)
            self.assertEqual(self.start(f"crew@{STUB_HOSTED_DOMAIN}", client)[1].status_code, 429)

    # CSRF --------------------------------------------------------------------

    def test_the_form_carries_a_csrf_token_and_a_post_without_it_is_refused(self):
        client = Client(enforce_csrf_checks=True)
        page = client.get("/auth/login/").content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page).group(1)
        refused = client.post("/auth/login/", {"email": f"crew@{STUB_HOSTED_DOMAIN}"})
        self.assertEqual(refused.status_code, 403)
        accepted = client.post(
            "/auth/login/", {"email": f"crew@{STUB_HOSTED_DOMAIN}", "csrfmiddlewaretoken": token}
        )
        self.assertEqual(accepted.status_code, 302)


class WorkEmailTests(TestCase):
    def test_normalizes_the_domain_and_refuses_what_is_not_an_address(self):
        self.assertEqual(signin.work_email("  Crew@Agency.Example "), "Crew@agency.example")
        for value in (None, 3, "", "x" * 250 + "@a.org", "crew@agency", "crew@@agency.example"):
            with self.subTest(value=value):
                self.assertIsNone(signin.work_email(value))


def signin_session_keys():
    from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY
    from cya.routing.middleware import SESSION_AGENCY_KEY

    return SESSION_USER_KEY, SESSION_AGENCY_KEY, SESSION_AUTH_TIME_KEY
