"""The in-app contact page (SPEC 15.7.0 TEN-16, issue #539).

Every signed-in user may send CheckYour a message. The sender's name, email, agency and roles come
from the session and cannot be set from the form. Sending is refused during view-as access.
"""

import uuid
from dataclasses import dataclass

from django.conf import settings
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.ratelimit import LIMITER
from cya.accounts.returns import sign_in_redirect
from cya.authorization.views import ROLE_LABELS
from cya.contact import delivery
from cya.contact.categories import KEYS, SUGGESTED_CATEGORIES
from cya.routing.models import CONTACT_TEXT_MAX
from cya.shell import navigation
from cya.view_as.context import current as current_view_as
from cya.view_as.context import refuse

SUBJECT_MAX = 200
SENT_SESSION_KEY = "cya_contact_sent"
RATE_WINDOW_SECONDS = 3600


@dataclass(frozen=True)
class Message:
    message_id: str
    sender_name: str
    sender_email: str
    agency_id: str
    agency_name: str
    user_id: str
    roles: frozenset
    category: str
    subject: str
    text: str


def _sender(user):
    organization = user.organization
    return {
        "name": user.display_name or user.email,
        "email": user.email,
        "agency_id": str(organization.pk),
        "agency_name": organization.name,
        "user_id": str(user.pk),
    }


def _clean(value):
    return value if isinstance(value, str) and "\x00" not in value else None


def _validate(post):
    """(values, errors): errors maps a field to a message; values holds what was typed."""
    values = {
        "category": _clean(post.get("category")) or "",
        "subject": (_clean(post.get("subject")) or "").strip(),
        "message": _clean(post.get("message")) or "",
        "message_id": _clean(post.get("message_id")) or "",
    }
    errors = {}
    if values["category"] not in KEYS:
        errors["category"] = "Choose the kind of message."
    if not values["subject"]:
        errors["subject"] = "Enter a subject."
    elif "\r" in values["subject"] or "\n" in values["subject"]:
        errors["subject"] = "Use a single line."
    elif len(values["subject"]) > SUBJECT_MAX:
        errors["subject"] = f"Use at most {SUBJECT_MAX} characters."
    if not values["message"].strip():
        errors["message"] = "Enter your message."
    elif len(values["message"]) > CONTACT_TEXT_MAX:
        errors["message"] = f"Use at most {CONTACT_TEXT_MAX} characters."
    try:
        values["message_id"] = str(uuid.UUID(values["message_id"]))
    except ValueError:
        values["message_id"] = str(uuid.uuid4())
    return values, errors


def _render(request, user, roles, *, values=None, errors=None, sent=False, status=200):
    values = values or {"category": "", "subject": "", "message": ""}
    values.setdefault("message_id", str(uuid.uuid4()))
    context = {
        "title": "Contact CheckYour",
        "sender": _sender(user),
        "role_labels": [label for role, label in ROLE_LABELS.items() if role in roles],
        "categories": SUGGESTED_CATEGORIES,
        "values": values,
        "errors": errors or {},
        "sent": sent,
        "subject_max": SUBJECT_MAX,
        "message_max": CONTACT_TEXT_MAX,
        "view_as": current_view_as() is not None,
    }
    return render(request, "contact/contact.html", context, status=status)


@never_cache
@require_http_methods(["GET", "POST"])
def contact(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    roles = navigation.roles_for(user)
    if request.method == "GET":
        sent = (
            request.session.pop(SENT_SESSION_KEY, None) if request.GET.get("sent") == "1" else None
        )
        return _render(request, user, roles, sent=sent)
    if current_view_as() is not None:
        refuse("CONTACT_SEND")  # audits and raises inside a view-as request
        errors = {"form": "Sending is not available while viewing as another user."}
        return _render(request, user, roles, errors=errors, status=403)
    values, errors = _validate(request.POST)
    if errors:
        return _render(request, user, roles, values=values, errors=errors, status=400)
    allowed, _retry = LIMITER.hit(
        ("contact-app", str(user.pk)),
        settings.CYA_CONTACT_USER_RATE_LIMIT,
        RATE_WINDOW_SECONDS,
    )
    if not allowed:
        errors = {
            "form": "You have sent several messages in the last hour. Please try again later."
        }
        return _render(request, user, roles, values=values, errors=errors, status=429)
    sender = _sender(user)
    message = Message(
        message_id=values["message_id"],
        sender_name=sender["name"],
        sender_email=sender["email"],
        agency_id=sender["agency_id"],
        agency_name=sender["agency_name"],
        user_id=sender["user_id"],
        roles=frozenset(roles),
        category=values["category"],
        subject=values["subject"],
        text=values["message"],
    )
    outcome = delivery.deliver(message)
    if not (outcome.stored or outcome.team_email_sent):
        errors = {"form": "Your message could not be sent. Please try again in a few minutes."}
        return _render(request, user, roles, values=values, errors=errors, status=503)
    # What the sender sees next comes from what actually happened: the reference when the ticket
    # was stored, and whether the one confirmation email went. A repeated message (same id) is
    # not stored or emailed again, but still shows its reference.
    request.session[SENT_SESSION_KEY] = {
        "reference": outcome.reference if outcome.stored else "",
        "received_email": "SENT"
        if outcome.received_email_sent
        else "FAILED"
        if outcome.created
        else "NOT_SENT",
    }
    return HttpResponseRedirect(reverse("contact") + "?sent=1")
