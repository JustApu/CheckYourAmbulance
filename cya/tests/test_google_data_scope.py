"""Google sign-in requests and keeps only what sign-in needs (issue #333; privacy policy).

The policy says sign-in requests only `openid`, `email` and `profile`, uses the stable account
identifier, email and display name for authentication and agency association, and does not access
Google Drive or other Google content. These tests fail if a change silently widens any of that.
"""

import dataclasses
import re
import urllib.parse
from pathlib import Path

from django.test import SimpleTestCase

from cya.accounts.oidc import (
    AUTHORIZATION_ENDPOINT,
    JWKS_URI,
    TOKEN_ENDPOINT,
    GoogleConfig,
    authorization_url,
)
from cya.integrations import VerifiedIdentity

CONFIG = GoogleConfig(
    "client-id", "client-secret", "agency.example", "https://cya.example/auth/callback/"
)
SOURCE_ROOT = Path(__file__).resolve().parents[1]  # the cya package
# Every Google address application code may contain: the three sign-in endpoints and the
# ID-token issuer names. Anything else (Drive, Gmail, People, Calendar ...) fails the scan.
ALLOWED_GOOGLE_URLS = {
    AUTHORIZATION_ENDPOINT,
    TOKEN_ENDPOINT,
    JWKS_URI,
    "https://accounts.google.com",
    "https://accounts.google.com/.well-known/openid-configuration",
}
GOOGLE_URL = re.compile(r"https?://[A-Za-z0-9.-]*(?:google\.com|googleapis\.com)[^\s\"'`)<>,]*")


class GoogleScopeTests(SimpleTestCase):
    def query(self):
        url = authorization_url(CONFIG, state="s", nonce="n", code_challenge="c")
        self.assertTrue(url.startswith(AUTHORIZATION_ENDPOINT + "?"))
        return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)

    def test_sign_in_requests_only_openid_email_and_profile(self):
        self.assertEqual(self.query()["scope"], ["openid email profile"])

    def test_sign_in_asks_for_no_offline_or_incremental_access(self):
        query = self.query()
        # No refresh token (access_type=offline) and no scopes carried over from other grants.
        for parameter in ("access_type", "include_granted_scopes", "prompt"):
            self.assertNotIn(parameter, query)
        self.assertEqual(query["response_type"], ["code"])

    def test_the_verified_identity_holds_only_sign_in_attributes(self):
        # Issuer and subject are the stable identity; email and display name are profile data;
        # the hosted domain is checked against the configured agency domain.
        self.assertEqual(
            {f.name for f in dataclasses.fields(VerifiedIdentity)},
            {"issuer", "subject", "email", "display_name", "hosted_domain"},
        )

    def test_application_code_contacts_no_other_google_service(self):
        found, seen = {}, set()
        for path in SOURCE_ROOT.rglob("*.py"):
            parts = set(path.relative_to(SOURCE_ROOT).parts)
            if parts & {"tests", "testing", "migrations"} or path.name.startswith("test"):
                continue
            for url in GOOGLE_URL.findall(path.read_text(encoding="utf-8")):
                url = url.rstrip(".;:")
                seen.add(url)
                if url not in ALLOWED_GOOGLE_URLS:
                    found.setdefault(url, []).append(str(path.relative_to(SOURCE_ROOT)))
        self.assertEqual(found, {}, "a Google address outside sign-in appeared in application code")
        # The scan is not vacuous: it sees the sign-in endpoints themselves.
        self.assertLessEqual({AUTHORIZATION_ENDPOINT, TOKEN_ENDPOINT, JWKS_URI}, seen)
