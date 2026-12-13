"""Deliver an in-app contact message (SPEC 15.7.0 TEN-16, issue #539).

The page's request uses the agency database only. The message reaches the routing database
through the contact intake, which this module calls over HTTPS with the intake key: a request of
its own, so no request touches both databases (TEN-4). Like the website's handler, the app also
emails the message to the team inbox, and that email goes even when the intake refuses or cannot
be reached. After the intake stores a new message, the sender gets one received email.

Nothing here logs the message, the subject or the sender's details: only fixed outcome codes.
"""

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass

from django.conf import settings
from django.core.mail import EmailMessage

from cya.contact.categories import LABELS
from cya.view_as.context import guard_effect

logger = logging.getLogger(__name__)

INTAKE_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class Outcome:
    """What happened: the intake's answer (reference and created when stored) and the emails."""

    stored: bool
    created: bool
    reference: str
    team_email_sent: bool
    received_email_sent: bool


def intake_payload(message):
    """The intake's JSON body for one in-app message (cya.routing.tickets.validate_message)."""
    return {
        "message_id": message.message_id,
        "name": message.sender_name,
        "email": message.sender_email,
        "message": message.text,
        "source": "app",
        "agency_id": message.agency_id,
        "agency_name": message.agency_name,
        "user_id": message.user_id,
        "user_roles": sorted(message.roles),
        "subject": message.subject,
        "suggested_category": message.category,
    }


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the request carries the intake key and the message."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises HTTPError for the 3xx answer


def _open(request, timeout):
    return urllib.request.build_opener(_RefuseRedirects).open(request, timeout=timeout)


def post_to_intake(message, *, opener=None):
    """(stored, created, reference). Any refusal or failure is (False, False, "")."""
    url, key = settings.CYA_CONTACT_INTAKE_URL, settings.CYA_CONTACT_INTAKE_KEY
    if not url or not key:
        logger.warning("contact intake not configured")
        return False, False, ""
    request = urllib.request.Request(
        url,
        data=json.dumps(intake_payload(message)).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    opener = opener or _open  # looked up per call, so tests can stub it
    try:
        with opener(request, timeout=INTAKE_TIMEOUT_SECONDS) as response:
            answer = json.loads(response.read(4096).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        logger.warning("contact intake refused (%s)", exc.code)
        return False, False, ""
    except (OSError, ValueError) as exc:
        logger.warning("contact intake unreachable (%s)", type(exc).__name__)
        return False, False, ""
    if not isinstance(answer, dict) or answer.get("status") != "accepted":
        logger.warning("contact intake gave an unexpected answer")
        return False, False, ""
    reference = answer.get("reference")
    created = answer.get("created")
    if not isinstance(reference, str) or not isinstance(created, bool):
        logger.warning("contact intake gave an unexpected answer")
        return False, False, ""
    return True, created, reference


def _send(*, to, subject, body):
    guard_effect("SMTP_SEND")
    sent = EmailMessage(
        subject=subject, body=body, from_email=settings.CYA_SUPPORT_SENDER or None, to=[to]
    ).send(fail_silently=False)
    return sent == 1


def team_email_body(message, reference):
    roles = ", ".join(sorted(message.roles)) or "none"
    lines = [
        "A message was sent from the CheckYour app's contact form.",
        "",
        f"Ticket: {reference or 'not stored (the intake did not accept it)'}",
        f"From: {message.sender_name} <{message.sender_email}>",
        f"Agency: {message.agency_name} ({message.agency_id})",
        f"User id: {message.user_id}",
        f"Roles: {roles}",
        f"Suggested category: {LABELS[message.category]} (a hint, not a classification)",
        f"Subject: {message.subject}",
        "",
        message.text,
    ]
    return "\n".join(lines)


def send_team_email(message, reference):
    inbox = settings.CYA_CONTACT_TEAM_INBOX
    if not inbox:
        logger.warning("contact team inbox not configured")
        return False
    try:
        return _send(
            to=inbox,
            subject=f"[CheckYour app] {LABELS[message.category]}: {message.subject}",
            body=team_email_body(message, reference),
        )
    except Exception as exc:  # noqa: BLE001 - mail failures must not lose the sender's message
        logger.warning("contact team email failed (%s)", type(exc).__name__)
        return False


def received_email_body(message, reference):
    return "\n".join(
        [
            f"Hello {message.sender_name},",
            "",
            "We received your message to CheckYour. Someone will reply to this address.",
            "",
            f"Reference: {reference}",
            f"Subject: {message.subject}",
            "",
            "This email does not repeat your message. Please do not reply with patient information.",
        ]
    )


def send_received_email(message, reference):
    try:
        return _send(
            to=message.sender_email,
            subject=f"We received your message ({reference})",
            body=received_email_body(message, reference),
        )
    except Exception as exc:  # noqa: BLE001 - the message is already stored
        logger.warning("contact received email failed (%s)", type(exc).__name__)
        return False


def deliver(message, *, opener=None):
    """Store through the intake, email the team, and email the sender once if newly stored.

    A repeated message id (a resubmitted form) is answered as stored but not created: no second
    team email and no second received email.
    """
    stored, created, reference = post_to_intake(message, opener=opener)
    team = send_team_email(message, reference) if created or not stored else False
    received = send_received_email(message, reference) if created else False
    return Outcome(stored, created, reference, team, received)
