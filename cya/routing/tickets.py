"""Contact messages and their tickets (SPEC 12.1.0 TEN-16; issue #425). Routing database only.

The website's contact handler sends each contact-form message to the intake (store_message); it is
kept as a ticket that active system administrators work from the console. Every action runs in one
routing transaction under a lock on the acting administrator's row and the ticket's row, and
records a routing audit event (record_change) with the administrator as actor, the ticket as
target and no agency, so nothing is copied to any agency (TEN-9). An event never carries the
message, the sender's details or any typed text: only states, classifications, entry ids and, for
a retention change, the old and new periods.

Each console form carries an operation id, so a resubmitted form is an identical retry: it is
answered from its first event and changes nothing (a reply is not sent again). An entry's id is
derived from its operation id, so the retry's event is identical too.

Deleting (only a spam ticket with no reply sent) and the end of the retention period remove the
ticket's content: the message, the sender's details and every entry. What remains
is the id, the received instant, the state and classification, and the events.
"""

import calendar
import logging
import smtplib
import socket
import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from cya.routing.audit import OperationConflict, RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    CONTACT_EMAIL_MAX,
    CONTACT_NAME_MAX,
    CONTACT_RETENTION_MAX_MONTHS,
    CONTACT_SUBJECT_MAX,
    CONTACT_TEXT_MAX,
    ContactRetention,
    ContactTicket,
    ContactTicketEntry,
    RoutingAuditEvent,
    SystemAdministrator,
)
from cya.view_as.context import ViewAsRefused

logger = logging.getLogger(__name__)
TARGET_TYPE = "contact_ticket"
RETENTION_TARGET_TYPE = "contact_retention"
CLASSIFIED = "CONTACT_TICKET_CLASSIFIED"
REPLY_SENT = "CONTACT_TICKET_REPLY_SENT"
REPLY_RECEIVED = "CONTACT_TICKET_REPLY_RECEIVED_ADDED"
NOTE_ADDED = "CONTACT_TICKET_NOTE_ADDED"
CLOSED = "CONTACT_TICKET_CLOSED"
REOPENED = "CONTACT_TICKET_REOPENED"
DELETED = "CONTACT_TICKET_DELETED"
RETENTION_REMOVED = "CONTACT_TICKET_RETENTION_REMOVED"
RETENTION_CHANGED = "CONTACT_RETENTION_CHANGED"
# The retention job is the system acting on its own; it is recorded as this operator label.
RETENTION_ACTOR_LABEL = "contact-ticket-retention"
# Namespaces for ids derived from an operation id (an entry) or a ticket id (its retention end).
ENTRY_NAMESPACE = uuid.UUID("3c0d9f8e-6a1b-4e25-8f0b-04250c0de425")
RETENTION_NAMESPACE = uuid.UUID("9a4e5b7c-2d3f-4a61-b8c9-04251e7e4425")
# The fixed codes an administrator sees when a reply is not sent.
REPLY_NOT_ACCEPTED = "REPLY_NOT_ACCEPTED"
REPLY_SENDER_NOT_CONFIGURED = "REPLY_SENDER_NOT_CONFIGURED"
REPLY_OUTCOME_UNKNOWN = "REPLY_OUTCOME_UNKNOWN"
# A reply being sent this recently may still be in flight: the retention job leaves its ticket alone.
REPLY_IN_FLIGHT = timedelta(days=1)
# Failures that show the mail server did not take the reply: it refused the sender, a recipient or
# the message, or no session was ever established. Any other failure (a lost connection or a
# timeout while waiting for the server's answer) leaves the outcome unknown.
DEFINITE_NOT_SENT = (
    smtplib.SMTPRecipientsRefused,
    smtplib.SMTPSenderRefused,
    smtplib.SMTPDataError,
    smtplib.SMTPConnectError,
    smtplib.SMTPHeloError,
    smtplib.SMTPAuthenticationError,
    smtplib.SMTPNotSupportedError,
    ConnectionRefusedError,
    socket.gaierror,
)
RETENTION_KEYS = frozenset(key for key, _label in ContactRetention.KEYS)
CLASSIFICATIONS = frozenset(key for key, _label in ContactTicket.CLASSIFICATIONS)


INTAKE_FIELDS = frozenset({"message_id", "name", "email", "message"})
# The in-app contact form (SPEC 15.7.0, issue #539) also sends these, all together.
APP_FIELDS = frozenset(
    {
        "source",
        "agency_id",
        "agency_name",
        "user_id",
        "user_roles",
        "subject",
        "suggested_category",
    }
)
SUGGESTIONS = frozenset(key for key, _label in ContactTicket.SUGGESTIONS)
ROLE_CODES = frozenset(
    {"CREW", "EMT", "SUPERVISOR", "SUPPLY_OFFICER", "VEHICLE_OFFICER", "ADMINISTRATOR"}
)


class TicketRefused(ValueError):
    """A ticket action is not permitted; args[0] is a safe, fixed reason code."""


class IntakeRefused(ValueError):
    """An intake request is malformed; args[0] is a safe, fixed reason code."""


@dataclass(frozen=True)
class Stored:
    ticket_id: str
    created: bool


def _canonical_uuid(value):
    if not isinstance(value, str):
        return None
    try:
        canonical = str(uuid.UUID(value))
    except ValueError:
        return None
    return canonical if canonical == value else None


def _text(value, *, limit, required, code):
    """A plain-text value within its limit, encodable as UTF-8 (no lone surrogates), no NUL."""
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise IntakeRefused(code)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise IntakeRefused("invalid_encoding") from None
    if "\x00" in value or len(value) > limit or (required and not value.strip()):
        raise IntakeRefused(code)
    return value


def validate_message(payload):
    """The fields of one intake message, checked; raises IntakeRefused with a fixed code."""
    if not isinstance(payload, dict):
        raise IntakeRefused("invalid_body")
    # Only these fields are accepted. A website message has no category: senders do not choose
    # one, and administrators classify tickets (owner, 2026-12-05). An in-app message (SPEC
    # 15.7.0) adds a suggested category, which is a hint and never the classification.
    keys = set(payload)
    if keys & APP_FIELDS:
        if keys != INTAKE_FIELDS | APP_FIELDS or payload.get("source") != "app":
            raise IntakeRefused("unexpected_field")
    elif not keys <= INTAKE_FIELDS:
        raise IntakeRefused("unexpected_field")
    message_id = _canonical_uuid(payload.get("message_id"))
    if message_id is None:
        raise IntakeRefused("invalid_message_id")
    name = _text(payload.get("name"), limit=CONTACT_NAME_MAX, required=True, code="invalid_name")
    email = _text(
        payload.get("email"), limit=CONTACT_EMAIL_MAX, required=True, code="invalid_email"
    ).strip()
    try:
        validate_email(email)
    except ValidationError:
        raise IntakeRefused("invalid_email") from None
    message = _text(
        payload.get("message"), limit=CONTACT_TEXT_MAX, required=True, code="invalid_message"
    )
    fields = {
        "message_id": message_id,
        "sender_name": name.strip(),
        "sender_email": email,
        "message": message,
    }
    if "source" in payload:
        fields.update(_app_fields(payload))
    return fields


def _app_fields(payload):
    """The in-app form's fields, checked (SPEC 15.7.0 TEN-16)."""
    agency_id = _canonical_uuid(payload.get("agency_id"))
    user_id = _canonical_uuid(payload.get("user_id"))
    if agency_id is None or user_id is None:
        raise IntakeRefused("invalid_sender")
    agency_name = _text(payload.get("agency_name"), limit=200, required=True, code="invalid_sender")
    roles = payload.get("user_roles")
    if (
        not isinstance(roles, list)
        or len(roles) > len(ROLE_CODES)
        or not all(isinstance(role, str) and role in ROLE_CODES for role in roles)
        or len(set(roles)) != len(roles)
    ):
        raise IntakeRefused("invalid_sender")
    subject = _text(
        payload.get("subject"), limit=CONTACT_SUBJECT_MAX, required=True, code="invalid_subject"
    )
    # The subject becomes an email Subject header, so it must be one line.
    if "\r" in subject or "\n" in subject:
        raise IntakeRefused("invalid_subject")
    suggestion = payload.get("suggested_category")
    if not isinstance(suggestion, str) or suggestion not in SUGGESTIONS:
        raise IntakeRefused("invalid_category")
    return {
        "source": ContactTicket.APP,
        "agency_id": agency_id,
        "agency_name": agency_name.strip(),
        "sender_user_id": user_id,
        "sender_roles": ",".join(sorted(roles)),
        "subject": subject.strip(),
        "suggested_category": suggestion,
    }


def store_message(fields, *, now=None):
    """Store one validated message as a new ticket; a repeated message id stores nothing new.

    Nothing about the request (address, headers) is stored. Returns Stored.
    """
    now = now or timezone.now()
    existing = (
        ContactTicket.objects.using(ROUTING_ALIAS)
        .filter(message_id=fields["message_id"])
        .values_list("pk", flat=True)
        .first()
    )
    if existing is not None:
        return Stored(str(existing), created=False)
    ticket = ContactTicket(received_at=now, last_event_at=now, **fields)
    try:
        with transaction.atomic(using=ROUTING_ALIAS):
            ticket.save(force_insert=True, using=ROUTING_ALIAS)
    except IntegrityError:
        # A concurrent delivery of the same message id stored it first.
        existing = (
            ContactTicket.objects.using(ROUTING_ALIAS)
            .filter(message_id=fields["message_id"])
            .values_list("pk", flat=True)
            .first()
        )
        if existing is None:
            raise
        return Stored(str(existing), created=False)
    return Stored(str(ticket.pk), created=True)


def first_line(message, limit=200):
    """The first line of a message, as the ticket list shows it."""
    lines = message.splitlines()
    line = lines[0] if lines else ""
    return line if len(line) <= limit else line[: limit - 1] + "…"


def reference(ticket_id):
    """The ticket's reference, as a reply's subject carries it."""
    return f"CYA-{ticket_id}"


def reply_subject(ticket_id):
    return f"Re: your message to CheckYour [{reference(ticket_id)}]"


def entry_id(operation_id):
    return str(uuid.uuid5(ENTRY_NAMESPACE, operation_id))


def _active_actor(actor_id):
    actor_id = _canonical_uuid(str(actor_id))
    if actor_id is None or (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .select_for_update()
        .filter(pk=actor_id, active=True)
        .first()
        is None
    ):
        raise TicketRefused("system_admin_actor_inactive")
    return actor_id


def _locked_ticket(ticket_id):
    ticket_id = _canonical_uuid(ticket_id)
    ticket = (
        ContactTicket.objects.using(ROUTING_ALIAS).select_for_update().filter(pk=ticket_id).first()
        if ticket_id
        else None
    )
    if ticket is None:
        raise TicketRefused("ticket_not_found")
    return ticket


def _record(*, operation_id, actor, action, target, prior, new, apply=None):
    try:
        return record_change(
            operation_id=operation_id,
            actor=actor,
            action=action,
            target=target,
            prior=prior,
            new=new,
            apply=apply,
        )
    except OperationConflict:
        raise TicketRefused("operation_id_conflict") from None


def _replayed(*, operation_id, actor, action, target, prior, new):
    """True, after checking that it is an identical retry, when the operation id already has its
    event (OperationConflict, as TicketRefused, for a different request)."""
    if not (
        RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(operation_id=operation_id).exists()
    ):
        return False
    _record(
        operation_id=operation_id, actor=actor, action=action, target=target, prior=prior, new=new
    )
    return True


def _same_entry(operation_id, text):
    """A replay check: the operation's entry holds exactly this text. A different text under the
    same operation id is a different request (operation_id_conflict); so is a replay whose entry
    has since been removed with the ticket's content."""

    def matches(_ticket):
        body = (
            ContactTicketEntry.objects.using(ROUTING_ALIAS)
            .filter(pk=entry_id(operation_id))
            .values_list("body", flat=True)
            .first()
        )
        if body != text:
            raise TicketRefused("operation_id_conflict")

    return matches


def _ticket_action(
    ticket_id, *, actor_id, operation_id, action, new, check, change, replay_check=None
):
    """Run one console action on one ticket in one routing transaction.

    check(ticket) raises TicketRefused when the action is not permitted now; change(ticket, now)
    makes the change. A repeated operation id is answered from its first event without checking
    or changing anything (an identical retry), or refused (a different request).
    """
    with transaction.atomic(using=ROUTING_ALIAS):
        actor_id = _active_actor(actor_id)
        ticket = _locked_ticket(ticket_id)
        actor = RoutingActor.system_admin(actor_id)
        target = (TARGET_TYPE, str(ticket.pk))
        prior = _snapshot(ticket)
        if _replayed(
            operation_id=operation_id,
            actor=actor,
            action=action,
            target=target,
            prior=prior,
            new=new,
        ):
            if replay_check is not None:
                replay_check(ticket)
            return ticket
        if ticket.content_removed_at is not None:
            raise TicketRefused("ticket_content_removed")
        check(ticket)
        now = timezone.now()

        def apply():
            change(ticket, now)
            ticket.last_event_at = now
            ticket.save(using=ROUTING_ALIAS)

        _record(
            operation_id=operation_id,
            actor=actor,
            action=action,
            target=target,
            prior=prior,
            new=new,
            apply=apply,
        )
    return ticket


def _snapshot(ticket):
    """What an event may say about a ticket: never its message, sender or any typed text."""
    return {"state": ticket.state, "classification": ticket.classification}


def _opened(ticket):
    if ticket.state == ContactTicket.NEW:
        ticket.state = ContactTicket.OPEN


def _entry(ticket, kind, body, actor_id, operation_id, now, *, id=None):
    ContactTicketEntry(
        id=id or entry_id(operation_id),
        ticket=ticket,
        kind=kind,
        body=body,
        administrator_id=actor_id,
        created_at=now,
    ).save(force_insert=True, using=ROUTING_ALIAS)


def _typed(text, code):
    if not isinstance(text, str):
        raise TicketRefused(code)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise TicketRefused(code) from None
    if "\x00" in text or not text.strip() or len(text) > CONTACT_TEXT_MAX:
        raise TicketRefused(code)
    return text


def _no_check(_ticket):
    return None


def _operation(operation_id):
    operation_id = _canonical_uuid(operation_id)
    if operation_id is None:
        raise TicketRefused("invalid_operation")
    return operation_id


def classify(ticket_id, classification, *, actor_id, operation_id):
    operation_id = _operation(operation_id)
    if classification not in CLASSIFICATIONS:
        raise TicketRefused("invalid_classification")

    def change(ticket, _now):
        ticket.classification = classification
        _opened(ticket)

    return _ticket_action(
        ticket_id,
        actor_id=actor_id,
        operation_id=operation_id,
        action=CLASSIFIED,
        new={"classification": classification},
        check=_no_check,
        change=change,
    )


def _not_closed(ticket):
    if ticket.state == ContactTicket.CLOSED:
        raise TicketRefused("ticket_closed")


def add_note(ticket_id, text, *, actor_id, operation_id):
    operation_id = _operation(operation_id)
    text = _typed(text, "invalid_text")

    def change(ticket, now):
        _entry(ticket, ContactTicketEntry.NOTE, text, actor_id, operation_id, now)
        _opened(ticket)

    return _ticket_action(
        ticket_id,
        actor_id=actor_id,
        operation_id=operation_id,
        action=NOTE_ADDED,
        new={"entry_id": entry_id(operation_id)},
        check=_no_check,
        change=change,
        replay_check=_same_entry(operation_id, text),
    )


def add_reply_received(ticket_id, text, *, actor_id, operation_id):
    """A reply the sender sent to the team inbox, pasted by an administrator (received by email,
    entered by that administrator). A new or answered ticket becomes open."""
    operation_id = _operation(operation_id)
    text = _typed(text, "invalid_text")

    def change(ticket, now):
        _entry(ticket, ContactTicketEntry.REPLY_RECEIVED, text, actor_id, operation_id, now)
        ticket.state = ContactTicket.OPEN

    return _ticket_action(
        ticket_id,
        actor_id=actor_id,
        operation_id=operation_id,
        action=REPLY_RECEIVED,
        new={"entry_id": entry_id(operation_id), "state": ContactTicket.OPEN},
        check=_not_closed,
        change=change,
        replay_check=_same_entry(operation_id, text),
    )


def close(ticket_id, *, actor_id, operation_id):
    operation_id = _operation(operation_id)

    def check(ticket):
        if ticket.state == ContactTicket.CLOSED:
            raise TicketRefused("ticket_closed")

    def change(ticket, _now):
        ticket.state = ContactTicket.CLOSED

    return _ticket_action(
        ticket_id,
        actor_id=actor_id,
        operation_id=operation_id,
        action=CLOSED,
        new={"state": ContactTicket.CLOSED},
        check=check,
        change=change,
    )


def reopen(ticket_id, *, actor_id, operation_id):
    operation_id = _operation(operation_id)

    def check(ticket):
        if ticket.state != ContactTicket.CLOSED:
            raise TicketRefused("ticket_not_closed")

    def change(ticket, _now):
        ticket.state = ContactTicket.OPEN

    return _ticket_action(
        ticket_id,
        actor_id=actor_id,
        operation_id=operation_id,
        action=REOPENED,
        new={"state": ContactTicket.OPEN},
        check=check,
        change=change,
    )


def _reply_was_sent(ticket):
    """A reply was sent, or may have been (one being sent, or whose outcome is unknown)."""
    return (
        ContactTicketEntry.objects.using(ROUTING_ALIAS)
        .filter(
            ticket=ticket,
            kind__in=[ContactTicketEntry.REPLY_SENT, ContactTicketEntry.REPLY_PENDING],
        )
        .exists()
    )


def pending_entry_id(operation_id):
    return str(uuid.uuid5(ENTRY_NAMESPACE, f"pending:{operation_id}"))


def _remove_content(ticket, how, now):
    """Empty the message and the sender's details, and delete every entry."""
    ContactTicketEntry.objects.using(ROUTING_ALIAS).filter(ticket=ticket).delete()
    ticket.sender_name = ""
    ticket.sender_email = ""
    ticket.message = ""
    ticket.agency_id = ""
    ticket.agency_name = ""
    ticket.sender_user_id = ""
    ticket.sender_roles = ""
    ticket.subject = ""
    ticket.source = ""
    ticket.suggested_category = ""
    ticket.content_removed_at = now
    ticket.content_removed_by = how


def delete(ticket_id, *, actor_id, operation_id):
    """Only a ticket classified spam, and only while no reply has been sent on it."""
    operation_id = _operation(operation_id)

    def check(ticket):
        if ticket.classification != ContactTicket.SPAM:
            raise TicketRefused("ticket_not_spam")
        if _reply_was_sent(ticket):
            raise TicketRefused("ticket_reply_sent")

    return _ticket_action(
        ticket_id,
        actor_id=actor_id,
        operation_id=operation_id,
        action=DELETED,
        new={"content_removed": ContactTicket.DELETED},
        check=check,
        change=lambda ticket, now: _remove_content(ticket, ContactTicket.DELETED, now),
    )


class ReplyNotAccepted(RuntimeError):
    """The mail backend reported that it did not send the reply."""


class Mailer:
    """The app host's outgoing mail (DEP-13): Django's configured email backend, which production
    points at the local sending-only MTA. send() returns only when the server accepted the
    message; any refusal or failure raises."""

    def send(self, *, to, subject, body, from_email):
        from django.core.mail import EmailMessage

        from cya.view_as.context import guard_effect

        guard_effect("SMTP_SEND")
        sent = EmailMessage(subject=subject, body=body, from_email=from_email, to=[to]).send(
            fail_silently=False
        )
        if sent != 1:
            raise ReplyNotAccepted("the mail server did not accept the reply")


def reply(ticket_id, text, *, actor_id, operation_id, mailer=None):
    """Send a reply to the sender from the support sender address, then record it as sent.

    Three steps, so that no retry can send a second copy and no lock is held while the mail
    server is talking:
    1. Under the administrator's and the ticket's locks, check the request and commit a
       REPLY_PENDING entry for this operation id.
    2. Hand the mail to the server, holding no lock. If the server definitely did not take it
       (DEFINITE_NOT_SENT), the pending entry is removed, nothing is recorded as sent, and
       TicketRefused carries REPLY_NOT_ACCEPTED. If the outcome is unknown (a lost connection or a
       timeout while waiting for its answer), the pending entry stays and TicketRefused carries
       REPLY_OUTCOME_UNKNOWN.
    3. Under the ticket's lock, replace the pending entry with the REPLY_SENT entry and record the
       event.
    A retried form (same operation id and text) is answered from its event once step 3 has
    committed. If a pending entry is still there (the send's outcome is unknown, or step 3 failed),
    it is refused with REPLY_OUTCOME_UNKNOWN and nothing is sent. The same operation id with other
    text is refused as operation_id_conflict.
    """
    operation_id = _operation(operation_id)
    text = _typed(text, "invalid_text")
    sender = settings.CYA_SUPPORT_SENDER
    mailer = mailer or Mailer()
    new = {"entry_id": entry_id(operation_id), "state": ContactTicket.ANSWERED}
    pending_id = pending_entry_id(operation_id)
    with transaction.atomic(using=ROUTING_ALIAS):
        actor_id = _active_actor(actor_id)
        ticket = _locked_ticket(ticket_id)
        target = (TARGET_TYPE, str(ticket.pk))
        if _replayed(
            operation_id=operation_id,
            actor=RoutingActor.system_admin(actor_id),
            action=REPLY_SENT,
            target=target,
            prior=_snapshot(ticket),
            new=new,
        ):
            _same_entry(operation_id, text)(ticket)
            return ticket
        pending_text = (
            ContactTicketEntry.objects.using(ROUTING_ALIAS)
            .filter(pk=pending_id)
            .values_list("body", flat=True)
            .first()
        )
        if pending_text is not None:
            if pending_text != text:
                raise TicketRefused("operation_id_conflict")
            raise TicketRefused(REPLY_OUTCOME_UNKNOWN)
        if ticket.content_removed_at is not None:
            raise TicketRefused("ticket_content_removed")
        _not_closed(ticket)
        if not sender:
            raise TicketRefused(REPLY_SENDER_NOT_CONFIGURED)
        _entry(
            ticket,
            ContactTicketEntry.REPLY_PENDING,
            text,
            actor_id,
            operation_id,
            timezone.now(),
            id=pending_id,
        )
        to = ticket.sender_email
    try:
        mailer.send(to=to, subject=reply_subject(target[1]), body=text, from_email=sender)
    except ViewAsRefused:
        _forget_pending(pending_id)  # refused before any mail was handed over
        raise
    except (*DEFINITE_NOT_SENT, ReplyNotAccepted) as error:
        _forget_pending(pending_id)
        # Only the failure's type is logged: no address or server reply is kept or shown.
        logger.warning("contact ticket reply not accepted (%s)", type(error).__name__)
        raise TicketRefused(REPLY_NOT_ACCEPTED) from None
    except Exception as error:
        # The server may have taken it: keep the pending entry, so no retry sends it again.
        logger.warning("contact ticket reply outcome unknown (%s)", type(error).__name__)
        raise TicketRefused(REPLY_OUTCOME_UNKNOWN) from None
    with transaction.atomic(using=ROUTING_ALIAS):
        ticket = _locked_ticket(target[1])
        pending = (
            ContactTicketEntry.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=pending_id, ticket=ticket, kind=ContactTicketEntry.REPLY_PENDING)
            .first()
        )
        if pending is None:
            raise TicketRefused(REPLY_OUTCOME_UNKNOWN)
        prior = _snapshot(ticket)
        now = timezone.now()

        def apply():
            pending.delete(using=ROUTING_ALIAS)
            _entry(ticket, ContactTicketEntry.REPLY_SENT, text, actor_id, operation_id, now)
            ticket.state = ContactTicket.ANSWERED
            ticket.last_event_at = now
            ticket.save(using=ROUTING_ALIAS)

        # The administrator was active when the send was checked (step 1); the record says who
        # sent it even if they were deactivated during the send.
        _record(
            operation_id=operation_id,
            actor=RoutingActor.system_admin(actor_id),
            action=REPLY_SENT,
            target=target,
            prior=prior,
            new=new,
            apply=apply,
        )
    return ticket


def _forget_pending(pending_id):
    """Remove a pending entry after a send that was not accepted (nothing was sent)."""
    with transaction.atomic(using=ROUTING_ALIAS):
        ContactTicketEntry.objects.using(ROUTING_ALIAS).filter(
            pk=pending_id, kind=ContactTicketEntry.REPLY_PENDING
        ).delete()


def _change_retention(row, months, *, actor_id, operation_id):
    """Record and apply one period's change; the caller holds the row's lock."""
    classification, old = row.pk, row.months

    def apply():
        row.months = months
        row.save(using=ROUTING_ALIAS)

    # The retention row's key is not a UUID, so the event's target is a fixed id per key.
    _record(
        operation_id=operation_id,
        actor=RoutingActor.system_admin(actor_id),
        action=RETENTION_CHANGED,
        target=(RETENTION_TARGET_TYPE, retention_target_id(classification)),
        prior={"classification": classification, "months": old},
        new={"classification": classification, "months": months},
        apply=apply,
    )


def retention_operation_id(operation_id, classification):
    """One Save's operation id for one period (#470): a retry derives the same ids."""
    return str(uuid.uuid5(RETENTION_NAMESPACE, f"save:{operation_id}:{classification}"))


def set_retentions(changes, *, actor_id, operation_id, expected=None):
    """Change several retention periods with one Save (#470): changes is {classification: months}.

    Every value is checked before anything is written and all are applied in one routing
    transaction, so a refusal changes nothing. Each change is its own RETENTION_CHANGED event with
    the old and new periods, under an id derived from the form's operation id, so a retry of the
    same Save records nothing twice. A period already at its new value is left alone and records
    nothing. Returns the classifications changed, in key order.

    expected is {classification: months} as the form showed them. Under the row locks, a period
    whose current value is no longer the one shown was changed by someone else since, so the
    Save is refused (retention_changed, with those classifications as args[1]) rather than
    overwrite it. A retry of a Save already applied is a replay and is not compared.
    """
    operation_id = _operation(operation_id)
    for classification, months in changes.items():
        if classification not in RETENTION_KEYS:
            raise TicketRefused("invalid_classification")
        if not isinstance(months, int) or not 1 <= months <= CONTACT_RETENTION_MAX_MONTHS:
            raise TicketRefused("invalid_retention_period")
    changed = []
    with transaction.atomic(using=ROUTING_ALIAS):
        actor_id = _active_actor(actor_id)
        rows = {
            row.pk: row
            for row in ContactRetention.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk__in=list(changes))
            .order_by("pk")
        }
        stale = []
        for classification in sorted(changes):
            row = rows.get(classification)
            if row is None:
                raise TicketRefused("retention_not_found")
            row_operation_id = retention_operation_id(operation_id, classification)
            replay = (
                RoutingAuditEvent.objects.using(ROUTING_ALIAS)
                .filter(operation_id=row_operation_id)
                .exists()
            )
            if not replay and expected is not None and row.months != expected.get(classification):
                stale.append(classification)
                continue
            if row.months == changes[classification]:
                continue
            _change_retention(
                row,
                changes[classification],
                actor_id=actor_id,
                operation_id=row_operation_id,
            )
            changed.append(classification)
        if stale:
            # Raised inside the transaction, so the rows already changed above roll back.
            raise TicketRefused("retention_changed", stale)
    return changed


def retention_target_id(classification):
    return str(uuid.uuid5(RETENTION_NAMESPACE, f"retention:{classification}"))


def retention_periods():
    """{classification or DEFAULT: months} for every retention row."""
    return dict(
        ContactRetention.objects.using(ROUTING_ALIAS).values_list("classification", "months")
    )


def months_before(instant, months):
    """The instant `months` calendar months earlier (the day clamped to the month's last)."""
    total = instant.year * 12 + (instant.month - 1) - months
    year, month = divmod(total, 12)
    month += 1
    day = min(instant.day, calendar.monthrange(year, month)[1])
    return instant.replace(year=year, month=month, day=day)


def _period(periods, classification):
    months = periods.get(classification or ContactRetention.DEFAULT)
    return periods.get(ContactRetention.DEFAULT) if months is None else months


def _past_retention(last_event_at, months, now):
    if months is None:
        return False  # no period configured: keep the content (fail safe, nothing removed)
    return last_event_at <= months_before(now, months)


def expired_tickets(*, now=None):
    """The ids of tickets with content whose classification's period (or the default) has passed
    since their last event, oldest first. Only ids and the fields the check needs are read;
    remove_expired checks each again under its lock."""
    now = now or timezone.now()
    periods = retention_periods()
    if not periods:
        return []
    # The shortest period bounds the candidates; each is then checked against its own period.
    cutoff = months_before(now, min(periods.values()))
    candidates = (
        ContactTicket.objects.using(ROUTING_ALIAS)
        .filter(content_removed_at__isnull=True, last_event_at__lte=cutoff)
        .exclude(Exists(_reply_in_flight(now).filter(ticket=OuterRef("pk"))))
        .order_by("last_event_at", "id")
        .values_list("pk", "classification", "last_event_at")
    )
    return [
        pk
        for pk, classification, last_event_at in candidates.iterator(chunk_size=500)
        if _past_retention(last_event_at, _period(periods, classification), now)
    ]


def _reply_in_flight(now):
    """Pending replies recent enough that their send may still be under way."""
    return ContactTicketEntry.objects.using(ROUTING_ALIAS).filter(
        kind=ContactTicketEntry.REPLY_PENDING, created_at__gt=now - REPLY_IN_FLIGHT
    )


def _locked_period(classification):
    """The ticket's period, read under a lock on its retention rows, so that a concurrent change
    (set_retentions locks the same row) is either already in force or waits for the removal."""
    keys = {ContactRetention.DEFAULT, classification or ContactRetention.DEFAULT}
    periods = dict(
        ContactRetention.objects.using(ROUTING_ALIAS)
        .select_for_update()
        .filter(pk__in=keys)
        .order_by("pk")
        .values_list("classification", "months")
    )
    return _period(periods, classification)


def remove_expired(*, now=None, dry_run=False):
    """Remove the content of every ticket past its retention period, recording each removal with
    the system as actor. Returns the number removed (or that would be, with dry_run)."""
    now = now or timezone.now()
    ticket_ids = expired_tickets(now=now)
    if dry_run:
        return len(ticket_ids)
    removed = 0
    actor = RoutingActor.operator(RETENTION_ACTOR_LABEL)
    for ticket_id in ticket_ids:
        with transaction.atomic(using=ROUTING_ALIAS):
            ticket = (
                ContactTicket.objects.using(ROUTING_ALIAS)
                .select_for_update()
                .filter(pk=ticket_id)
                .first()
            )
            # Read again under the locks: an action since the scan restarts the period, and a
            # changed period applies at once.
            if (
                ticket is None
                or ticket.content_removed_at is not None
                or not _past_retention(
                    ticket.last_event_at, _locked_period(ticket.classification), now
                )
                or _reply_in_flight(now).filter(ticket=ticket).exists()
            ):
                continue
            prior = _snapshot(ticket)

            def apply(ticket=ticket):
                _remove_content(ticket, ContactTicket.RETENTION, now)
                ticket.last_event_at = now
                ticket.save(using=ROUTING_ALIAS)

            recorded = record_change(
                operation_id=str(uuid.uuid5(RETENTION_NAMESPACE, f"removed:{ticket.pk}")),
                actor=actor,
                action=RETENTION_REMOVED,
                target=(TARGET_TYPE, str(ticket.pk)),
                prior=prior,
                new={"content_removed": ContactTicket.RETENTION},
                apply=apply,
            )
            removed += 0 if recorded.replayed else 1
    return removed
