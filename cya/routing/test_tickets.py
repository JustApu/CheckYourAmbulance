"""Contact messages and their tickets (SPEC 12.1.0 TEN-16; issue #425).

TEN-16's required test, item by item: the intake stores nothing without a valid key and nothing new
for a repeated message id (ContactIntakeTests); only an active system administrator outside view-as
reaches a ticket page or action (TicketAccessTests); every action records a routing audit event
that carries no message text, sender details or typed text (TicketActionTests); deleting and the
end of a retention period leave none of the removed content, only spam without a reply can be
deleted (TicketActionTests, TicketRetentionTests); the retention job removes nothing before the
classification's period has passed (TicketRetentionTests); stored text is never rendered as HTML,
and a reply the mail server did not accept is never recorded as sent (TicketActionTests).
"""

import importlib
import io
import json
import re
import smtplib
import time
from datetime import UTC, datetime, timedelta
from unittest import mock

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core import mail
from django.core.management import call_command
from django.db import DatabaseError, connections
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import resolve, reverse
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY
from cya.accounts.ratelimit import LIMITER
from cya.routing import tickets, tickets_views
from cya.routing.admin_middleware import SESSION_ADMIN_AUTH_TIME_KEY, SESSION_ADMIN_ID_KEY
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    ContactRetention,
    ContactTicket,
    ContactTicketEntry,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    SystemAdministrator,
    TroubleshootAccess,
)
from cya.routing.test_domains import make_agency
from cya.routing.tests import RoutingAuditCleanup
from cya.view_as.context import ViewAsContext, ViewAsRefused, bind

INTAKE = "/intake/contact/"
HOME = "/system-admin/tickets/"
KEY = "synthetic-intake-key-" + "k" * 32
SUPPORT = "support@operator.example.test"
NAME = "Synthetic Sender Zed"
EMAIL = "zed.sender@example.test"
# Issue #446: markers with non-hex letters can never occur inside a hex UUID in a snapshot.
MESSAGE = "First line of the synthetic message\nSecond line with private detail q4471z"
TYPED = "Synthetic typed text q9182z"


def make_admin(active=True):
    return SystemAdministrator.objects.using(ROUTING_ALIAS).create(
        id=new_id(),
        email=f"admin-{new_id()[:8]}@system.example.test",
        active=active,
        deactivated_at=None if active else timezone.now(),
    )


def admin_client(administrator, **client_options):
    store = SessionStore()
    store[SESSION_ADMIN_ID_KEY] = str(administrator.pk)
    store[SESSION_ADMIN_AUTH_TIME_KEY] = int(time.time())
    store.save()
    client = Client(**client_options)
    client.cookies[settings.SESSION_COOKIE_NAME] = store.session_key
    return client


def seed_retention(**months):
    """The retention rows migration 0011 seeds; a test flush empties the table."""
    for key, _label in ContactRetention.KEYS:
        ContactRetention.objects.using(ROUTING_ALIAS).update_or_create(
            classification=key, defaults={"months": months.get(key, 36)}
        )


def make_ticket(message=MESSAGE, **overrides):
    fields = tickets.validate_message(
        {
            "message_id": new_id(),
            "name": NAME,
            "email": EMAIL,
            "message": message,
        }
    )
    stored = tickets.store_message(fields, now=overrides.pop("now", None))
    ticket = ContactTicket.objects.using(ROUTING_ALIAS).get(pk=stored.ticket_id)
    if overrides:
        for name, value in overrides.items():
            setattr(ticket, name, value)
        ticket.save(using=ROUTING_ALIAS)
    return ticket


def events(ticket=None, action=None):
    rows = RoutingAuditEvent.objects.using(ROUTING_ALIAS).order_by("recorded_at", "id")
    if ticket is not None:
        rows = rows.filter(target_type=tickets.TARGET_TYPE, target_id=str(ticket.pk))
    if action is not None:
        rows = rows.filter(action=action)
    return list(rows)


def view_as_context():
    return ViewAsContext(new_id(), new_id(), new_id(), new_id())


class AcceptingMailer:
    def __init__(self):
        self.sent = []

    def send(self, **message):
        self.sent.append(message)


class RefusingMailer:
    def send(self, **message):
        raise smtplib.SMTPRecipientsRefused({message["to"]: (550, b"synthetic refusal")})


@override_settings(CYA_CONTACT_INTAKE_KEY=KEY)
class ContactIntakeTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        LIMITER.reset()
        self.addCleanup(LIMITER.reset)
        self.client = Client(enforce_csrf_checks=True, REMOTE_ADDR="192.0.2.77")

    def payload(self, **changes):
        body = {
            "message_id": new_id(),
            "name": NAME,
            "email": EMAIL,
            "message": MESSAGE,
        }
        body.update(changes)
        return body

    def post(self, body, *, key=KEY, raw=None, content_type="application/json"):
        headers = {} if key is None else {"HTTP_AUTHORIZATION": f"Bearer {key}"}
        data = raw if raw is not None else json.dumps(body)
        return self.client.post(INTAKE, data=data, content_type=content_type, **headers)

    def count(self):
        return ContactTicket.objects.using(ROUTING_ALIAS).count()

    def test_a_valid_message_is_stored_as_a_new_unclassified_ticket_without_request_details(self):
        body = self.payload()
        response = self.post(body)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {"status": "accepted"})
        ticket = ContactTicket.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(
            (ticket.message_id, ticket.sender_name, ticket.sender_email),
            (body["message_id"], NAME, EMAIL),
        )
        self.assertEqual(ticket.message, MESSAGE)
        self.assertEqual((ticket.state, ticket.classification), (ContactTicket.NEW, None))
        self.assertEqual(ticket.last_event_at, ticket.received_at)
        stored = repr(ContactTicket.objects.using(ROUTING_ALIAS).values().get(pk=ticket.pk)) + repr(
            list(RoutingAuditEvent.objects.using(ROUTING_ALIAS).values())
        )
        self.assertNotIn("192.0.2.77", stored)
        self.assertNotIn(KEY, stored)

    def test_a_category_or_any_other_field_is_refused(self):
        """Senders never choose a category (owner, 2026-12-05); the intake takes no such field."""
        for extra in ({"category": "Synthetic billing question"}, {"category": None}, {"ip": "x"}):
            with self.subTest(extra=extra):
                response = self.post(self.payload(**extra))
                self.assertEqual(
                    (response.status_code, response.json()), (400, {"status": "unexpected_field"})
                )
        self.assertEqual(self.count(), 0)
        self.assertFalse(hasattr(ContactTicket, "category"))

    def test_nothing_is_stored_without_the_valid_key(self):
        for key in (None, "", "wrong-" + KEY, KEY[:-1], KEY + "x", KEY.upper()):
            with self.subTest(key=key):
                response = self.post(self.payload(), key=key)
                self.assertEqual(response.status_code, 401)
        response = self.client.post(
            INTAKE,
            data=json.dumps(self.payload()),
            content_type="application/json",
            HTTP_AUTHORIZATION=KEY,  # not a Bearer credential
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.count(), 0)

    def test_the_key_is_compared_in_constant_time(self):
        with mock.patch.object(
            tickets_views.hmac, "compare_digest", wraps=tickets_views.hmac.compare_digest
        ) as compare:
            self.post(self.payload(), key="wrong-" + KEY)
        compare.assert_called_once()
        self.assertEqual(self.count(), 0)

    @override_settings(CYA_CONTACT_INTAKE_KEY="")
    def test_with_no_key_configured_every_request_is_refused(self):
        # 401, as for a wrong key, so the answer does not say whether a key is configured.
        for key in (KEY, ""):
            response = self.post(self.payload(), key=key)
            self.assertEqual(
                (response.status_code, response.json()), (401, {"status": "unauthorized"})
            )
        self.assertEqual(self.count(), 0)

    def test_only_the_intake_path_is_routing_only(self):
        from cya.routing.middleware import ROUTING_ONLY_PATHS

        self.assertEqual(ROUTING_ONLY_PATHS, {reverse("contact-intake")})
        # No other route lives under /intake/: a new one would need its own review.
        from cya import urls

        under_intake = [
            pattern
            for pattern in urls.urlpatterns
            if str(pattern.pattern).lstrip("^").startswith("intake")
        ]
        self.assertEqual([pattern.name for pattern in under_intake], ["contact-intake"])
        self.assertEqual(self.client.post("/intake/contact/x/").status_code, 404)

    def test_a_repeated_message_id_stores_nothing_new_and_answers_the_same(self):
        body = self.payload()
        first = self.post(body)
        again = self.post(body)
        changed = self.post(dict(body, message="A different synthetic message"))
        for response in (first, again, changed):
            self.assertEqual((response.status_code, response.json()), (200, {"status": "accepted"}))
        ticket = ContactTicket.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(ticket.message, MESSAGE)

    def test_a_concurrent_duplicate_insert_stores_nothing_new(self):
        fields = tickets.validate_message(self.payload())
        first = tickets.store_message(fields)
        real_using = tickets.ContactTicket.objects.using
        calls = {"n": 0}

        def stale_using(alias):
            # The first existence check misses the row another request has just stored, so the
            # insert meets the unique message id.
            calls["n"] += 1
            return real_using(alias).none() if calls["n"] == 1 else real_using(alias)

        with mock.patch.object(tickets.ContactTicket.objects, "using", side_effect=stale_using):
            again = tickets.store_message(fields)
        self.assertEqual((again.ticket_id, again.created), (first.ticket_id, False))
        self.assertEqual(self.count(), 1)

    def test_oversized_or_malformed_messages_are_refused_and_nothing_is_stored(self):
        cases = {
            "name": "n" * 201,
            "email": "a" * 245 + "@example.test",
            "message": "m" * 10001,
        }
        for field, value in cases.items():
            with self.subTest(field=field):
                response = self.post(self.payload(**{field: value}))
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"status": f"invalid_{field}"})
        for changes in (
            {"message_id": "not-a-uuid"},
            {"message_id": new_id().upper()},
            {"name": "   "},
            {"email": "not an address"},
            {"message": ""},
            {"message": 12},
            {"name": "nul\x00name"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.post(self.payload(**changes)).status_code, 400)
        self.assertEqual(self.post(None, raw="[1, 2]").status_code, 400)
        self.assertEqual(self.post(None, raw="{not json").status_code, 400)
        self.assertEqual(self.post(None, raw="a=b", content_type="text/plain").status_code, 400)
        self.assertEqual(self.count(), 0)

    def test_the_size_limits_themselves_are_accepted(self):
        response = self.post(
            self.payload(
                name="n" * 200,
                email="a" * 64 + "@" + "b" * 63 + "." + "c" * 63 + "." + "d" * 57,
                message="m" * 10000,
            )
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_text_that_is_not_valid_utf8_is_refused(self):
        valid = json.dumps(self.payload()).encode("utf-8")
        invalid = valid.replace(b"Zed", b"Z\xff\xfed")
        self.assertEqual(self.post(None, raw=invalid).status_code, 400)
        # A lone surrogate escape decodes, but is not UTF-8 text.
        surrogate = json.dumps(self.payload()).replace("Zed", "Z\\ud800d")
        response = self.post(None, raw=surrogate)
        self.assertEqual(
            (response.status_code, response.json()), (400, {"status": "invalid_encoding"})
        )
        self.assertEqual(self.count(), 0)

    def test_an_oversized_body_is_refused(self):
        raw = json.dumps(self.payload(message="p" * (tickets_views.INTAKE_MAX_BODY_BYTES + 1)))
        self.assertEqual(self.post(None, raw=raw).status_code, 413)
        self.assertEqual(self.count(), 0)

    def test_only_post_is_accepted(self):
        for method in ("get", "put", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(INTAKE, HTTP_AUTHORIZATION=f"Bearer {KEY}")
                self.assertEqual(response.status_code, 405)
        self.assertEqual(self.count(), 0)

    @override_settings(CYA_CONTACT_INTAKE_RATE_LIMIT=2, CYA_CONTACT_INTAKE_RATE_WINDOW_SECONDS=60)
    def test_the_intake_is_rate_limited(self):
        self.assertEqual(self.post(self.payload()).status_code, 200)
        self.assertEqual(self.post(self.payload(), key="wrong-" + KEY).status_code, 401)
        refused = self.post(self.payload())
        self.assertEqual(refused.status_code, 429)
        self.assertTrue(refused["Retry-After"])
        self.assertEqual(self.count(), 1)

    def test_an_agency_session_cookie_does_not_reach_agency_data(self):
        store = SessionStore()
        store[SESSION_USER_KEY] = new_id()
        store[SESSION_AUTH_TIME_KEY] = int(time.time())
        store.save()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = store.session_key
        self.assertEqual(self.post(self.payload()).status_code, 200)
        self.assertEqual(self.client.get(INTAKE).status_code, 405)

    def test_it_is_refused_under_view_as(self):
        request = RequestFactory().post(
            INTAKE,
            data=json.dumps(self.payload()),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {KEY}",
        )
        with bind(view_as_context(), request=request), self.assertRaises(ViewAsRefused):
            tickets_views.contact_intake(request)
        self.assertEqual(self.count(), 0)


class TicketCase(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        seed_retention()
        self.admin = make_admin()
        self.client = admin_client(self.admin)
        self.ticket = make_ticket()

    def post(self, name, data=None, ticket=None, client=None):
        ticket = ticket or self.ticket
        url = reverse(name, args=[str(ticket.pk)])
        return (client or self.client).post(url, {"operation_id": new_id(), **(data or {})})

    def reload(self, ticket=None):
        return ContactTicket.objects.using(ROUTING_ALIAS).get(pk=(ticket or self.ticket).pk)

    def entries(self, ticket=None):
        return list(
            ContactTicketEntry.objects.using(ROUTING_ALIAS).filter(ticket=ticket or self.ticket)
        )


# Every console action: its URL name and the form fields it needs, on a fresh open ticket.
ACTIONS = {
    "system-admin-ticket-classify": {"classification": "SUPPORT"},
    "system-admin-ticket-reply": {"text": TYPED},
    "system-admin-ticket-reply-received": {"text": TYPED},
    "system-admin-ticket-note": {"text": TYPED},
    "system-admin-ticket-close": {},
    "system-admin-ticket-reopen": {},
    "system-admin-ticket-delete": {},
}


@override_settings(
    CYA_SUPPORT_SENDER=SUPPORT, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"
)
class TicketActionTests(TicketCase):
    def setUp(self):
        super().setUp()
        # Django resolves the host name for Message-ID; the network guard (rightly) blocks that.
        patcher = mock.patch("django.core.mail.message.DNS_NAME", "cya.example.test")
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_event_is_clean(self, event, *, ticket=None):
        ticket = ticket or self.ticket
        self.assertEqual(event.actor_kind, RoutingAuditEvent.SYSTEM_ADMIN)
        self.assertEqual(event.actor_id, str(self.admin.pk))
        self.assertEqual(
            (event.target_type, event.target_id), (tickets.TARGET_TYPE, str(ticket.pk))
        )
        self.assertIsNone(event.agency_id)
        self.assertFalse(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(event=event).exists()
        )
        text = json.dumps([event.prior_snapshot, event.new_snapshot, event.actor_label])
        for secret in (NAME, EMAIL, "First line", "q4471z", TYPED, "q9182z"):
            self.assertNotIn(secret, text)

    def test_every_action_records_a_clean_routing_audit_event_and_none_is_copied(self):
        expected = {
            "system-admin-ticket-classify": tickets.CLASSIFIED,
            "system-admin-ticket-reply": tickets.REPLY_SENT,
            "system-admin-ticket-reply-received": tickets.REPLY_RECEIVED,
            "system-admin-ticket-note": tickets.NOTE_ADDED,
            "system-admin-ticket-close": tickets.CLOSED,
            "system-admin-ticket-reopen": tickets.REOPENED,
            "system-admin-ticket-delete": tickets.DELETED,
        }
        self.assertEqual(set(expected), set(ACTIONS))
        for name, data in ACTIONS.items():
            with self.subTest(action=name):
                ticket = make_ticket()
                if name == "system-admin-ticket-reopen":
                    tickets.close(
                        str(ticket.pk), actor_id=str(self.admin.pk), operation_id=new_id()
                    )
                if name == "system-admin-ticket-delete":
                    tickets.classify(
                        str(ticket.pk), "SPAM", actor_id=str(self.admin.pk), operation_id=new_id()
                    )
                before = len(events(ticket))
                response = self.post(name, data, ticket=ticket)
                self.assertEqual(response.status_code, 302, response.content[:500])
                found = events(ticket)
                self.assertEqual(len(found), before + 1)
                self.assertEqual(found[-1].action, expected[name])
                for event in found:
                    self.assert_event_is_clean(event, ticket=ticket)
        self.assertFalse(RoutingAuditOutbox.objects.using(ROUTING_ALIAS).exists())

    def test_a_refused_action_changes_nothing_and_records_nothing(self):
        before = self.reload()
        for name in ("system-admin-ticket-reopen", "system-admin-ticket-delete"):
            with self.subTest(action=name):
                response = self.post(name)
                self.assertEqual(response.status_code, 409)
        self.assertEqual(
            self.post("system-admin-ticket-classify", {"classification": "X"}).status_code, 409
        )
        self.assertEqual(self.post("system-admin-ticket-note", {"text": "  "}).status_code, 409)
        self.assertEqual(
            self.client.post(
                reverse("system-admin-ticket-close", args=[str(self.ticket.pk)]),
                {"operation_id": "not-a-uuid"},
            ).status_code,
            400,
        )
        self.assertEqual(self.reload().state, before.state)
        self.assertEqual(events(), [])

    def test_states_move_with_the_actions(self):
        actor = {"actor_id": str(self.admin.pk)}
        ticket_id = str(self.ticket.pk)
        self.assertEqual(self.reload().state, ContactTicket.NEW)
        tickets.add_note(ticket_id, TYPED, operation_id=new_id(), **actor)
        self.assertEqual(self.reload().state, ContactTicket.OPEN)
        tickets.reply(ticket_id, TYPED, operation_id=new_id(), mailer=AcceptingMailer(), **actor)
        self.assertEqual(self.reload().state, ContactTicket.ANSWERED)
        tickets.add_reply_received(ticket_id, TYPED, operation_id=new_id(), **actor)
        self.assertEqual(self.reload().state, ContactTicket.OPEN)
        tickets.close(ticket_id, operation_id=new_id(), **actor)
        self.assertEqual(self.reload().state, ContactTicket.CLOSED)
        with self.assertRaises(tickets.TicketRefused):
            tickets.reply(
                ticket_id, TYPED, operation_id=new_id(), mailer=AcceptingMailer(), **actor
            )
        tickets.reopen(ticket_id, operation_id=new_id(), **actor)
        self.assertEqual(self.reload().state, ContactTicket.OPEN)

    def test_a_reply_is_sent_from_the_support_sender_with_the_reference_and_recorded(self):
        response = self.post("system-admin-ticket-reply", {"text": TYPED})
        self.assertEqual(response.status_code, 302)
        (message,) = mail.outbox
        self.assertEqual(message.from_email, SUPPORT)
        self.assertEqual(message.to, [EMAIL])
        self.assertIn(tickets.reference(str(self.ticket.pk)), message.subject)
        self.assertEqual(message.body, TYPED)
        (entry,) = self.entries()
        self.assertEqual((entry.kind, entry.body), (ContactTicketEntry.REPLY_SENT, TYPED))
        self.assertEqual(entry.administrator_id, str(self.admin.pk))
        self.assertEqual(self.reload().state, ContactTicket.ANSWERED)

    def test_a_retried_reply_form_is_not_sent_again(self):
        mailer = AcceptingMailer()
        operation_id = new_id()
        for _ in range(2):
            tickets.reply(
                str(self.ticket.pk),
                TYPED,
                actor_id=str(self.admin.pk),
                operation_id=operation_id,
                mailer=mailer,
            )
        self.assertEqual(len(mailer.sent), 1)
        self.assertEqual(len(self.entries()), 1)
        self.assertEqual(len(events(self.ticket, tickets.REPLY_SENT)), 1)

    def test_a_reply_the_mail_server_did_not_accept_is_not_recorded_as_sent(self):
        with self.assertRaises(tickets.TicketRefused) as caught:
            tickets.reply(
                str(self.ticket.pk),
                TYPED,
                actor_id=str(self.admin.pk),
                operation_id=new_id(),
                mailer=RefusingMailer(),
            )
        self.assertEqual(caught.exception.args[0], tickets.REPLY_NOT_ACCEPTED)
        failures = (
            smtplib.SMTPRecipientsRefused({EMAIL: (550, b"synthetic")}),
            smtplib.SMTPSenderRefused(550, b"synthetic", SUPPORT),
            smtplib.SMTPDataError(554, b"synthetic"),
            ConnectionRefusedError("synthetic"),
        )
        for failure in failures:
            with (
                self.subTest(failure=type(failure).__name__),
                mock.patch("django.core.mail.EmailMessage.send", side_effect=failure),
            ):
                response = self.post("system-admin-ticket-reply", {"text": TYPED})
                self.assertEqual(response.status_code, 502)
                self.assertContains(response, tickets.REPLY_NOT_ACCEPTED, status_code=502)
        with mock.patch("django.core.mail.EmailMessage.send", return_value=0):
            response = self.post("system-admin-ticket-reply", {"text": TYPED})
            self.assertContains(response, tickets.REPLY_NOT_ACCEPTED, status_code=502)
        self.assertEqual(self.entries(), [])
        self.assertEqual(self.reload().state, ContactTicket.NEW)
        self.assertEqual(events(self.ticket), [])

    def test_a_reply_whose_recording_failed_is_never_sent_again(self):
        mailer = AcceptingMailer()
        operation_id = new_id()
        arguments = {"actor_id": str(self.admin.pk), "operation_id": operation_id, "mailer": mailer}
        with (
            mock.patch.object(tickets, "record_change", side_effect=DatabaseError("synthetic")),
            self.assertRaises(DatabaseError),
        ):
            tickets.reply(str(self.ticket.pk), TYPED, **arguments)
        self.assertEqual(len(mailer.sent), 1)
        # The retried form: the outcome is unknown, so nothing is sent again.
        with self.assertRaises(tickets.TicketRefused) as caught:
            tickets.reply(str(self.ticket.pk), TYPED, **arguments)
        self.assertEqual(caught.exception.args[0], tickets.REPLY_OUTCOME_UNKNOWN)
        self.assertEqual(len(mailer.sent), 1)
        (pending,) = self.entries()
        self.assertEqual((pending.kind, pending.body), (ContactTicketEntry.REPLY_PENDING, TYPED))
        self.assertEqual(events(self.ticket, tickets.REPLY_SENT), [])
        page = self.client.get(reverse("system-admin-ticket", args=[str(self.ticket.pk)]))
        self.assertContains(page, "check the team mailbox")
        # A reply may have been sent, so the ticket can no longer be deleted.
        tickets.classify(
            str(self.ticket.pk), "SPAM", actor_id=str(self.admin.pk), operation_id=new_id()
        )
        response = self.post("system-admin-ticket-delete")
        self.assertContains(response, "cannot be deleted", status_code=409)
        self.assertEqual(self.reload().message, MESSAGE)

    def test_a_reply_whose_send_may_have_reached_the_server_is_never_sent_again(self):
        # A lost connection or a timeout while waiting for the server's answer: it may have taken
        # the message, so the pending entry stays and nothing is ever resent under that form.
        for failure in (
            smtplib.SMTPServerDisconnected("synthetic"),
            TimeoutError("synthetic"),
            OSError("synthetic"),
        ):
            with self.subTest(failure=type(failure).__name__):
                ticket = make_ticket()
                operation_id = new_id()
                sends = []

                class AmbiguousMailer:
                    def send(inner, _sends=sends, _failure=failure, **message):
                        _sends.append(message)
                        raise _failure

                for _ in range(2):
                    with self.assertRaises(tickets.TicketRefused) as caught:
                        tickets.reply(
                            str(ticket.pk),
                            TYPED,
                            actor_id=str(self.admin.pk),
                            operation_id=operation_id,
                            mailer=AmbiguousMailer(),
                        )
                    self.assertEqual(caught.exception.args[0], tickets.REPLY_OUTCOME_UNKNOWN)
                self.assertEqual(len(sends), 1)
                (pending,) = self.entries(ticket)
                self.assertEqual(pending.kind, ContactTicketEntry.REPLY_PENDING)
                self.assertEqual(events(ticket, tickets.REPLY_SENT), [])
        with mock.patch(
            "django.core.mail.EmailMessage.send",
            side_effect=smtplib.SMTPServerDisconnected("synthetic"),
        ):
            response = self.post("system-admin-ticket-reply", {"text": TYPED})
        self.assertContains(response, tickets.REPLY_OUTCOME_UNKNOWN, status_code=409)

    def test_a_reused_operation_id_with_different_text_is_refused(self):
        actor = {"actor_id": str(self.admin.pk)}
        for action in (tickets.add_note, tickets.add_reply_received):
            with self.subTest(action=action.__name__):
                operation_id = new_id()
                action(str(self.ticket.pk), TYPED, operation_id=operation_id, **actor)
                action(str(self.ticket.pk), TYPED, operation_id=operation_id, **actor)
                with self.assertRaises(tickets.TicketRefused) as caught:
                    action(str(self.ticket.pk), "Other text", operation_id=operation_id, **actor)
                self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        mailer = AcceptingMailer()
        operation_id = new_id()
        tickets.reply(str(self.ticket.pk), TYPED, operation_id=operation_id, mailer=mailer, **actor)
        with self.assertRaises(tickets.TicketRefused) as caught:
            tickets.reply(
                str(self.ticket.pk), "Other text", operation_id=operation_id, mailer=mailer, **actor
            )
        self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        self.assertEqual(len(mailer.sent), 1)
        # The same while the outcome is unknown: a pending entry with other text is a conflict.
        operation_id = new_id()
        with (
            mock.patch.object(tickets, "record_change", side_effect=DatabaseError("synthetic")),
            self.assertRaises(DatabaseError),
        ):
            tickets.reply(
                str(self.ticket.pk), TYPED, operation_id=operation_id, mailer=mailer, **actor
            )
        with self.assertRaises(tickets.TicketRefused) as caught:
            tickets.reply(
                str(self.ticket.pk), "Other text", operation_id=operation_id, mailer=mailer, **actor
            )
        self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        self.assertEqual(len(mailer.sent), 2)

    def test_the_mail_is_handed_over_with_no_lock_held(self):
        seen = {}

        class CheckingMailer:
            def send(inner, **message):
                # Another connection can lock the administrator and the ticket during the send.
                with connections[ROUTING_ALIAS].cursor() as cursor:
                    cursor.execute("SELECT @@in_transaction")
                    seen["in_transaction"] = cursor.fetchone()[0]

        tickets.reply(
            str(self.ticket.pk),
            TYPED,
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            mailer=CheckingMailer(),
        )
        self.assertEqual(seen["in_transaction"], 0)
        (entry,) = self.entries()
        self.assertEqual(entry.kind, ContactTicketEntry.REPLY_SENT)

    def test_a_reply_the_server_refused_leaves_no_pending_entry(self):
        for mailer in (RefusingMailer(), RefusingMailer()):
            with self.assertRaises(tickets.TicketRefused):
                tickets.reply(
                    str(self.ticket.pk),
                    TYPED,
                    actor_id=str(self.admin.pk),
                    operation_id=new_id(),
                    mailer=mailer,
                )
        self.assertEqual(self.entries(), [])

    @override_settings(CYA_SUPPORT_SENDER="")
    def test_without_a_support_sender_no_reply_is_sent(self):
        response = self.post("system-admin-ticket-reply", {"text": TYPED})
        self.assertContains(response, tickets.REPLY_SENDER_NOT_CONFIGURED, status_code=409)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(self.entries(), [])

    def test_only_spam_without_a_reply_sent_can_be_deleted(self):
        actor = {"actor_id": str(self.admin.pk)}
        for classification in (None, "PRIVACY", "SALES", "SUPPORT", "OTHER"):
            with self.subTest(classification=classification):
                ticket = make_ticket(classification=classification)
                with self.assertRaises(tickets.TicketRefused) as caught:
                    tickets.delete(str(ticket.pk), operation_id=new_id(), **actor)
                self.assertEqual(caught.exception.args[0], "ticket_not_spam")
                self.assertEqual(self.reload(ticket).message, MESSAGE)
        replied = make_ticket()
        tickets.reply(
            str(replied.pk), TYPED, operation_id=new_id(), mailer=AcceptingMailer(), **actor
        )
        tickets.classify(str(replied.pk), "SPAM", operation_id=new_id(), **actor)
        response = self.post("system-admin-ticket-delete", ticket=replied)
        self.assertContains(response, "cannot be deleted", status_code=409)
        self.assertEqual(self.reload(replied).message, MESSAGE)
        self.assertEqual(len(self.entries(replied)), 1)
        self.assertEqual(events(replied, tickets.DELETED), [])

    def test_deleting_spam_leaves_none_of_the_removed_content(self):
        actor = {"actor_id": str(self.admin.pk)}
        ticket_id = str(self.ticket.pk)
        tickets.add_note(ticket_id, TYPED, operation_id=new_id(), **actor)
        tickets.add_reply_received(ticket_id, TYPED + " pasted", operation_id=new_id(), **actor)
        tickets.classify(ticket_id, "SPAM", operation_id=new_id(), **actor)
        before = len(events(self.ticket))
        response = self.post("system-admin-ticket-delete")
        self.assertEqual(response.status_code, 302)
        ticket = self.reload()
        self.assert_removed(ticket, ContactTicket.DELETED)
        self.assertEqual(ticket.received_at, self.ticket.received_at)
        self.assertEqual(len(events(self.ticket)), before + 1)
        self.assertEqual(events(self.ticket)[-1].action, tickets.DELETED)
        page = self.client.get(reverse("system-admin-ticket", args=[ticket_id]))
        self.assertContains(page, "Deleted as spam")
        for secret in (NAME, EMAIL, "First line", TYPED):
            self.assertNotContains(page, secret)
        # Nothing can be changed, or deleted again, once the content is gone.
        for name, data in ACTIONS.items():
            with self.subTest(action=name):
                self.assertEqual(self.post(name, data).status_code, 409)

    def assert_removed(self, ticket, how):
        self.assertEqual(
            (ticket.sender_name, ticket.sender_email, ticket.message),
            ("", "", ""),
        )
        self.assertEqual(ticket.content_removed_by, how)
        self.assertIsNotNone(ticket.content_removed_at)
        self.assertEqual(self.entries(ticket), [])
        row = repr(ContactTicket.objects.using(ROUTING_ALIAS).values().get(pk=ticket.pk))
        for secret in (NAME, EMAIL, "First line", "q4471z", TYPED):
            self.assertNotIn(secret, row)

    def test_the_ticket_page_names_events_in_words_and_labels_each_field(self):
        # #438: History shows what happened, not audit codes, and each field's label is tied to it.
        actor = {"actor_id": str(self.admin.pk)}
        ticket_id = str(self.ticket.pk)
        tickets.classify(ticket_id, "SALES", operation_id=new_id(), **actor)
        tickets.add_note(ticket_id, TYPED, operation_id=new_id(), **actor)
        body = self.client.get(reverse("system-admin-ticket", args=[ticket_id])).content.decode()
        for words in ("<td>Received</td>", "<td>Classified</td>", "<td>Note added</td>"):
            self.assertIn(words, body)
        self.assertIn("<td>Succeeded</td>", body)
        for code in (tickets.CLASSIFIED, tickets.NOTE_ADDED, "SUCCEEDED", "<td>RECEIVED</td>"):
            self.assertNotIn(code, body)
        for field in ("classification", "reply", "reply-received", "note"):
            with self.subTest(field=field):
                self.assertIn(f'<label for="ticket-{field}">', body)
                self.assertIn(f'id="ticket-{field}"', body)
        self.assertIn('<dl class="ticket-facts">', body)
        self.assertIn('<pre class="ticket-text">', body)

    def test_stored_text_is_shown_as_escaped_plain_text_only(self):
        hostile = (
            '<script>alert("x")</script><b>bold</b> <a href="https://evil.example.test">x</a>'
            "\nhttps://link.example.test/path"
        )
        ticket = make_ticket(message=hostile)
        ticket.sender_name = "<i>Name</i>"
        ticket.save(using=ROUTING_ALIAS)
        tickets.add_note(
            str(ticket.pk),
            "<img src=x onerror=alert(1)>",
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
        )
        for path in (HOME, reverse("system-admin-ticket", args=[str(ticket.pk)])):
            with self.subTest(path=path):
                body = self.client.get(path).content.decode()
                for raw in (
                    "<script>alert",
                    "<b>bold",
                    '<a href="https://evil',
                    '<a href="https://link',
                    "<i>Name",
                    "<img src=x",
                ):
                    self.assertNotIn(raw, body)
                self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", body)
        page = self.client.get(reverse("system-admin-ticket", args=[str(ticket.pk)]))
        self.assertContains(page, "https://link.example.test/path")
        self.assertContains(page, "&lt;img src=x onerror=alert(1)&gt;")

    def test_the_list_shows_only_the_first_line_and_the_page_the_full_message(self):
        listing = self.client.get(HOME)
        self.assertContains(listing, "First line of the synthetic message")
        self.assertNotContains(listing, "Second line")
        self.assertNotContains(listing, NAME)
        self.assertNotContains(listing, EMAIL)
        page = self.client.get(reverse("system-admin-ticket", args=[str(self.ticket.pk)]))
        self.assertContains(page, "Second line with private detail q4471z")
        self.assertContains(page, NAME)

    def test_the_list_pages_and_filters_so_no_ticket_is_out_of_reach(self):
        base = timezone.now() - timedelta(days=1)
        made = [
            make_ticket(message=f"Paged message {n}", now=base + timedelta(minutes=n))
            for n in range(4)
        ]
        tickets.close(str(made[3].pk), actor_id=str(self.admin.pk), operation_id=new_id())
        with mock.patch.object(tickets_views, "LIST_LIMIT", 2):
            first = self.client.get(HOME).content.decode()
            # Newest first: self.ticket (now), then made[3].
            self.assertIn("Paged message 3", first)
            self.assertNotIn("Paged message 2", first)
            self.assertIn(f"?older={made[3].pk}", first)
            second = self.client.get(HOME, {"older": str(made[3].pk)}).content.decode()
            self.assertIn("Paged message 2", second)
            self.assertIn("Paged message 1", second)
            self.assertIn(f"?older={made[1].pk}", second)
            third = self.client.get(HOME, {"older": str(made[1].pk)}).content.decode()
            self.assertIn("Paged message 0", third)
            self.assertNotIn("?older=", third)
            open_only = self.client.get(HOME, {"show": "open"}).content.decode()
            self.assertNotIn("Paged message 3", open_only)
            self.assertIn("Paged message 2", open_only)

    def test_the_first_line_ends_at_any_line_break(self):
        for message in ("One\rTwo", "One\u2028Two", "One\r\nTwo", "One\x85Two"):
            with self.subTest(message=repr(message)):
                self.assertEqual(tickets.first_line(message), "One")
        self.assertEqual(tickets.first_line(""), "")

    def save_retention(self, operation_id=None, was=None, **months):
        """Post the retention form (#470) with every period, as the page sends it."""
        data = {"operation_id": operation_id or new_id()}
        for key, _label in ContactRetention.KEYS:
            data[f"was_{key}"] = str((was or {}).get(key, 36))
            data[f"months_{key}"] = str(months.get(key, data[f"was_{key}"]))
        return self.client.post(reverse("system-admin-ticket-retention"), data)

    def months(self, key):
        return ContactRetention.objects.using(ROUTING_ALIAS).get(pk=key).months

    def test_a_retention_change_is_audited_with_the_old_and_new_periods(self):
        response = self.save_retention(SPAM=6)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/system-admin/tickets/retention/?saved=saved")
        self.assertEqual(self.months("SPAM"), 6)
        (event,) = events(action=tickets.RETENTION_CHANGED)
        self.assertEqual(event.actor_id, str(self.admin.pk))
        self.assertIsNone(event.agency_id)
        self.assertEqual(event.prior_snapshot, {"classification": "SPAM", "months": 36})
        self.assertEqual(event.new_snapshot, {"classification": "SPAM", "months": 6})
        for months in ("0", "1201", "x", "-1", "", "٣"):
            with self.subTest(months=months):
                response = self.save_retention(was={"SPAM": 6}, SPAM=months)
                self.assertIn(response.status_code, (400, 409))
        self.assertEqual(len(events(action=tickets.RETENTION_CHANGED)), 1)

    def test_one_save_records_each_changed_period_and_an_unchanged_form_records_nothing(self):
        # #470: one form, one Save; each changed period is its own event with old and new.
        operation_id = new_id()
        response = self.save_retention(operation_id, SPAM=3, SALES=24)
        self.assertEqual(response.status_code, 302)
        changed = events(action=tickets.RETENTION_CHANGED)
        self.assertEqual(
            sorted((e.prior_snapshot["classification"], e.new_snapshot["months"]) for e in changed),
            [("SALES", 24), ("SPAM", 3)],
        )
        self.assertEqual(len({e.operation_id for e in changed}), 2)
        # The same Save again (a retry) records nothing more.
        self.save_retention(operation_id, SPAM=3, SALES=24)
        self.assertEqual(len(events(action=tickets.RETENTION_CHANGED)), 2)
        response = self.save_retention(was={"SPAM": 3, "SALES": 24})
        self.assertEqual(response["Location"], "/system-admin/tickets/retention/?saved=unchanged")
        self.assertEqual(len(events(action=tickets.RETENTION_CHANGED)), 2)

    def test_one_refused_period_changes_none_of_them(self):
        response = self.save_retention(SPAM=3, SALES=1201)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Enter a retention period of 1 to 1200 months.", response.content.decode())
        self.assertEqual((self.months("SPAM"), self.months("SALES")), (36, 36))
        self.assertFalse(events(action=tickets.RETENTION_CHANGED))

    def test_a_period_not_changed_on_the_form_is_not_overwritten(self):
        # Another administrator set SPAM to 12 after this page was shown with 36.
        ContactRetention.objects.using(ROUTING_ALIAS).filter(pk="SPAM").update(months=12)
        self.save_retention(SALES=24)
        self.assertEqual((self.months("SPAM"), self.months("SALES")), (12, 24))

    def field(self, page, name):
        match = re.search(rf'name="{name}"[^>]*value="([^"]*)"', page)
        return match.group(1) if match else None

    def test_a_refused_save_shows_rows_it_did_not_edit_at_their_current_period(self):
        # The page was shown with every period at 36; another administrator then set SPAM to 12.
        ContactRetention.objects.using(ROUTING_ALIAS).filter(pk="SPAM").update(months=12)
        response = self.save_retention(SALES=1201)
        self.assertEqual(response.status_code, 400)
        page = response.content.decode()
        self.assertEqual(self.field(page, "months_SPAM"), "12")
        self.assertEqual(self.field(page, "was_SPAM"), "12")
        self.assertEqual(self.field(page, "months_SALES"), "1201")
        self.assertEqual(self.field(page, "was_SALES"), "36")
        # Saving the re-shown form with SALES corrected keeps the other administrator's 12.
        self.save_retention(was={"SPAM": 12}, SPAM=12, SALES=24)
        self.assertEqual((self.months("SPAM"), self.months("SALES")), (12, 24))

    def test_a_retry_after_another_change_replays_and_changes_nothing(self):
        operation_id = new_id()
        self.assertEqual(self.save_retention(operation_id, SPAM=6).status_code, 302)
        ContactRetention.objects.using(ROUTING_ALIAS).filter(pk="SPAM").update(months=12)
        # The identical Save again is a replay of the one already applied (one operation id,
        # one request): it answers as the first did and does not put 6 back over the later 12.
        response = self.save_retention(operation_id, SPAM=6)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.months("SPAM"), 12)
        self.assertEqual(len(events(action=tickets.RETENTION_CHANGED)), 1)

    def test_a_save_over_a_concurrent_change_to_the_same_period_is_refused(self):
        # Codex review of #475: the page showed SPAM at 36, another administrator then set it to
        # 12, and this Save edits SPAM to 6 (and SALES to 24). Nothing is saved, the 12 is kept,
        # and SPAM is re-shown at 12 while the SALES edit is kept on the form.
        ContactRetention.objects.using(ROUTING_ALIAS).filter(pk="SPAM").update(months=12)
        response = self.save_retention(SPAM=6, SALES=24)
        self.assertEqual(response.status_code, 409)
        page = response.content.decode()
        self.assertIn("Another administrator changed a period you edited", page)
        self.assertEqual((self.months("SPAM"), self.months("SALES")), (12, 36))
        self.assertEqual(events(action=tickets.RETENTION_CHANGED), [])
        self.assertEqual(
            (self.field(page, "months_SPAM"), self.field(page, "was_SPAM")), ("12", "12")
        )
        self.assertEqual(
            (self.field(page, "months_SALES"), self.field(page, "was_SALES")), ("24", "36")
        )
        # Saving the re-shown form is a deliberate choice: SPAM stays 12 unless edited again.
        self.save_retention(was={"SPAM": 12}, SPAM=12, SALES=24)
        self.assertEqual((self.months("SPAM"), self.months("SALES")), (12, 24))

    def test_the_service_refuses_a_stale_expected_period_under_its_lock(self):
        ContactRetention.objects.using(ROUTING_ALIAS).filter(pk="SPAM").update(months=12)
        with self.assertRaises(tickets.TicketRefused) as caught:
            tickets.set_retentions(
                {"SPAM": 6},
                actor_id=str(self.admin.pk),
                operation_id=new_id(),
                expected={"SPAM": 36},
            )
        self.assertEqual(caught.exception.args, ("retention_changed", ["SPAM"]))
        self.assertEqual(self.months("SPAM"), 12)

    def test_a_form_missing_a_period_is_refused_whole(self):
        data = {"operation_id": new_id()}
        for key, _label in ContactRetention.KEYS:
            data[f"was_{key}"] = "36"
            data[f"months_{key}"] = "6"
        del data["months_SALES"]
        data["months_UNKNOWN"] = "1"
        response = self.client.post(reverse("system-admin-ticket-retention"), data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.months("SPAM"), 36)
        self.assertEqual(events(action=tickets.RETENTION_CHANGED), [])

    def test_the_settings_page_lists_every_period_and_the_ticket_list_only_links_it(self):
        page = self.client.get(reverse("system-admin-ticket-retention")).content.decode()
        for key, label in ContactRetention.KEYS:
            self.assertIn(f'name="months_{key}"', page)
            self.assertIn(label, page)
        self.assertEqual(page.count('type="submit"'), 1)
        self.assertIn("Shortening a period can remove content", page)
        listing = self.client.get(HOME).content.decode()
        self.assertIn('href="/system-admin/tickets/retention/"', listing)
        self.assertNotIn('name="months', listing)
        # The page's title is the name the ticket list links it by (#470 owner check).
        self.assertRegex(page, r"<h1[^>]*>\s*Retention settings\s*</h1>")
        self.assertIn('href="/system-admin/tickets/retention/">Retention settings</a>', listing)
        self.assertNotIn("Contact ticket retention", page)

    def test_a_reused_operation_id_for_a_different_change_is_refused(self):
        operation_id = new_id()
        actor = {"actor_id": str(self.admin.pk)}
        tickets.classify(str(self.ticket.pk), "SALES", operation_id=operation_id, **actor)
        tickets.classify(str(self.ticket.pk), "SALES", operation_id=operation_id, **actor)
        with self.assertRaises(tickets.TicketRefused) as caught:
            tickets.classify(str(self.ticket.pk), "OTHER", operation_id=operation_id, **actor)
        self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        self.assertEqual(self.reload().classification, "SALES")
        self.assertEqual(len(events(self.ticket)), 1)


class TicketAccessTests(TicketCase):
    def routes(self):
        """Every ticket page and action: (method, path, data)."""
        ticket_id = str(self.ticket.pk)
        yield "get", HOME, None
        yield "get", reverse("system-admin-ticket", args=[ticket_id]), None
        yield (
            "post",
            reverse("system-admin-ticket-retention"),
            {
                "operation_id": new_id(),
                **{f"was_{key}": "36" for key, _label in ContactRetention.KEYS},
                **{f"months_{key}": "36" for key, _label in ContactRetention.KEYS},
                "months_SPAM": "1",
            },
        )
        yield "get", reverse("system-admin-ticket-retention"), None
        for name, data in ACTIONS.items():
            yield "post", reverse(name, args=[ticket_id]), {"operation_id": new_id(), **data}

    def assert_untouched(self):
        ticket = self.reload()
        self.assertEqual(
            (ticket.state, ticket.classification, ticket.message),
            (ContactTicket.NEW, None, MESSAGE),
        )
        self.assertEqual(self.entries(), [])
        self.assertEqual(ContactRetention.objects.using(ROUTING_ALIAS).get(pk="SPAM").months, 36)
        self.assertFalse(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(target_type__in=[tickets.TARGET_TYPE, tickets.RETENTION_TARGET_TYPE])
            .exists()
        )
        self.assertEqual(mail.outbox, [])

    def test_the_ticket_routes_are_the_ones_listed_here(self):
        from cya.routing import tickets_urls

        names = {pattern.name for pattern in tickets_urls.urlpatterns}
        self.assertEqual(
            names,
            {"system-admin-tickets", "system-admin-ticket", "system-admin-ticket-retention"}
            | set(ACTIONS),
        )

    def test_anyone_but_an_active_system_administrator_is_refused(self):
        inactive = make_admin(active=False)
        agency_user = SessionStore()
        agency_user[SESSION_USER_KEY] = new_id()
        agency_user[SESSION_AUTH_TIME_KEY] = int(time.time())
        agency_user.save()
        agency_client = Client()
        agency_client.cookies[settings.SESSION_COOKIE_NAME] = agency_user.session_key
        stale = SessionStore()
        stale[SESSION_ADMIN_ID_KEY] = str(self.admin.pk)
        stale[SESSION_ADMIN_AUTH_TIME_KEY] = int(time.time()) - settings.CYA_SESSION_MAX_AGE - 120
        stale.save()
        stale_client = Client()
        stale_client.cookies[settings.SESSION_COOKIE_NAME] = stale.session_key
        clients = {
            "anonymous": Client(),
            "agency user": agency_client,
            "inactive administrator": admin_client(inactive),
            "expired administrator session": stale_client,
        }
        for who, client in clients.items():
            for method, path, data in self.routes():
                with self.subTest(who=who, method=method, path=path):
                    response = getattr(client, method)(path, data)
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(response["Location"], "/system-admin/sign-in/")
        self.assert_untouched()

    def test_an_administrator_deactivated_since_sign_in_is_refused(self):
        client = admin_client(self.admin)
        SystemAdministrator.objects.using(ROUTING_ALIAS).filter(pk=self.admin.pk).update(
            active=False, deactivated_at=timezone.now()
        )
        for method, path, data in self.routes():
            with self.subTest(method=method, path=path):
                self.assertEqual(getattr(client, method)(path, data).status_code, 302)
        self.assert_untouched()

    def test_an_administrator_with_view_as_access_open_is_refused(self):
        agency = make_agency()
        now = timezone.now()
        TroubleshootAccess(
            administrator=self.admin,
            agency=agency,
            scope_kind=TroubleshootAccess.VIEW_AS,
            scope_ids=[new_id()],
            target_roles=["CREW"],
            reason="Synthetic view-as reason",
            opened_at=now,
            expires_at=now + timedelta(hours=1),
            operation_id=new_id(),
        ).save(using=ROUTING_ALIAS)
        for method, path, data in self.routes():
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(path, data)
                # Refused either way: 403 from the view, or 503 when the view-as
                # resolver (TEN-15, #417) cannot reach this synthetic agency's
                # database and fails closed before any ticket view runs.
                self.assertIn(response.status_code, (403, 503))
                self.assertNotContains(response, "First line", status_code=response.status_code)
        self.assert_untouched()

    def test_every_ticket_view_is_refused_inside_a_view_as_request(self):
        for method, path, data in self.routes():
            with self.subTest(method=method, path=path):
                request = getattr(RequestFactory(), method)(path, data)
                request.cya_system_admin = self.admin
                request._dont_enforce_csrf_checks = True
                match = resolve(path)
                with bind(view_as_context(), request=request), self.assertRaises(ViewAsRefused):
                    match.func(request, *match.args, **match.kwargs)
        self.assert_untouched()

    def test_an_active_administrator_reaches_the_pages(self):
        self.assertContains(self.client.get(HOME), "Contact tickets")
        page = self.client.get(reverse("system-admin-ticket", args=[str(self.ticket.pk)]))
        self.assertContains(page, tickets.reference(str(self.ticket.pk)))
        # #438: the shell's title is the page's one <h1> (Codex review of PR #444).
        self.assertEqual(page.content.decode().count("<h1"), 1)
        self.assertContains(self.client.get("/system-admin/"), HOME)

    def test_an_unknown_ticket_is_not_found(self):
        for ticket_id in (new_id(), "not-a-uuid"):
            with self.subTest(ticket_id=ticket_id):
                response = self.client.get(reverse("system-admin-ticket", args=[ticket_id]))
                self.assertEqual(response.status_code, 404)
                response = self.client.post(
                    reverse("system-admin-ticket-close", args=[ticket_id]),
                    {"operation_id": new_id()},
                )
                self.assertIn(response.status_code, (400, 404))
        self.assertEqual(events(), [])

    def test_actions_need_csrf(self):
        client = admin_client(self.admin, enforce_csrf_checks=True)
        for method, path, data in self.routes():
            if method != "post":
                continue
            with self.subTest(path=path):
                self.assertEqual(client.post(path, data).status_code, 403)
        self.assert_untouched()


def months_ago(months, *, days=0):
    return tickets.months_before(timezone.now(), months) + timedelta(days=days)


class TicketRetentionTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        seed_retention()
        self.admin = make_admin()

    def aged(self, last_event_at, classification=None):
        ticket = make_ticket(classification=classification)
        tickets.add_note(str(ticket.pk), TYPED, actor_id=str(self.admin.pk), operation_id=new_id())
        ContactTicket.objects.using(ROUTING_ALIAS).filter(pk=ticket.pk).update(
            last_event_at=last_event_at, received_at=last_event_at
        )
        return ContactTicket.objects.using(ROUTING_ALIAS).get(pk=ticket.pk)

    def run_job(self, *args):
        out = io.StringIO()
        call_command("contact_ticket_retention", *args, stdout=out)
        return out.getvalue()

    def reload(self, ticket):
        return ContactTicket.objects.using(ROUTING_ALIAS).get(pk=ticket.pk)

    def test_every_period_starts_at_three_years(self):
        migration = importlib.import_module("cya.routing.migrations.0011_contact_tickets")
        self.assertEqual(migration.DEFAULT_MONTHS, 36)
        self.assertEqual(set(migration.RETENTION_KEYS), set(tickets.RETENTION_KEYS))
        ContactRetention.objects.using(ROUTING_ALIAS).all().delete()
        with connections[ROUTING_ALIAS].schema_editor() as editor:
            migration.seed_retention(django_apps, editor)
        self.assertEqual(
            tickets.retention_periods(), {key: 36 for key, _label in ContactRetention.KEYS}
        )

    def test_nothing_is_removed_before_the_default_period_has_passed(self):
        inside = self.aged(months_ago(36, days=1))
        past = self.aged(months_ago(36, days=-1))
        self.assertIn("removed=1", self.run_job())
        self.assertEqual(self.reload(inside).message, MESSAGE)
        self.assertEqual(
            len(ContactTicketEntry.objects.using(ROUTING_ALIAS).filter(ticket=inside)), 1
        )
        self.assertEqual(self.reload(past).content_removed_by, ContactTicket.RETENTION)

    def test_each_classification_uses_its_own_period(self):
        seed_retention(SPAM=1, SUPPORT=48)
        spam = self.aged(months_ago(2), "SPAM")
        unclassified = self.aged(months_ago(2))
        support = self.aged(months_ago(40), "SUPPORT")
        old_support = self.aged(months_ago(49), "SUPPORT")
        sales = self.aged(months_ago(37), "SALES")
        self.run_job()
        self.assertEqual(self.reload(spam).content_removed_by, ContactTicket.RETENTION)
        self.assertEqual(self.reload(unclassified).message, MESSAGE)
        self.assertEqual(self.reload(support).message, MESSAGE)
        self.assertEqual(self.reload(old_support).content_removed_by, ContactTicket.RETENTION)
        self.assertEqual(self.reload(sales).content_removed_by, ContactTicket.RETENTION)

    def test_a_ticket_inside_a_short_period_is_kept(self):
        seed_retention(SPAM=1)
        young = self.aged(timezone.now() - timedelta(days=20), "SPAM")
        self.run_job()
        self.assertEqual(self.reload(young).message, MESSAGE)

    def test_a_period_changed_after_the_scan_applies_before_removal(self):
        # The scan saw SPAM=1 month; the stored period is now 36, so nothing may be removed.
        spam = self.aged(months_ago(2), "SPAM")
        stale = {key: 1 for key, _label in ContactRetention.KEYS}
        with mock.patch.object(tickets, "retention_periods", return_value=stale):
            self.run_job()
        self.assertEqual(self.reload(spam).message, MESSAGE)
        self.assertEqual(events(spam, tickets.RETENTION_REMOVED), [])

    def test_a_reply_in_flight_holds_back_removal_until_it_is_stale(self):
        ticket = self.aged(months_ago(40))
        ContactTicketEntry.objects.using(ROUTING_ALIAS).create(
            id=tickets.pending_entry_id(new_id()),
            ticket=ticket,
            kind=ContactTicketEntry.REPLY_PENDING,
            body="",
            administrator=self.admin,
            created_at=timezone.now() - timedelta(hours=1),
        )
        self.assertIn("expired=0", self.run_job("--dry-run"))
        self.run_job()
        self.assertEqual(self.reload(ticket).message, MESSAGE)
        ContactTicketEntry.objects.using(ROUTING_ALIAS).filter(
            kind=ContactTicketEntry.REPLY_PENDING
        ).update(created_at=timezone.now() - timedelta(days=2))
        self.run_job()
        self.assertEqual(self.reload(ticket).content_removed_by, ContactTicket.RETENTION)
        self.assertFalse(
            ContactTicketEntry.objects.using(ROUTING_ALIAS).filter(ticket=ticket).exists()
        )

    def test_the_period_runs_from_the_last_event(self):
        ticket = self.aged(months_ago(40))
        tickets.add_note(str(ticket.pk), TYPED, actor_id=str(self.admin.pk), operation_id=new_id())
        self.run_job()
        self.assertEqual(self.reload(ticket).message, MESSAGE)

    @override_settings(CYA_SUPPORT_SENDER=SUPPORT)
    def test_removal_leaves_none_of_the_content_and_is_recorded_with_the_system_as_actor(self):
        ticket = self.aged(months_ago(37), "SUPPORT")
        tickets.reply(
            str(ticket.pk),
            TYPED,
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            mailer=AcceptingMailer(),
        )
        ContactTicket.objects.using(ROUTING_ALIAS).filter(pk=ticket.pk).update(
            last_event_at=months_ago(37)
        )
        before = events(ticket)
        self.assertIn("removed=1", self.run_job())
        removed = self.reload(ticket)
        self.assertEqual(
            (removed.sender_name, removed.sender_email, removed.message),
            ("", "", ""),
        )
        self.assertEqual(removed.received_at, ticket.received_at)
        self.assertFalse(
            ContactTicketEntry.objects.using(ROUTING_ALIAS).filter(ticket=ticket).exists()
        )
        row = repr(ContactTicket.objects.using(ROUTING_ALIAS).values().get(pk=ticket.pk))
        for secret in (NAME, EMAIL, "First line", TYPED):
            self.assertNotIn(secret, row)
        after = events(ticket)
        self.assertEqual([e.pk for e in after[: len(before)]], [e.pk for e in before])
        (event,) = after[len(before) :]
        self.assertEqual(event.action, tickets.RETENTION_REMOVED)
        self.assertEqual(
            (event.actor_kind, event.actor_id, event.actor_label),
            (RoutingAuditEvent.OPERATOR, None, tickets.RETENTION_ACTOR_LABEL),
        )
        self.assertIsNone(event.agency_id)
        # A second run finds nothing more to do.
        self.assertIn("removed=0", self.run_job())
        self.assertEqual(len(events(ticket)), len(after))

    def test_dry_run_removes_nothing(self):
        ticket = self.aged(months_ago(37))
        self.assertIn("expired=1", self.run_job("--dry-run"))
        self.assertEqual(self.reload(ticket).message, MESSAGE)
        self.assertEqual(events(ticket, tickets.RETENTION_REMOVED), [])

    def test_months_before_clamps_to_the_end_of_the_month(self):
        instant = datetime(2027, 3, 31, 12, 0, tzinfo=UTC)
        self.assertEqual(
            tickets.months_before(instant, 1), datetime(2027, 2, 28, 12, 0, tzinfo=UTC)
        )
        self.assertEqual(
            tickets.months_before(instant, 36), datetime(2024, 3, 31, 12, 0, tzinfo=UTC)
        )
        self.assertEqual(
            tickets.months_before(instant, 13), datetime(2026, 2, 28, 12, 0, tzinfo=UTC)
        )
