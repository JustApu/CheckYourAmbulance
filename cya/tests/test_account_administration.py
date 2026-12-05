"""An Administrator's accounts and auto-enrollment (SPEC 9.0.0 §3.3, TEN-6, AUTH-6; issue #365).

Through the web page with real CSRF checks: sign-in uses the offline Google stub, and roles,
receipts and audit are the real MariaDB-backed collaborators. Audited commands must commit, so
this is a TransactionTestCase.
"""

import re
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TransactionTestCase, override_settings

from cya.accounts.models import Organization, User
from cya.authorization.models import RoleGrant
from cya.authorization.persistence import current_role_codes
from cya.core.models import AuditEvent, CommandReceipt
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import AgencyDomain
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.agency import TEST_AGENCY_ID
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings
from cya.testing.stubs import STUB_HOSTED_DOMAIN

URL = "/administration/accounts/"
DOMAIN = STUB_HOSTED_DOMAIN


@override_settings(**real_collaborator_settings())
class AccountAdministrationTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", "routing"}

    def setUp(self):
        self.harness = RoleHttpHarness()
        self.org = self.harness.org
        self.admin_client, self.admin = self.harness.make_administrator("admin-accounts")
        # Signing in registers the test agency with auto-enrollment on; start from the default.
        Organization.objects.filter(pk=self.org.pk).update(auto_enroll=False)

    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def token(self, client):
        page = client.get(URL)
        self.assertEqual(page.status_code, 200)
        return re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode())[1]

    def post(self, client, stage, *, operation_id=None, **fields):
        data = {
            "csrfmiddlewaretoken": self.token(client),
            "stage": stage,
            "operation_id": operation_id or str(uuid4()),
            **fields,
        }
        return client.post(URL, data)

    def create(self, email, name="", **kwargs):
        return self.post(self.admin_client, "create", email=email, display_name=name, **kwargs)

    def upload(self, text, **kwargs):
        upload = SimpleUploadedFile("accounts.csv", text.encode(), content_type="text/csv")
        return self.post(self.admin_client, "import", accounts_file=upload, **kwargs)

    def audits(self, action):
        """(outcome, reason, target type) of the action's audit rows, sorted."""
        return sorted(
            AuditEvent.objects.filter(action=action).values_list(
                "outcome", "reason_code", "target_type"
            ),
            key=str,
        )

    # Creating and importing accounts -----------------------------------------------------------

    def test_an_administrator_adds_an_unbound_crew_account_that_sign_in_binds(self):
        response = self.create(f"New.Crew@{DOMAIN}", "Nova Crew")
        self.assertRedirects(response, URL + "?created=1", fetch_redirect_response=False)
        user = User.objects.get(email=f"New.Crew@{DOMAIN}")
        self.assertIsNone(user.idp_subject)
        self.assertEqual((user.display_name, user.active), ("Nova Crew", True))
        self.assertEqual(current_role_codes(user), ("CREW",))
        grant = RoleGrant.objects.get(user=user)
        # The Crew grant is the Administrator's, under their command's receipt.
        self.assertEqual(grant.command.command_type, "USER_ACCOUNTS_CREATE")
        self.assertEqual(str(grant.actor_user_id), str(self.admin.pk))
        self.assertEqual(
            self.audits("USER_ACCOUNTS_CREATE"),
            [("SUCCEEDED", None, "ORGANIZATION"), ("SUCCEEDED", None, "USER")],
        )
        page = self.admin_client.get(response["Location"])
        self.assertContains(page, "Created 1 account with the Crew role.")
        self.assertContains(page, f"Nova Crew (New.Crew@{DOMAIN})")
        # The account's first sign-in binds it; no other account is made.
        client, signed_in = self.harness.sign_in("new.crew")
        self.assertEqual(signed_in.pk, user.pk)
        self.assertEqual(User.objects.count(), 2)

    def test_an_import_adds_every_account_and_skips_a_header_and_blank_rows(self):
        response = self.upload(
            f'email,name\r\na@{DOMAIN},Alex Able\r\n\r\nb@{DOMAIN}\r\n"c@{DOMAIN}","Cole, C"\r\n'
        )
        self.assertRedirects(response, URL + "?created=3", fetch_redirect_response=False)
        created = User.objects.filter(idp_subject__isnull=True).order_by("email")
        self.assertEqual(
            [(u.email, u.display_name) for u in created],
            [(f"a@{DOMAIN}", "Alex Able"), (f"b@{DOMAIN}", ""), (f"c@{DOMAIN}", "Cole, C")],
        )
        self.assertEqual(
            CommandReceipt.objects.filter(command_type="USER_ACCOUNTS_CREATE").count(), 1
        )
        self.assertEqual(
            RoleGrant.objects.filter(command__command_type="USER_ACCOUNTS_CREATE").count(), 3
        )

    def test_an_email_off_the_agencys_verified_domains_refuses_the_whole_import(self):
        AgencyDomain.objects.using(ROUTING_ALIAS).create(
            agency_id=TEST_AGENCY_ID, domain="pending.example", verification_token="t" * 43
        )
        before = User.objects.count()
        response = self.upload(
            f"a@{DOMAIN}\nb@elsewhere.example\nc@pending.example\nd@sub.{DOMAIN}\n"
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Nothing was created.", status_code=409)
        for email in ("b@elsewhere.example", "c@pending.example", f"d@sub.{DOMAIN}"):
            self.assertContains(response, f"<li>{email}</li>", status_code=409)
        self.assertNotContains(response, f"<li>a@{DOMAIN}</li>", status_code=409)
        self.assertEqual(User.objects.count(), before)
        self.assertFalse(
            CommandReceipt.objects.filter(command_type="USER_ACCOUNTS_CREATE").exists()
        )
        self.assertEqual(
            self.audits("USER_ACCOUNTS_CREATE"), [("FAILED", "EMAIL_DOMAIN_NOT_VERIFIED", None)]
        )
        refusal = AuditEvent.objects.get(action="USER_ACCOUNTS_CREATE")
        self.assertEqual(str(refusal.actor_user_id), str(self.admin.pk))
        self.assertEqual(refusal.roles_at_time, ["ADMINISTRATOR", "CREW"])

    def test_an_email_that_would_make_sign_in_ambiguous_is_refused(self):
        User.objects.create(organization=self.org, email=f"held@{DOMAIN}", display_name="Held")
        retired = User.objects.create(
            organization=self.org,
            idp_issuer="https://accounts.google.com",
            idp_subject="retired",
            email=f"reused@{DOMAIN}",
            active=False,
        )
        response = self.create(f"HELD@{DOMAIN}")
        self.assertContains(response, f"<li>held@{DOMAIN}</li>", status_code=409)
        self.assertEqual(self.audits("USER_ACCOUNTS_CREATE"), [("FAILED", "EMAIL_IN_USE", None)])
        # The administrator's own (active, bound) address is in use too.
        response = self.create(self.admin.email.upper())
        self.assertContains(response, f"<li>{self.admin.email}</li>", status_code=409)
        # An inactive bound account does not block: that is how a reused address is retired.
        self.assertEqual(self.create(f"reused@{DOMAIN}").status_code, 302)
        self.assertEqual(
            User.objects.filter(email=f"reused@{DOMAIN}").exclude(pk=retired.pk).count(), 1
        )

    def test_malformed_requests_are_refused_without_running_the_command(self):
        cases = [
            (self.create("not-an-email"), "enter a valid email address"),
            (self.create(f"x@{DOMAIN}", "two\nlines"), "on one line"),
            (
                self.upload(f"a@{DOMAIN}\nA@{DOMAIN}\n"),
                f"Line 2: A@{DOMAIN} is listed more than once.",
            ),
            (self.upload(f"a@{DOMAIN},Name,extra\n"), "Line 1: use two columns"),
            (self.upload("email,name\n"), "The file lists no accounts."),
            (self.upload(f'a@{DOMAIN},"Unterminated name\n'), "The file is not valid CSV."),
            (self.upload(f'b@{DOMAIN},"Na"me\n'), "The file is not valid CSV."),
            (self.post(self.admin_client, "import"), "Choose a CSV file to import."),
            (
                self.post(self.admin_client, "create", operation_id="not-a-uuid"),
                "The form expired.",
            ),
        ]
        for response, text in cases:
            with self.subTest(text=text):
                self.assertContains(response, text, status_code=400)
        self.assertFalse(AuditEvent.objects.filter(action="USER_ACCOUNTS_CREATE").exists())
        self.assertEqual(User.objects.count(), 1)

    def test_a_resubmitted_form_replays_and_creates_nothing_more(self):
        operation_id = str(uuid4())
        self.assertEqual(self.create(f"once@{DOMAIN}", operation_id=operation_id).status_code, 302)
        self.assertEqual(self.create(f"once@{DOMAIN}", operation_id=operation_id).status_code, 302)
        self.assertEqual(User.objects.filter(email=f"once@{DOMAIN}").count(), 1)
        reused = self.create(f"other@{DOMAIN}", operation_id=operation_id)
        self.assertEqual(reused.status_code, 409)
        self.assertFalse(User.objects.filter(email=f"other@{DOMAIN}").exists())

    def test_only_an_administrator_may_add_accounts_or_change_auto_enrollment(self):
        crew_client, crew = self.harness.sign_in("crew-accounts")
        # The harness's sign-in turns auto-enrollment on; start from off again.
        Organization.objects.filter(pk=self.org.pk).update(auto_enroll=False)
        self.assertEqual(crew_client.get(URL).status_code, 403)
        self.assertContains(self.admin_client.get("/administration/"), f'href="{URL}"')
        # A direct command request is refused and audited, whatever the page shows.
        from cya.accounts import administration
        from cya.core.audit_commands import CommandDenied

        ids = {
            "organization_id": str(self.org.pk),
            "actor_id": str(crew.pk),
            "correlation_id": str(uuid4()),
            "request_attempt_id": str(uuid4()),
        }
        with self.assertRaises(CommandDenied):
            administration.create_accounts(
                accounts=[administration.new_account(f"z@{DOMAIN}")],
                operation_id=str(uuid4()),
                **ids,
            )
        with self.assertRaises(CommandDenied):
            administration.set_auto_enrollment(enabled=True, operation_id=str(uuid4()), **ids)
        self.assertEqual(self.audits("USER_ACCOUNTS_CREATE"), [("DENIED", "FORBIDDEN", None)])
        self.assertEqual(self.audits("AUTO_ENROLLMENT_SET"), [("DENIED", "FORBIDDEN", None)])
        self.assertFalse(User.objects.filter(email=f"z@{DOMAIN}").exists())
        self.assertFalse(Organization.objects.get(pk=self.org.pk).auto_enroll)

    # Auto-enrollment ---------------------------------------------------------------------------

    def test_an_administrator_turns_auto_enrollment_on_and_off(self):
        self.assertContains(self.admin_client.get(URL), "Auto-enrollment is <strong>off</strong>.")
        response = self.post(self.admin_client, "auto_enroll", auto_enroll="on")
        self.assertRedirects(response, URL + "?auto_enroll=on", fetch_redirect_response=False)
        self.assertTrue(Organization.objects.get(pk=self.org.pk).auto_enroll)
        self.assertContains(
            self.admin_client.get(response["Location"]), "Auto-enrollment is now on."
        )
        event = AuditEvent.objects.get(action="AUTO_ENROLLMENT_SET", outcome="SUCCEEDED")
        self.assertEqual(event.prior_snapshot["values"], {"auto_enroll": False})
        self.assertEqual(event.new_snapshot["values"], {"auto_enroll": True})
        # With it on, a person with no account is enrolled with Crew at sign-in (AUTH-6). (The
        # harness's sign-in registers the test agency with it on in any case.)
        _client, enrolled = self.harness.sign_in("walk-in")
        self.assertEqual(current_role_codes(enrolled), ("CREW",))
        # Asking for the current value changes nothing and is audited as refused.
        again = self.post(self.admin_client, "auto_enroll", auto_enroll="on")
        self.assertContains(again, "Auto-enrollment is already on.", status_code=409)
        self.assertEqual(
            self.audits("AUTO_ENROLLMENT_SET"),
            [("FAILED", "NO_CHANGE", None), ("SUCCEEDED", None, "ORGANIZATION")],
        )
        off = self.post(self.admin_client, "auto_enroll", auto_enroll="off")
        self.assertRedirects(off, URL + "?auto_enroll=off", fetch_redirect_response=False)
        self.assertFalse(Organization.objects.get(pk=self.org.pk).auto_enroll)
        bad = self.post(self.admin_client, "auto_enroll", auto_enroll="maybe")
        self.assertContains(bad, "Choose on or off.", status_code=400)
