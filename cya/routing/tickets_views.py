"""Contact messages and their tickets (SPEC 12.1.0 TEN-16; issue #425).

The intake (contact_intake) is not a system-administration page: the website's contact handler
posts each message to it as JSON over HTTPS with the shared intake key. It is CSRF-exempt, keyed
only, rate-limited, and works on the routing database only (cya.routing.middleware); it stores
nothing about the request itself.

The console pages run in the separate system-administrator mode: request.cya_system_admin is the
active administrator, checked on each request (cya.routing.admin_middleware). Every action is a
POST with CSRF and an operation id. No page or action is served during view-as access (TEN-15):
neither inside a view-as request nor while the administrator has a view-as access open. Stored
text is shown as plain, escaped text only.
"""

import hmac
import json
from datetime import UTC
from functools import wraps

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Q
from django.db.models.functions import Substr
from django.http import HttpResponseRedirect, JsonResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cya.accounts.fields import new_id
from cya.accounts.ratelimit import LIMITER, client_address
from cya.routing import tickets, troubleshoot
from cya.routing.admin_views import (
    _canonical_uuid,
    _log_failure,
    _message,
    _page,
    _unavailable,
)
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    CONTACT_RETENTION_MAX_MONTHS,
    CONTACT_TEXT_MAX,
    ContactRetention,
    ContactTicket,
    ContactTicketEntry,
    RoutingAuditEvent,
    SystemAdministrator,
    TroubleshootAccess,
)
from cya.view_as.context import current as current_view_as
from cya.view_as.context import refuse

HOME = "/system-admin/tickets/"
LIST_LIMIT = 200
# The list reads only the start of each message, enough for its first line.
LIST_MESSAGE_HEAD = 400
# The intake's request body limit: the largest valid message, JSON-escaped, fits well within it.
INTAKE_MAX_BODY_BYTES = 256 * 1024

ERRORS = {
    "invalid_operation": "The form expired. Try again.",
    "operation_id_conflict": "The form was already used for a different request. Try again.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "ticket_not_found": "That ticket was not found.",
    "ticket_content_removed": "That ticket's content has been removed. Nothing can be changed.",
    "ticket_closed": "That ticket is closed. Reopen it first.",
    "ticket_not_closed": "Only a closed ticket can be reopened.",
    "ticket_not_spam": "Only a ticket classified as spam can be deleted.",
    "ticket_reply_sent": "A reply has been sent on this ticket, so it cannot be deleted.",
    "invalid_classification": "Choose a classification.",
    "invalid_text": f"Enter text of at most {CONTACT_TEXT_MAX} characters.",
    "invalid_retention_period": (
        f"Enter a retention period of 1 to {CONTACT_RETENTION_MAX_MONTHS} months."
    ),
    "retention_not_found": "That retention period was not found.",
    "retention_changed": (
        "Another administrator changed a period you edited since this page was shown. Nothing was "
        "saved. That period now shows its current value: check it and save again."
    ),
    tickets.REPLY_NOT_ACCEPTED: (
        f"The reply was not sent: the mail server did not accept it ({tickets.REPLY_NOT_ACCEPTED})."
        " Nothing was recorded as sent."
    ),
    tickets.REPLY_OUTCOME_UNKNOWN: (
        "This reply may already have been sent: its outcome was not recorded"
        f" ({tickets.REPLY_OUTCOME_UNKNOWN}). Nothing was sent again. Check the team mailbox"
        " before replying again with a new form."
    ),
    tickets.REPLY_SENDER_NOT_CONFIGURED: (
        "The reply was not sent: no support sender address is configured"
        f" ({tickets.REPLY_SENDER_NOT_CONFIGURED}). Nothing was recorded as sent."
    ),
}
STATUS = {"ticket_not_found": 404, "invalid_operation": 400}
# On the retention form a period out of range or an unknown classification is a bad form, not a
# conflict (#470).
RETENTION_STATUS = {**STATUS, "invalid_retention_period": 400, "invalid_classification": 400}
RETENTION_PAGE = "/system-admin/tickets/retention/"
# The retention page's confirmations (#470): the redirect names one of these, never free text.
RETENTION_SAVED = {
    "saved": "Retention periods saved.",
    "unchanged": "Nothing was changed.",
}


# The intake ------------------------------------------------------------------------------------


def _intake_answer(status, code, **extra):
    response = JsonResponse({"status": code, **extra}, status=status)
    response["Cache-Control"] = "no-store"
    return response


def _key_matches(request):
    """The request carries the configured intake key (Authorization: Bearer), compared in
    constant time. With no key configured nothing matches."""
    expected = settings.CYA_CONTACT_INTAKE_KEY
    presented = request.META.get("HTTP_AUTHORIZATION", "")
    if not expected or not presented.startswith("Bearer "):
        return False
    return hmac.compare_digest(
        presented[len("Bearer ") :].encode("utf-8", "replace"), expected.encode("utf-8")
    )


@csrf_exempt
@never_cache
def contact_intake(request):
    """Store one contact-form message as a ticket (TEN-16). JSON body: message_id (a UUID the
    handler made), name, email and message, and no other field; the app's contact form (SPEC
    15.7.0) also sends source "app", agency_id, agency_name, user_id, user_roles, subject and
    suggested_category, and its answer adds the ticket's reference and whether it was new.

    Answers 200 {"status": "accepted"} both for a new message and for a repeated message id, which
    stores nothing new; 400 with a fixed code for a malformed message; 401 without the key (also
    when no key is configured, so the answer does not say whether one is); 405 for any method but
    POST; 413 for an oversized body; 429 over the rate limit; 503 when the routing database is
    unavailable.
    """
    if current_view_as() is not None:
        refuse("ROUTE_NOT_READABLE")
    allowed, retry_after = LIMITER.hit(
        ("contact-intake", client_address(request)),
        settings.CYA_CONTACT_INTAKE_RATE_LIMIT,
        settings.CYA_CONTACT_INTAKE_RATE_WINDOW_SECONDS,
    )
    if not allowed:
        response = _intake_answer(429, "rate_limited")
        response["Retry-After"] = str(retry_after)
        return response
    if request.method != "POST":
        response = _intake_answer(405, "method_not_allowed")
        response["Allow"] = "POST"
        return response
    if not _key_matches(request):
        return _intake_answer(401, "unauthorized")
    try:
        length = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return _intake_answer(400, "invalid_body")
    if length > INTAKE_MAX_BODY_BYTES:
        return _intake_answer(413, "too_large")
    if request.content_type != "application/json":
        return _intake_answer(400, "invalid_body")
    body = request.body
    if len(body) > INTAKE_MAX_BODY_BYTES:
        return _intake_answer(413, "too_large")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return _intake_answer(400, "invalid_encoding")
    try:
        payload = json.loads(text)
    except ValueError:
        return _intake_answer(400, "invalid_body")
    try:
        fields = tickets.validate_message(payload)
    except tickets.IntakeRefused as exc:
        return _intake_answer(400, exc.args[0])
    try:
        stored = tickets.store_message(fields)
    except DatabaseError as exc:
        _log_failure("contact intake unavailable", exc, new_id())
        return _intake_answer(503, "unavailable")
    if fields.get("source") == ContactTicket.APP:
        # The app sends its sender one received email, only for a newly stored message
        # (SPEC 15.7.0); the website's answer is unchanged.
        return _intake_answer(
            200, "accepted", reference=tickets.reference(stored.ticket_id), created=stored.created
        )
    return _intake_answer(200, "accepted")


# The console -----------------------------------------------------------------------------------


def console(view):
    """Refuse the page during view-as access (TEN-15, TEN-16), then run it."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if current_view_as() is not None:
            refuse("ROUTE_NOT_READABLE")
        administrator = request.cya_system_admin
        try:
            access = troubleshoot.current_access(str(administrator.pk))
        except DatabaseError as exc:
            correlation_id = new_id()
            _log_failure("contact tickets unavailable", exc, correlation_id)
            return _unavailable(request, correlation_id)
        if access is not None and access.scope_kind == TroubleshootAccess.VIEW_AS:
            return _message(
                request,
                "Contact tickets",
                ["Tickets are not available while you have view-as access open. End it first."],
                status=403,
            )
        return view(request, *args, **kwargs)

    return wrapped


def _utc(value):
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC") if value else ""


def _labels(choices):
    return dict(choices)


STATE_LABELS = _labels(ContactTicket.STATES)
CLASSIFICATION_LABELS = _labels(ContactTicket.CLASSIFICATIONS)
RETENTION_LABELS = _labels(ContactRetention.KEYS)
ENTRY_LABELS = _labels(ContactTicketEntry.KINDS)
# History rows name an event in words (#438). An action or outcome not listed here shows its
# recorded code, so a new kind of event is still visible rather than hidden.
HISTORY_ACTIONS = {
    tickets.CLASSIFIED: "Classified",
    tickets.REPLY_SENT: "Reply sent",
    tickets.REPLY_RECEIVED: "Reply received by email added",
    tickets.NOTE_ADDED: "Note added",
    tickets.CLOSED: "Closed",
    tickets.REOPENED: "Reopened",
    tickets.DELETED: "Deleted as spam",
    tickets.RETENTION_REMOVED: "Content removed after the retention period",
}
HISTORY_OUTCOMES = {
    "SUCCEEDED": "Succeeded",
    "DENIED": "Refused",
    "FAILED": "Failed",
    "OUTCOME_UNKNOWN": "Outcome unknown",
}


SOURCE_LABELS = dict(ContactTicket.SOURCES)
ROLE_LABELS = {
    "CREW": "Crew",
    "EMT": "EMT",
    "SUPERVISOR": "Supervisor",
    "SUPPLY_OFFICER": "Supply Officer",
    "VEHICLE_OFFICER": "Vehicle Officer",
    "ADMINISTRATOR": "Administrator",
}
SUGGESTION_LABELS = dict(ContactTicket.SUGGESTIONS)


def _row(ticket):
    return {
        "id": str(ticket["id"]),
        "received_at": _utc(ticket["received_at"]),
        "state": STATE_LABELS.get(ticket["state"], ticket["state"]),
        "classification": CLASSIFICATION_LABELS.get(ticket["classification"], "Unclassified"),
        "first_line": (ticket["subject"] or tickets.first_line(ticket["head"]))
        if ticket["content_removed_at"] is None
        else "(content removed)",
        "source": SOURCE_LABELS.get(ticket["source"], ticket["source"]),
        "suggestion": SUGGESTION_LABELS.get(ticket["suggested_category"], ""),
    }


OPEN_STATES = (ContactTicket.NEW, ContactTicket.OPEN)


def _list_page(request):
    """One page of the list, newest first: LIST_LIMIT tickets older than the one named by
    ?older= (keyset paging on received_at, id), only new and open ones with ?show=open. Returns
    (rows, next older id or None, show)."""
    show = "open" if request.GET.get("show") == "open" else "all"
    found = ContactTicket.objects.using(ROUTING_ALIAS)
    if show == "open":
        found = found.filter(state__in=OPEN_STATES)
    older = request.GET.get("older", "")
    if _canonical_uuid(older):
        after = (
            ContactTicket.objects.using(ROUTING_ALIAS)
            .filter(pk=older)
            .values_list("received_at", flat=True)
            .first()
        )
        if after is not None:
            found = found.filter(Q(received_at__lt=after) | Q(received_at=after, id__lt=older))
    listed = list(
        found.order_by("-received_at", "-id")
        .annotate(head=Substr("message", 1, LIST_MESSAGE_HEAD))
        .values(
            "id",
            "received_at",
            "state",
            "classification",
            "head",
            "content_removed_at",
            "source",
            "subject",
            "suggested_category",
        )[: LIST_LIMIT + 1]
    )
    more = len(listed) > LIST_LIMIT
    listed = listed[:LIST_LIMIT]
    return listed, (str(listed[-1]["id"]) if more else None), show


def _render_list(request, *, error="", status=200):
    try:
        listed, older, show = _list_page(request)
        rows = [_row(ticket) for ticket in listed]
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("contact ticket list unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    body = render_to_string(
        "routing/tickets/list.html",
        {
            "rows": rows,
            "limit": LIST_LIMIT,
            "older": older,
            "show": show,
            "paged": bool(request.GET.get("older")),
            "error": ERRORS.get(error, error),
        },
        request=request,
    )
    return _page(request, "Contact tickets", mark_safe(body), status=status)


@never_cache
@require_GET
@console
def ticket_list(request):
    return _render_list(request)


def _history(ticket_id):
    events = list(
        RoutingAuditEvent.objects.using(ROUTING_ALIAS)
        .filter(target_type=tickets.TARGET_TYPE, target_id=ticket_id)
        .order_by("recorded_at", "id")
    )
    admins = dict(
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .filter(pk__in={event.actor_id for event in events if event.actor_id})
        .values_list("id", "email")
    )
    return [
        {
            "recorded_at": _utc(event.recorded_at),
            "action": HISTORY_ACTIONS.get(event.action, event.action),
            "actor": admins.get(event.actor_id, "System administrator")
            if event.actor_kind == RoutingAuditEvent.SYSTEM_ADMIN
            else "System",
            "outcome": HISTORY_OUTCOMES.get(event.outcome, event.outcome),
        }
        for event in events
    ]


def _render_ticket(request, ticket_id, *, error="", status=200, form=None):
    if not _canonical_uuid(ticket_id):
        return _render_list(request, error="ticket_not_found", status=404)
    try:
        ticket = ContactTicket.objects.using(ROUTING_ALIAS).filter(pk=ticket_id).first()
        if ticket is None:
            return _render_list(request, error="ticket_not_found", status=404)
        entries = list(
            ContactTicketEntry.objects.using(ROUTING_ALIAS)
            .filter(ticket=ticket)
            .order_by("created_at", "id")
        )
        admins = dict(
            SystemAdministrator.objects.using(ROUTING_ALIAS)
            .filter(pk__in={entry.administrator_id for entry in entries})
            .values_list("id", "email")
        )
        history = _history(str(ticket.pk))
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("contact ticket unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    reply_sent = any(
        entry.kind in (ContactTicketEntry.REPLY_SENT, ContactTicketEntry.REPLY_PENDING)
        for entry in entries
    )
    body = render_to_string(
        "routing/tickets/ticket.html",
        {
            "ticket": ticket,
            "reference": tickets.reference(str(ticket.pk)),
            "received_at": _utc(ticket.received_at),
            "state": STATE_LABELS.get(ticket.state, ticket.state),
            "classification": CLASSIFICATION_LABELS.get(ticket.classification, "Unclassified"),
            "classifications": ContactTicket.CLASSIFICATIONS,
            "source": SOURCE_LABELS.get(ticket.source, ticket.source),
            "suggestion": SUGGESTION_LABELS.get(ticket.suggested_category, ""),
            "roles": ", ".join(
                ROLE_LABELS.get(code, code) for code in ticket.sender_roles.split(",") if code
            ),
            "removed": ticket.content_removed_at is not None,
            "removed_at": _utc(ticket.content_removed_at),
            "removed_how": dict(ContactTicket.REMOVALS).get(ticket.content_removed_by, ""),
            "closed": ticket.state == ContactTicket.CLOSED,
            "deletable": ticket.classification == ContactTicket.SPAM and not reply_sent,
            "entries": [
                {
                    "kind": ENTRY_LABELS.get(entry.kind, entry.kind),
                    "at": _utc(entry.created_at),
                    "by": admins.get(entry.administrator_id, ""),
                    "body": entry.body,
                    "pending": entry.kind == ContactTicketEntry.REPLY_PENDING,
                }
                for entry in entries
            ],
            "history": history,
            "operations": {
                name: new_id()
                for name in (
                    "classify",
                    "reply",
                    "reply_received",
                    "note",
                    "close",
                    "reopen",
                    "delete",
                )
            },
            "form": form or {},
            "text_max": CONTACT_TEXT_MAX,
            "error": ERRORS.get(error, error),
        },
        request=request,
    )
    return _page(
        request,
        f"Contact ticket {tickets.reference(str(ticket.pk))}",
        mark_safe(body),
        status=status,
    )


@never_cache
@require_GET
@console
def ticket_page(request, ticket_id):
    return _render_ticket(request, ticket_id)


def _action(request, ticket_id, run, *, form=None):
    """Run one POST action and answer: back to the ticket, or the ticket page with the error."""
    operation_id = request.POST.get("operation_id")
    if not _canonical_uuid(ticket_id) or not _canonical_uuid(operation_id):
        return _render_ticket(request, ticket_id, error="invalid_operation", status=400, form=form)
    try:
        ticket = run(actor_id=str(request.cya_system_admin.pk), operation_id=operation_id)
    except tickets.TicketRefused as exc:
        code = exc.args[0]
        status = STATUS.get(code, 502 if code == tickets.REPLY_NOT_ACCEPTED else 409)
        return _render_ticket(request, ticket_id, error=code, status=status, form=form)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("contact ticket action unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    # The redirect names the stored ticket's own id, never the request's text.
    return HttpResponseRedirect(reverse("system-admin-ticket", args=[str(ticket.pk)]))


@never_cache
@require_POST
@console
def classify(request, ticket_id):
    classification = request.POST.get("classification", "")
    return _action(
        request,
        ticket_id,
        lambda **kw: tickets.classify(ticket_id, classification, **kw),
    )


@never_cache
@require_POST
@console
def reply(request, ticket_id):
    text = request.POST.get("text", "")
    return _action(
        request,
        ticket_id,
        lambda **kw: tickets.reply(ticket_id, text, **kw),
        form={"reply": text},
    )


@never_cache
@require_POST
@console
def reply_received(request, ticket_id):
    text = request.POST.get("text", "")
    return _action(
        request,
        ticket_id,
        lambda **kw: tickets.add_reply_received(ticket_id, text, **kw),
        form={"reply_received": text},
    )


@never_cache
@require_POST
@console
def note(request, ticket_id):
    text = request.POST.get("text", "")
    return _action(
        request,
        ticket_id,
        lambda **kw: tickets.add_note(ticket_id, text, **kw),
        form={"note": text},
    )


@never_cache
@require_POST
@console
def close(request, ticket_id):
    return _action(request, ticket_id, lambda **kw: tickets.close(ticket_id, **kw))


@never_cache
@require_POST
@console
def reopen(request, ticket_id):
    return _action(request, ticket_id, lambda **kw: tickets.reopen(ticket_id, **kw))


@never_cache
@require_POST
@console
def delete(request, ticket_id):
    return _action(request, ticket_id, lambda **kw: tickets.delete(ticket_id, **kw))


def _months(raw):
    """Whole months as ASCII digits, or None (the service checks the range)."""
    raw = raw.strip()
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 4 else None


def _render_retention(request, *, error="", status=200, submitted=None, shown=None):
    """The retention settings (TEN-16, #470): every period in one form with one Save.

    After a refused save, a row the administrator edited keeps the submitted value and the value
    the form was first shown with; every other row shows the current period, so saving again
    never puts back a value another administrator has changed since.
    """
    try:
        periods = tickets.retention_periods()
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("contact retention unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    submitted = submitted or {}
    shown = shown or {}
    rows = []
    for key, label in ContactRetention.KEYS:
        edited = key in submitted and submitted[key] != shown.get(key)
        rows.append(
            {
                "key": key,
                "label": label,
                "value": submitted[key] if edited else periods.get(key),
                "shown": shown.get(key) if edited else periods.get(key),
            }
        )
    body = render_to_string(
        "routing/tickets/retention.html",
        {
            "rows": rows,
            "max_months": CONTACT_RETENTION_MAX_MONTHS,
            "operation_id": new_id(),
            "error": ERRORS.get(error, error),
            "saved": "" if error else RETENTION_SAVED.get(request.GET.get("saved", ""), ""),
        },
        request=request,
    )
    return _page(request, "Retention settings", mark_safe(body), status=status)


@never_cache
@require_http_methods(["GET", "POST"])
@console
def retention(request):
    if request.method == "GET":
        return _render_retention(request)
    operation_id = request.POST.get("operation_id")
    submitted = {key: request.POST.get(f"months_{key}", "") for key, _ in ContactRetention.KEYS}
    shown = {key: request.POST.get(f"was_{key}", "") for key, _ in ContactRetention.KEYS}
    if not _canonical_uuid(operation_id):
        return _render_retention(
            request, error="invalid_operation", status=400, submitted=submitted, shown=shown
        )
    changes = {}
    for key, raw in submitted.items():
        months = _months(raw)
        if months is None:
            return _render_retention(
                request,
                error="invalid_retention_period",
                status=400,
                submitted=submitted,
                shown=shown,
            )
        # Only a row the administrator changed on this form is applied: a period changed
        # elsewhere since the page was shown is not overwritten with the value it showed.
        if months != _months(shown[key]):
            changes[key] = months
    try:
        changed = tickets.set_retentions(
            changes,
            actor_id=str(request.cya_system_admin.pk),
            operation_id=operation_id,
            # The service compares an edited row with the value shown, under its lock, so a
            # change made to the same row since the page was shown is refused, not overwritten.
            expected={key: _months(shown[key]) for key in changes},
        )
    except tickets.TicketRefused as exc:
        code = exc.args[0]
        if code == "retention_changed":
            # Show those rows at their current period, so a second Save is a deliberate choice.
            for key in exc.args[1]:
                submitted.pop(key, None)
                shown.pop(key, None)
        return _render_retention(
            request,
            error=code,
            status=RETENTION_STATUS.get(code, 409),
            submitted=submitted,
            shown=shown,
        )
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("contact retention change unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(f"{RETENTION_PAGE}?saved={'saved' if changed else 'unchanged'}")
