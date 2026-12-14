"""The in-app contact form (SPEC 15.7.0 TEN-16, issue #539): page, checks and delivery.

The intake itself is tested in cya.routing.test_contact_app_intake; here its answer is stubbed,
so these tests use the agency database only, as the page does (TEN-4).
"""

import json
import re
import urllib.error
from io import BytesIO
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from cya.accounts.ratelimit import LIMITER
from cya.contact import delivery
from cya.contact.categories import SUGGESTED_CATEGORIES
from cya.routing.models import ContactTicket
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

URL = "/contact/"
INTAKE_URL = "https://app.example.test/intake/contact/"
KEY = "synthetic-intake-key-" + "k" * 32
INBOX = "team@operator.example.test"
SUPPORT = "support@operator.example.test"
MAIL = {
    "CYA_CONTACT_INTAKE_URL": INTAKE_URL,
    "CYA_CONTACT_INTAKE_KEY": KEY,
    "CYA_CONTACT_TEAM_INBOX": INBOX,
    "CYA_SUPPORT_SENDER": SUPPORT,
    "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
}
TEXT = "Synthetic message text q5521z"


def message(**changes):
    values = {
        "message_id": "6f1f1f1f-1111-4111-8111-111111111111",
        "sender_name": "Synthetic Crew",
        "sender_email": "crew@agency.example.test",
        "agency_id": "7a2a2a2a-2222-4222-8222-222222222222",
        "agency_name": "Sample Agency",
        "user_id": "8b3b3b3b-3333-4333-8333-333333333333",
        "roles": frozenset({"CREW"}),
        "category": "QUESTION",
        "subject": "Synthetic subject",
        "text": TEXT,
    }
    values.update(changes)
    from cya.contact.views import Message

    return Message(**values)


class Answer:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return BytesIO(self.body)

    def __exit__(self, *args):
        return False


def opener(body=None, error=None):
    calls = []

    def call(request, timeout):
        calls.append(request)
        if error is not None:
            raise error
        return Answer(body)

    call.calls = calls
    return call


class CategoryTests(SimpleTestCase):
    def test_the_page_and_the_routing_database_list_the_same_suggestions(self):
        self.assertEqual(list(SUGGESTED_CATEGORIES), list(ContactTicket.SUGGESTIONS))

    def test_the_owner_approved_suggestions(self):
        self.assertEqual(
            [label for _key, label in SUGGESTED_CATEGORIES],
            [
                "Help using the app",
                "Something is not working",
                "Question",
                "Feature request",
                "Account or sign-in access",
                "Privacy or data request",
                "Billing or subscription",
                "Other",
            ],
        )


@override_settings(**MAIL)
class DeliveryTests(SimpleTestCase):
    def setUp(self):
        # Message-ID needs the host name; the test network guard forbids looking it up.
        patcher = mock.patch("django.core.mail.message.DNS_NAME", "cya.example.test")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_new_message_goes_to_the_intake_the_team_and_once_to_the_sender(self):
        call = opener({"status": "accepted", "reference": "CT-ABC", "created": True})
        outcome = delivery.deliver(message(), opener=call)
        self.assertEqual(outcome, delivery.Outcome(True, True, "CT-ABC", True, True))
        sent = json.loads(call.calls[0].data)
        self.assertEqual(sent["source"], "app")
        self.assertEqual(sent["suggested_category"], "QUESTION")
        self.assertEqual(call.calls[0].get_header("Authorization"), f"Bearer {KEY}")
        self.assertEqual(call.calls[0].full_url, INTAKE_URL)
        team, received = mail.outbox
        self.assertEqual(team.to, [INBOX])
        self.assertIn(TEXT, team.body)
        self.assertIn("Sample Agency", team.body)
        self.assertIn("a hint, not a classification", team.body)
        self.assertEqual(received.to, ["crew@agency.example.test"])
        self.assertIn("CT-ABC", received.body)
        self.assertNotIn(TEXT, received.body)  # the received email never repeats the message

    def test_a_repeated_message_sends_no_second_email(self):
        call = opener({"status": "accepted", "reference": "CT-ABC", "created": False})
        outcome = delivery.deliver(message(), opener=call)
        self.assertEqual(outcome, delivery.Outcome(True, False, "CT-ABC", False, False))
        self.assertEqual(mail.outbox, [])

    def test_the_team_email_still_goes_when_the_intake_fails(self):
        for failure in (
            urllib.error.HTTPError(INTAKE_URL, 503, "unavailable", {}, None),
            urllib.error.URLError("synthetic"),
            TimeoutError(),
        ):
            mail.outbox.clear()
            with self.subTest(failure=type(failure).__name__):
                outcome = delivery.deliver(message(), opener=opener(error=failure))
                self.assertEqual(outcome, delivery.Outcome(False, False, "", True, False))
                self.assertEqual([m.to for m in mail.outbox], [[INBOX]])

    def test_an_unexpected_answer_is_not_trusted(self):
        for body in ({"status": "accepted"}, {"status": "refused"}, ["accepted"]):
            mail.outbox.clear()
            with self.subTest(body=body):
                outcome = delivery.deliver(message(), opener=opener(body))
                self.assertFalse(outcome.stored)
                self.assertFalse(outcome.received_email_sent)

    @override_settings(CYA_CONTACT_INTAKE_URL="")
    def test_an_unconfigured_intake_is_a_failure_not_a_crash(self):
        outcome = delivery.deliver(message(), opener=opener(error=AssertionError("not called")))
        self.assertEqual(outcome, delivery.Outcome(False, False, "", True, False))


class RedirectTests(SimpleTestCase):
    def test_the_intake_request_never_follows_a_redirect(self):
        # The request carries the intake key and the message; a 3xx must not forward them.
        handler = delivery._RefuseRedirects()
        request = delivery.urllib.request.Request(INTAKE_URL, data=b"{}", method="POST")
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                self.assertIsNone(
                    handler.redirect_request(request, None, code, "moved", {}, "https://x.test/")
                )


@override_settings(**real_collaborator_settings(), **MAIL)
class ContactPageTests(TransactionTestCase):
    def setUp(self):
        LIMITER.reset()
        self.addCleanup(LIMITER.reset)
        patcher = mock.patch("django.core.mail.message.DNS_NAME", "cya.example.test")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.harness = RoleHttpHarness()
        self.client, self.user = self.harness.sign_in("contact-crew")

    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def form(self):
        page = self.client.get(URL)
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        return html, {
            "csrfmiddlewaretoken": re.search(
                r'name="csrfmiddlewaretoken" value="([^"]+)"', html
            ).group(1),
            "message_id": re.search(r'name="message_id" value="([^"]+)"', html).group(1),
            "category": "FEATURE",
            "subject": "Synthetic subject",
            "message": TEXT,
        }

    def deliver(self, created=True):
        answer = {"status": "accepted", "reference": "CT-XYZ", "created": created}
        return mock.patch.object(delivery, "_open", opener(answer))

    def test_the_page_shows_the_sender_from_the_session_and_warns_about_patient_data(self):
        html, _data = self.form()
        self.assertIn(self.user.email, html)
        self.assertIn("Sample Agency", html)
        self.assertIn("Do not include patient information", html)
        for _key, label in SUGGESTED_CATEGORIES:
            self.assertIn(label, html)

    def test_signed_out_visitors_are_sent_to_sign_in(self):
        from django.test import Client

        self.assertEqual(Client().get(URL).status_code, 302)

    def test_sending_delivers_with_session_sender_details_and_redirects(self):
        _html, data = self.form()
        # Fields the sender cannot set are ignored, whatever the form sends.
        data.update(
            name="Someone Else", email="other@example.test", agency_id="x", roles="ADMINISTRATOR"
        )
        call = opener({"status": "accepted", "reference": "CT-XYZ", "created": True})
        with mock.patch.object(delivery, "_open", call):
            response = self.client.post(URL, data)
        self.assertEqual((response.status_code, response["Location"]), (302, URL + "?sent=1"))
        sent = json.loads(call.calls[0].data)
        self.assertEqual(sent["email"], self.user.email)
        self.assertEqual(sent["user_id"], str(self.user.pk))
        self.assertEqual(sent["agency_id"], str(self.harness.org.pk))
        self.assertEqual(sent["user_roles"], ["CREW"])
        self.assertEqual(sent["suggested_category"], "FEATURE")
        self.assertEqual(sent["message_id"], data["message_id"])
        self.assertEqual(len(mail.outbox), 2)
        page = self.client.get(URL + "?sent=1").content.decode()
        self.assertIn("Your message was sent", page)
        self.assertIn("CT-XYZ", page)
        self.assertIn("A confirmation email is on its way", page)
        # The outcome is shown once; a reload does not repeat it.
        self.assertNotIn("CT-XYZ", self.client.get(URL + "?sent=1").content.decode())

    def test_a_failed_confirmation_email_is_shown_with_the_reference(self):
        _html, data = self.form()
        call = opener({"status": "accepted", "reference": "CT-XYZ", "created": True})
        with (
            mock.patch.object(delivery, "_open", call),
            mock.patch.object(delivery, "send_received_email", return_value=False),
        ):
            self.assertEqual(self.client.post(URL, data).status_code, 302)
        page = self.client.get(URL + "?sent=1").content.decode()
        self.assertIn("CT-XYZ", page)
        self.assertIn("could not send the confirmation email", page)

    def test_a_repeated_message_shows_its_reference_without_new_emails(self):
        _html, data = self.form()
        call = opener({"status": "accepted", "reference": "CT-XYZ", "created": False})
        with mock.patch.object(delivery, "_open", call):
            self.assertEqual(self.client.post(URL, data).status_code, 302)
        self.assertEqual(mail.outbox, [])
        page = self.client.get(URL + "?sent=1").content.decode()
        self.assertIn("CT-XYZ", page)
        self.assertNotIn("confirmation email", page)

    def test_a_team_email_without_a_ticket_says_no_reference_was_issued(self):
        _html, data = self.form()
        call = opener(error=urllib.error.URLError("synthetic"))
        with mock.patch.object(delivery, "_open", call):
            self.assertEqual(self.client.post(URL, data).status_code, 302)
        page = self.client.get(URL + "?sent=1").content.decode()
        self.assertIn("a reference number could not be issued", page)

    def test_invalid_fields_are_refused_without_sending(self):
        _html, data = self.form()
        cases = {
            "category": {"category": "SPAM"},
            "subject": {"subject": "   "},
            "message": {"message": ""},
            "long subject": {"subject": "s" * 201},
            "subject with a line break": {"subject": "Synthetic\nBcc: x@example.test"},
            "subject with a carriage return": {"subject": "Synthetic\rsubject"},
            "long message": {"message": "m" * 10001},
        }
        call = opener(error=AssertionError("must not be called"))
        with mock.patch.object(delivery, "_open", call):
            for name, change in cases.items():
                with self.subTest(case=name):
                    response = self.client.post(URL, {**data, **change})
                    self.assertEqual(response.status_code, 400)
                    self.assertIn('aria-invalid="true"', response.content.decode())
        self.assertEqual(call.calls, [])
        self.assertEqual(mail.outbox, [])

    @override_settings(CYA_CONTACT_USER_RATE_LIMIT=2)
    def test_a_user_is_limited_per_hour(self):
        _html, data = self.form()
        call = opener({"status": "accepted", "reference": "CT-XYZ", "created": True})
        with mock.patch.object(delivery, "_open", call):
            codes = [self.client.post(URL, data).status_code for _ in range(3)]
        self.assertEqual(codes, [302, 302, 429])

    def test_nothing_reaches_the_agency_database(self):
        from django.db import connection

        _html, data = self.form()
        with connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM audit_event")
            before = cursor.fetchone()[0]
        call = opener({"status": "accepted", "reference": "CT-XYZ", "created": True})
        with mock.patch.object(delivery, "_open", call):
            self.client.post(URL, data)
        with connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM audit_event")
            self.assertEqual(cursor.fetchone()[0], before)
            cursor.execute(
                "SELECT COUNT(*) FROM audit_event WHERE CAST(new_snapshot AS CHAR) LIKE %s",
                [f"%{TEXT}%"],
            )
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_sending_is_refused_during_view_as(self):
        _html, data = self.form()
        call = opener(error=AssertionError("must not be called"))
        with (
            mock.patch.object(delivery, "_open", call),
            mock.patch("cya.contact.views.current_view_as", return_value=object()),
            mock.patch("cya.contact.views.refuse") as refused,
        ):
            response = self.client.post(URL, data)
        refused.assert_called_once_with("CONTACT_SEND")
        self.assertEqual(response.status_code, 403)
        self.assertEqual((call.calls, mail.outbox), ([], []))

    def test_a_failure_of_both_paths_tells_the_sender(self):
        _html, data = self.form()
        call = opener(error=urllib.error.URLError("synthetic"))
        with (
            mock.patch.object(delivery, "_open", call),
            override_settings(CYA_CONTACT_TEAM_INBOX=""),
        ):
            response = self.client.post(URL, data)
        self.assertEqual(response.status_code, 503)
        self.assertIn("could not be sent", response.content.decode())
