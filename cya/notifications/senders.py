"""Email transport boundary: an injected sender, a safe message, fixed error codes (AC-28, NOT-4).

Delivery code never imports a mail library. A sender is any object with send(message); it raises
SenderError(code) for a failure it understands, and any other exception is recorded as UNKNOWN so
no exception text, address or provider detail reaches the database. The message carries a fixed
subject and a deep link, never payload text: patient data cannot leak through an email body.

RelaySender sends through the organization's Outgoing-mail relay (SPEC DEP-13; issue #224).
SmtpSender sends through Django's configured email backend, which production points to the local
sending-only MTA. The CYA_NOTIFICATION_SENDER override remains available for tests and deployments.
SMTP has no idempotency key, so a message handed to the server whose attempt row was never written
can be sent again (at-least-once); see docs/notifications.md.
"""

import smtplib
import ssl
from dataclasses import dataclass

from django.conf import settings
from django.core.mail import EmailMessage
from django.utils.module_loading import import_string

from cya.notifications.models import ERROR_CODES

SUBJECT = "Check Your Ambulance: you have a new notification"
PERMANENT_CODES = frozenset({"REJECTED", "INVALID_ADDRESS"})


class SenderError(Exception):
    """A transport failure with a code from the fixed set; the message is never stored."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code if code in ERROR_CODES else "UNKNOWN"


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    subject: str
    body: str
    reference: str  # the outbox id, so a transport that supports it can deduplicate


def render(outbox, to, base_url):
    link = f"{base_url.rstrip('/')}{outbox.deep_link}" if base_url else outbox.deep_link
    body = (
        "There is an update waiting for you in Check Your Ambulance.\n\n"
        f"Open it here: {link}\n\n"
        "Sign in to see the details. This message contains no inspection or patient information."
    )
    return OutgoingEmail(to=to, subject=SUBJECT, body=body, reference=str(outbox.pk))


class SmtpSender:
    """Django email backend adapter; at-least-once, with no transport idempotency claim."""

    def send(self, message):
        from cya.view_as.context import guard_effect

        guard_effect("SMTP_SEND")
        mail = EmailMessage(
            subject=message.subject,
            body=message.body,
            to=[message.to],
            headers={"X-CYA-Reference": message.reference},
        )
        try:
            if mail.send(fail_silently=False) != 1:
                raise SenderError("REJECTED")
        except SenderError:
            raise
        except Exception as error:
            raise SenderError(_smtp_error_code(error)) from error


def _smtp_error_code(error):
    """Map standard SMTP replies to permanent/retryable delivery outcomes."""
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        codes = [reply[0] for reply in error.recipients.values()]
        if codes and all(isinstance(code, int) and 400 <= code < 500 for code in codes):
            return "TRANSIENT"
        return "REJECTED"
    if isinstance(error, smtplib.SMTPResponseException):
        code = error.smtp_code
        if 400 <= code < 500:
            return "TRANSIENT"
        if 500 <= code < 600:
            return "REJECTED"
    if isinstance(error, ssl.SSLError):
        return "UNAVAILABLE"
    if isinstance(error, (OSError, smtplib.SMTPServerDisconnected)):
        return "TRANSIENT"
    return "UNAVAILABLE"


# Relay outcomes (relay.SEND_CODES) as delivery error codes: a 5xx refusal is permanent; a 4xx
# refusal (DEFERRED), connection and timeout problems are transient; TLS, authentication and a missing key need the
# operator, and are retried until fixed or the attempts run out.
RELAY_CODES = {
    "REJECTED": "REJECTED",
    "DEFERRED": "TRANSIENT",
    "CONNECT_FAILED": "TRANSIENT",
    "TIMEOUT": "TRANSIENT",
    "TLS_FAILED": "UNAVAILABLE",
    "AUTH_FAILED": "UNAVAILABLE",
    "KEY_MISSING": "UNAVAILABLE",
}


class RelaySender:
    """Send through one organization's Outgoing-mail relay (DEP-13), one recipient per message."""

    def __init__(self, relay):
        self.relay = relay

    def send(self, message):
        from cya.view_as.context import guard_effect

        guard_effect("SMTP_SEND")
        from cya.notifications import relay as relay_rules

        try:
            password = relay_rules.decrypt_password(self.relay.password_ciphertext)
            relay_rules.transport().send(
                self.relay,
                password,
                [message.to],
                message.subject,
                message.body,
                headers={"X-CYA-Reference": message.reference},
            )
        except relay_rules.SendFailure as failure:
            raise SenderError(RELAY_CODES.get(failure.code, "UNKNOWN")) from None


def sender_for(organization_id):
    """The override, else the organization's relay, else a configured app-host default MTA."""
    override = configured_sender()
    if override is not None:
        return override
    from cya.notifications.models import MailRelay

    relay = MailRelay.objects.filter(organization_id=organization_id).first()
    if relay is not None:
        return RelaySender(relay)
    return SmtpSender() if settings.CYA_MAIL_DEFAULT_FROM else None


def configured_sender():
    """The sender named by CYA_NOTIFICATION_SENDER (a dotted path to a factory), else None."""
    path = getattr(settings, "CYA_NOTIFICATION_SENDER", "")
    return import_string(path)() if path else None
