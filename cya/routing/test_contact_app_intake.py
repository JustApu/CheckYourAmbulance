"""The contact intake's in-app messages (SPEC 15.7.0 TEN-16, issue #539)."""

import json

from django.test import Client, TransactionTestCase, override_settings

from cya.accounts.fields import new_id
from cya.accounts.ratelimit import LIMITER
from cya.routing import tickets
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import ContactTicket
from cya.routing.tests import RoutingAuditCleanup

INTAKE = "/intake/contact/"
KEY = "synthetic-intake-key-" + "k" * 32


@override_settings(CYA_CONTACT_INTAKE_KEY=KEY)
class AppIntakeTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        LIMITER.reset()
        self.addCleanup(LIMITER.reset)
        self.client = Client(enforce_csrf_checks=True, REMOTE_ADDR="192.0.2.78")

    def payload(self, **changes):
        body = {
            "message_id": new_id(),
            "name": "Synthetic Crew",
            "email": "crew@agency.example.test",
            "message": "Synthetic app message q7731z",
            "source": "app",
            "agency_id": new_id(),
            "agency_name": "Sample Agency",
            "user_id": new_id(),
            "user_roles": ["CREW", "SUPERVISOR"],
            "subject": "Synthetic subject",
            "suggested_category": "BROKEN",
        }
        body.update(changes)
        return body

    def post(self, body):
        return self.client.post(
            INTAKE,
            data=json.dumps(body),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {KEY}",
        )

    def test_an_app_message_is_stored_with_its_source_sender_and_suggestion(self):
        body = self.payload()
        response = self.post(body)
        self.assertEqual(response.status_code, 200)
        ticket = ContactTicket.objects.using(ROUTING_ALIAS).get(message_id=body["message_id"])
        self.assertEqual(
            response.json(),
            {"status": "accepted", "reference": tickets.reference(str(ticket.pk)), "created": True},
        )
        self.assertEqual(ticket.source, ContactTicket.APP)
        self.assertEqual(ticket.agency_id, body["agency_id"])
        self.assertEqual(ticket.sender_user_id, body["user_id"])
        self.assertEqual(ticket.sender_roles, "CREW,SUPERVISOR")
        self.assertEqual(ticket.subject, "Synthetic subject")
        self.assertEqual(ticket.suggested_category, "BROKEN")
        # The suggestion is a hint: the ticket stays new and unclassified.
        self.assertIsNone(ticket.classification)
        self.assertEqual(ticket.state, ContactTicket.NEW)

    def test_a_repeated_app_message_is_not_created_again(self):
        body = self.payload()
        self.post(body)
        self.assertFalse(self.post(body).json()["created"])
        self.assertEqual(ContactTicket.objects.using(ROUTING_ALIAS).count(), 1)

    def test_a_website_message_answer_and_fields_are_unchanged(self):
        body = {
            "message_id": new_id(),
            "name": "Synthetic Visitor",
            "email": "visitor@example.test",
            "message": "Synthetic website message",
        }
        response = self.post(body)
        self.assertEqual(response.json(), {"status": "accepted"})
        ticket = ContactTicket.objects.using(ROUTING_ALIAS).get(message_id=body["message_id"])
        self.assertEqual((ticket.source, ticket.suggested_category), (ContactTicket.WEBSITE, ""))

    def test_malformed_app_fields_are_refused(self):
        cases = {
            "missing field": {"subject": None},
            "unknown suggestion": {"suggested_category": "SPAM"},
            "classification as suggestion": {"suggested_category": "SUPPORT"},
            "list as suggestion": {"suggested_category": ["QUESTION"]},
            "object as suggestion": {"suggested_category": {"code": "QUESTION"}},
            "null suggestion": {"suggested_category": None},
            "unknown role": {"user_roles": ["OWNER"]},
            "duplicate role": {"user_roles": ["CREW", "CREW"]},
            "bad agency id": {"agency_id": "x"},
            "bad user id": {"user_id": "x"},
            "empty subject": {"subject": "  "},
            "long subject": {"subject": "s" * 201},
            "subject with a line break": {"subject": "Synthetic\nsubject"},
            "subject with a carriage return": {"subject": "Synthetic\rsubject"},
            "wrong source": {"source": "website"},
        }
        for name, change in cases.items():
            body = self.payload(**change)
            if change.get("subject", "") is None:
                del body["subject"]
            with self.subTest(case=name):
                self.assertEqual(self.post(body).status_code, 400)
        self.assertEqual(ContactTicket.objects.using(ROUTING_ALIAS).count(), 0)

    def test_a_website_message_cannot_carry_one_app_field(self):
        body = {
            "message_id": new_id(),
            "name": "Synthetic Visitor",
            "email": "visitor@example.test",
            "message": "Synthetic website message",
            "suggested_category": "QUESTION",
        }
        self.assertEqual(self.post(body).status_code, 400)

    def test_removing_content_empties_the_app_sender_details(self):
        body = self.payload()
        self.post(body)
        ticket = ContactTicket.objects.using(ROUTING_ALIAS).get(message_id=body["message_id"])
        from django.utils import timezone

        tickets._remove_content(ticket, ContactTicket.RETENTION, timezone.now())
        ticket.save(using=ROUTING_ALIAS)
        ticket.refresh_from_db(using=ROUTING_ALIAS)
        self.assertEqual(
            (
                ticket.agency_id,
                ticket.agency_name,
                ticket.sender_user_id,
                ticket.sender_roles,
                ticket.subject,
                ticket.message,
            ),
            ("", "", "", "", "", ""),
        )
        # TEN-16 lists what remains; the source and the sender's suggestion are not on it.
        self.assertEqual((ticket.source, ticket.suggested_category), ("", ""))
