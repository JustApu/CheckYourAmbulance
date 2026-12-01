"""Notification email through the Outgoing-mail relay (SPEC DEP-13, issue #224). No network."""

import smtplib
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from cya.notifications import delivery, relay, senders
from cya.notifications.commands import configure_mail_relay
from cya.notifications.models import NotificationDeliveryEvent
from cya.notifications.tests.support import NotificationCase
from cya.notifications.tests.test_mail_relay import KEY, SECRET, STUB, StubTransport, settings_for
from cya.notifications.tests.test_relay_transport import FakeSMTP


@override_settings(
    CYA_MAIL_RELAY_KEY=KEY, CYA_MAIL_RELAY_TRANSPORT=STUB, CYA_NOTIFICATION_SENDER=""
)
class RelayDeliveryTests(NotificationCase):
    def setUp(self):
        super().setUp()
        StubTransport.sent, StubTransport.fail = [], None
        self.source, _ = self.emit(user_ids=[str(self.crew.pk)])
        self.org_id = str(self.org.pk)

    def configure(self, **extra):
        configure_mail_relay(**settings_for(**extra), **self.context())

    def run_command(self):
        out = StringIO()
        call_command("deliver_notifications", stdout=out)
        return out.getvalue()

    def outcomes(self):
        return list(
            NotificationDeliveryEvent.objects.order_by("attempt_number").values_list(
                "outcome", "error_code"
            )
        )

    def test_email_goes_through_the_organizations_relay(self):
        self.configure()
        output = self.run_command()
        self.assertIn("sent=1", output)
        [sent] = StubTransport.sent
        self.assertEqual(sent["host"], "smtp-relay.example.test")
        self.assertEqual(sent["password"], SECRET)
        self.assertEqual(sent["to"], [self.crew.email])
        self.assertEqual(sent["subject"], senders.SUBJECT)
        self.assertIn("X-CYA-Reference", sent["headers"])
        self.assertEqual(self.outcomes(), [("SENT", None)])

    def test_ip_authentication_sends_without_a_password(self):
        self.configure(auth_mode="IP", username="", password="")
        self.run_command()
        self.assertEqual(StubTransport.sent[0]["password"], "")

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        CYA_MAIL_DEFAULT_FROM="notifications@example.test",
        DEFAULT_FROM_EMAIL="notifications@example.test",
    )
    def test_without_a_relay_email_uses_the_default_sender(self):
        from django.core import mail

        # Django resolves the host name for Message-ID; the network guard blocks that lookup.
        with mock.patch("django.core.mail.message.DNS_NAME", "cya.example.test"):
            output = self.run_command()
        self.assertIn("sent=1", output)
        self.assertEqual(StubTransport.sent, [])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.crew.email])
        self.assertEqual(mail.outbox[0].from_email, senders.settings.CYA_MAIL_DEFAULT_FROM)
        self.assertEqual(self.outcomes(), [("SENT", None)])

    @override_settings(CYA_MAIL_DEFAULT_FROM="")
    def test_unconfigured_default_sender_leaves_email_queued(self):
        dry_run = StringIO()
        call_command("deliver_notifications", "--dry-run", stdout=dry_run)
        self.assertIn("route=unconfigured pending_emails=1", dry_run.getvalue())
        self.assertIn("dry_run=1", dry_run.getvalue())
        self.assertEqual(self.outcomes(), [])

        output = self.run_command()
        self.assertIn("skipped=no_sender_configured", output)
        self.assertEqual(self.outcomes(), [])

    @override_settings(CYA_NOTIFICATION_SENDER="cya.testing.notifications.StubSender")
    def test_dry_run_does_not_instantiate_sender_override(self):
        output = StringIO()
        with mock.patch(
            "cya.notifications.management.commands.deliver_notifications.sender_for"
        ) as resolve_sender:
            call_command("deliver_notifications", "--dry-run", stdout=output)
        resolve_sender.assert_not_called()
        self.assertIn("route=override", output.getvalue())
        self.assertIn("dry_run=1", output.getvalue())

    def deliver_default_smtp_error(self, error):
        with (
            override_settings(
                CYA_MAIL_DEFAULT_FROM="notifications@example.test",
                DEFAULT_FROM_EMAIL="notifications@example.test",
            ),
            mock.patch("cya.notifications.senders.EmailMessage.send", side_effect=error),
        ):
            self.run_command()
        return self.outcomes()

    def test_default_smtp_4xx_refusal_is_retryable(self):
        error = smtplib.SMTPResponseException(451, b"try again later")
        [(outcome, code)] = self.deliver_default_smtp_error(error)
        self.assertEqual((outcome, code), ("RETRY", "TRANSIENT"))

    def test_default_smtp_5xx_refusal_is_permanent(self):
        error = smtplib.SMTPResponseException(550, b"no such user")
        [(outcome, code)] = self.deliver_default_smtp_error(error)
        self.assertEqual((outcome, code), ("GAVE_UP", "REJECTED"))

    def test_default_smtp_recipient_5xx_is_permanent(self):
        error = smtplib.SMTPRecipientsRefused({self.crew.email: (550, b"no such user")})
        [(outcome, code)] = self.deliver_default_smtp_error(error)
        self.assertEqual((outcome, code), ("GAVE_UP", "REJECTED"))

    def test_default_smtp_recipient_4xx_is_retryable(self):
        error = smtplib.SMTPRecipientsRefused({self.crew.email: (451, b"try again later")})
        [(outcome, code)] = self.deliver_default_smtp_error(error)
        self.assertEqual((outcome, code), ("RETRY", "TRANSIENT"))

    def test_default_smtp_connection_error_is_retryable(self):
        [(outcome, code)] = self.deliver_default_smtp_error(ConnectionRefusedError())
        self.assertEqual((outcome, code), ("RETRY", "TRANSIENT"))

    def test_the_organizations_relay_overrides_the_default_sender(self):
        self.configure()
        sender = senders.sender_for(self.org_id)
        self.assertIsInstance(sender, senders.RelaySender)

    def test_relay_failures_map_to_retry_or_give_up(self):
        self.configure()
        expected = {
            "CONNECT_FAILED": "TRANSIENT",
            "TIMEOUT": "TRANSIENT",
            "TLS_FAILED": "UNAVAILABLE",
            "AUTH_FAILED": "UNAVAILABLE",
            "KEY_MISSING": "UNAVAILABLE",
            "REJECTED": "REJECTED",
            "DEFERRED": "TRANSIENT",
            "UNKNOWN": "UNKNOWN",
        }
        relay_sender = senders.sender_for(self.org_id)
        for code, delivery_code in expected.items():
            StubTransport.fail = code
            with self.subTest(code=code), self.assertRaises(senders.SenderError) as caught:
                relay_sender.send(senders.OutgoingEmail("a@example.test", "s", "b", "r"))
            self.assertEqual(caught.exception.code, delivery_code)
        # A refused recipient is permanent: one attempt, given up.
        StubTransport.fail = "REJECTED"
        delivery.deliver_pending(self.org_id, relay_sender, now=timezone.now(), base_url="")
        self.assertEqual(self.outcomes(), [("GAVE_UP", "REJECTED")])

    def test_a_temporary_refusal_is_retried_not_given_up(self):
        # Codex review of PR #225: an SMTP 4xx reply must not give up on the first attempt.
        self.configure()
        StubTransport.fail = "DEFERRED"
        self.run_command()
        [(outcome, code)] = self.outcomes()
        self.assertEqual(code, "TRANSIENT")
        self.assertNotEqual(outcome, "GAVE_UP")

    @override_settings(CYA_MAIL_RELAY_KEY="")
    def test_a_missing_key_is_retried_not_dropped(self):
        with override_settings(CYA_MAIL_RELAY_KEY=KEY):
            self.configure()
        self.run_command()
        self.assertEqual(StubTransport.sent, [])
        [(outcome, code)] = self.outcomes()
        self.assertEqual(code, "UNAVAILABLE")
        self.assertNotEqual(outcome, "GAVE_UP")

    @override_settings(CYA_NOTIFICATION_SENDER="cya.testing.notifications.StubSender")
    def test_the_sender_setting_still_overrides_the_relay(self):
        self.configure()
        self.assertNotIsInstance(senders.sender_for(self.org_id), senders.RelaySender)


@override_settings(
    CYA_MAIL_RELAY_KEY=KEY,
    CYA_MAIL_RELAY_TRANSPORT="cya.notifications.relay.SmtpTransport",
    CYA_NOTIFICATION_SENDER="",
)
class SmtpReplyDeliveryTests(NotificationCase):
    """Codex review of PR #225: the SMTP reply code decides retry or give up, end to end."""

    def setUp(self):
        super().setUp()
        self.emit(user_ids=[str(self.crew.pk)])
        configure_mail_relay(**settings_for(), **self.context())

    def deliver(self, error):
        FakeSMTP.error, FakeSMTP.refused = error, {}
        with mock.patch.object(relay.smtplib, "SMTP", FakeSMTP):
            call_command("deliver_notifications", stdout=StringIO())
        return list(NotificationDeliveryEvent.objects.values_list("outcome", "error_code"))

    def test_a_4xx_refusal_is_retried(self):
        refused = smtplib.SMTPRecipientsRefused({self.crew.email: (451, b"try again later")})
        [(outcome, code)] = self.deliver(refused)
        self.assertEqual(code, "TRANSIENT")
        self.assertNotEqual(outcome, "GAVE_UP")

    def test_an_unrecognized_4xx_reply_is_retried(self):
        # Codex review of PR #225: a 4xx reply of any kind is retried.
        [(outcome, code)] = self.deliver(smtplib.SMTPResponseException(421, b"closing"))
        self.assertEqual(code, "TRANSIENT")
        self.assertNotEqual(outcome, "GAVE_UP")

    def test_an_unrecognized_5xx_reply_is_given_up(self):
        # Codex review of PR #225: a 5xx reply of any kind is permanent.
        self.assertEqual(
            self.deliver(smtplib.SMTPResponseException(502, b"not implemented")),
            [("GAVE_UP", "REJECTED")],
        )

    def test_a_5xx_refusal_is_given_up(self):
        refused = smtplib.SMTPRecipientsRefused({self.crew.email: (550, b"no such user")})
        self.assertEqual(self.deliver(refused), [("GAVE_UP", "REJECTED")])
