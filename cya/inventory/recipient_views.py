"""Recipient directory pages (SPEC 10.13 PROP-4, issue #612).

Both pages need the agency-wide directory grant (IAZ-2); a refusal is audited (section 3.4).
Writes go through cya.inventory.recipients, which checks the grant again under its own lock.
"""

import logging
import uuid

from django.db import DatabaseError
from django.db.models import Q
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.models import User
from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandRefused
from cya.inventory import recipients
from cya.inventory.access import effective_access
from cya.inventory.catalog_views import (
    _active,
    _context,
    _operation_id,
    _run,
    history_offset,
    history_page,
)
from cya.inventory.models import Recipient, RecipientEvent
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
PAGE_SIZE = 100
# The kinds a page offers: kind and whether the recipient is outside the agency.
KINDS = {
    "member": ("PERSON", False),
    "external_person": ("PERSON", True),
    "external_organization": ("ORGANIZATION", True),
    "organization": ("ORGANIZATION", False),
}
KIND_LABELS = {
    ("PERSON", False): "Agency member",
    ("PERSON", True): "Outside individual",
    ("ORGANIZATION", True): "Outside organization",
    ("ORGANIZATION", False): "Agency unit",
}
EVENT_LABELS = {
    "CREATED": "Recipient added",
    "UPDATED": "Recipient changed",
    "DEACTIVATED": "Recipient made inactive",
    "REACTIVATED": "Recipient made active",
    "LINKED": "Linked to a user account",
}
FIELD_LABELS = {
    "name": "Name",
    "kind": "Kind",
    "external": "Outside the agency",
    "email": "Email",
    "phone": "Phone",
    "address": "Address",
    "user_id": "User account",
    "active": "Active",
    "revision": "Revision",
}
REFUSALS = {
    "RECIPIENT_EMAIL_EXISTS": "Another recipient already has that email address.",
    "USER_HAS_RECIPIENT": "That user already has an entry in the directory.",
    "USER_NOT_FOUND": "That user was not found or is not active.",
    "RECIPIENT_ALREADY_LINKED": "This recipient is already linked to a user account.",
    "INVALID_RECIPIENT_NAME": "Enter a name of up to 200 characters.",
    "INVALID_RECIPIENT_EMAIL": "Enter a valid email address, or leave it blank.",
    "INVALID_RECIPIENT_PHONE": "Enter a phone number of up to 40 characters.",
    "INVALID_RECIPIENT_ADDRESS": "Enter an address of up to 1,000 characters.",
    "INVALID_RECIPIENT_KIND": "Choose a kind. Only an agency member can have a user account.",
    "INVALID_RECIPIENT": "The request was not valid. Reload the page and try again.",
    "STALE_REVISION": "Someone else changed this recipient. Reload the page and try again.",
    "NO_CHANGE": "Nothing was changed.",
    "RECIPIENT_NOT_FOUND": "That recipient was not found.",
}
KIND_CHOICES = [(key, KIND_LABELS[value]) for key, value in KINDS.items()]
DUPLICATE = "RECIPIENT_POSSIBLE_DUPLICATE"


class _Unavailable(Exception):
    pass


def _allowed(user):
    try:
        return effective_access(user=user, permission="directory").allowed
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("directory access unavailable (%s)", type(error).__name__)
        raise _Unavailable from error


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), "MANAGE_INVENTORY_RECIPIENTS")


def _unavailable(request):
    return render(
        request,
        "inventory/recipients.html",
        {
            "title": "Recipients unavailable",
            "error": "The recipient directory could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _form(post):
    """The posted values; an unknown kind is left out so the command refuses it."""
    values = {field: post.get(field, "") for field in recipients.FIELDS}
    kind = KINDS.get(post.get("kind", ""))
    if kind is not None:
        values["kind"], values["external"] = kind
    return values


def _kind_choice(kind, external):
    return next((key for key, value in KINDS.items() if value == (kind, external)), "")


def _available_users(organization_id):
    """Active users of the agency who have no directory entry yet."""
    return list(
        User.objects.filter(organization_id=organization_id, active=True)
        .exclude(recipient_entries__isnull=False)
        .order_by("display_name", "id")
    )


def _label(recipient):
    recipient.kind_label = KIND_LABELS.get((recipient.kind, recipient.external), recipient.kind)
    return recipient


def _require(request):
    """The signed-in user with the directory grant, or the response to send instead."""
    user = request.cya_user
    if user is None:
        return None, sign_in_redirect(request)
    try:
        if not _allowed(user):
            return None, _deny(request, user)
    except _Unavailable:
        return None, _unavailable(request)
    return user, None


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "POST"])
def recipient_list(request):
    user, response = _require(request)
    if response is not None:
        return response
    error = status = None
    form, similar = {}, []
    if request.method == "POST":
        form = request.POST
        action = request.POST.get("action", "add")
        try:
            operation_id = _operation_id(request)
            if action not in {"add", "add_user"}:
                raise ValueError("unknown action")
            confirm = request.POST.get("confirm_similar", "") == "1"
            user_id = None
            if action == "add_user":
                user_id = str(uuid.UUID(request.POST.get("user_id", "")))
                chosen = User.objects.filter(
                    organization_id=user.organization_id, pk=user_id
                ).first()
                values = {
                    # An unknown user still reaches the command, which refuses USER_NOT_FOUND.
                    "name": chosen.display_name if chosen else "Unknown user",
                    "email": "",
                    "phone": "",
                    "address": "",
                    "kind": "PERSON",
                    "external": False,
                }
            else:
                values = _form(request.POST)
        except (CommandRefused, ValueError):
            error, status = "The request was not valid. Reload the page and try again.", 400
        except DatabaseError:
            logger.error("recipient users unavailable")
            return _unavailable(request)
        else:
            messages = {
                **REFUSALS,
                DUPLICATE: "A recipient with this name is already in the directory. "
                "Check the list below; if this is a different recipient, confirm and add again.",
            }
            error, status, result = _run(
                request,
                user,
                lambda: recipients.create_recipient(
                    values=values,
                    user_id=user_id,
                    confirm_similar=confirm,
                    **_context(user, operation_id),
                ),
                messages,
            )
            if status == 403:
                return _forbidden(request)
            if error is None:
                target = reverse("inventory-recipient", args=[result.body["recipient_id"]])
                return HttpResponseRedirect(target + "?saved=1")
            if error == messages[DUPLICATE] and values.get("name"):
                try:
                    similar = [
                        _label(row)
                        for row in recipients.similar_recipients(
                            user.organization_id, values["name"]
                        )[:20]
                    ]
                except DatabaseError:
                    logger.error("similar recipients unavailable")
                    return _unavailable(request)
    query = request.GET.get("q", "").strip()[:100]
    show_inactive = request.GET.get("inactive") == "1"
    try:
        offset = min(max(0, int(request.GET.get("offset", "0"))), 1000000)
    except ValueError:
        offset = 0
    rows = Recipient.objects.filter(organization_id=user.organization_id)
    if not show_inactive:
        rows = rows.filter(active=True)
    if query:
        rows = rows.filter(Q(name__icontains=query) | Q(email__icontains=query))
    try:
        rows = [
            _label(row)
            for row in rows.select_related("user").order_by("name", "id")[
                offset : offset + PAGE_SIZE + 1
            ]
        ]
        users = _available_users(user.organization_id)
    except DatabaseError:
        logger.error("recipient list unavailable")
        return _unavailable(request)
    return render(
        request,
        "inventory/recipients.html",
        {
            "title": "Recipients",
            "recipients": rows[:PAGE_SIZE],
            "more": len(rows) > PAGE_SIZE,
            "offset": offset,
            "next_offset": offset + PAGE_SIZE,
            "previous_offset": max(0, offset - PAGE_SIZE),
            "query": query,
            "show_inactive": show_inactive,
            "error": error,
            "form": form,
            "similar": similar,
            "users": users,
            "kinds": KIND_CHOICES,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )


def _recorded(snapshot, users):
    """The complete record an event stored, as (label, text) pairs, in readable words."""
    if not isinstance(snapshot, dict):
        return []
    shown = []
    for key, value in snapshot.items():
        if key == "kind":
            value = KIND_LABELS.get((value, snapshot.get("external")), value)
        elif key == "user_id":
            value = users.get(value, "(a user account)") if value else "(none)"
        elif isinstance(value, bool):
            value = "Yes" if value else "No"
        elif value in (None, ""):
            value = "(none)"
        shown.append((FIELD_LABELS.get(key, key.replace("_", " ").capitalize()), value))
    return shown


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "POST"])
def recipient_detail(request, recipient_id):
    user, response = _require(request)
    if response is not None:
        return response
    try:
        uuid.UUID(recipient_id)
        row = (
            Recipient.objects.select_related("user")
            .filter(organization_id=user.organization_id, pk=recipient_id)
            .first()
        )
    except ValueError:
        row = None
    except DatabaseError:
        logger.error("recipient unavailable")
        return _unavailable(request)
    if row is None:
        raise Http404
    error = status = None
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            operation_id = _operation_id(request)
            revision = int(request.POST.get("revision", ""))
            if action not in {"set_active", "update", "link_user"}:
                raise ValueError("unknown action")
            # Exactly "1" or "0": a missing or malformed state never deactivates a recipient.
            active = _active(request.POST) if action == "set_active" else None
            link_to = (
                str(uuid.UUID(request.POST.get("user_id", ""))) if action == "link_user" else None
            )
        except (CommandRefused, ValueError):
            error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            context = _context(user, operation_id)
            recipient = str(row.pk)
            if action == "set_active":

                def command():
                    return recipients.set_recipient_active(
                        recipient_id=recipient, revision=revision, active=active, **context
                    )
            elif action == "link_user":

                def command():
                    return recipients.link_recipient_user(
                        recipient_id=recipient, revision=revision, user_id=link_to, **context
                    )
            else:
                values = _form(request.POST)

                def command():
                    return recipients.update_recipient(
                        recipient_id=recipient, revision=revision, values=values, **context
                    )

            error, status, _result = _run(request, user, command, REFUSALS)
            if status == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-recipient", args=[row.pk]) + "?saved=1"
                )
        row.refresh_from_db()
    try:
        events, history = history_page(
            RecipientEvent.objects.filter(organization_id=user.organization_id, recipient=row)
            .select_related("actor_user")
            .order_by("-sequence"),
            history_offset(request),
        )
        linked = {
            event.snapshot.get("user_id")
            for event in events
            if isinstance(event.snapshot, dict) and event.snapshot.get("user_id")
        }
        names = {
            str(pk): name
            for pk, name in User.objects.filter(
                organization_id=user.organization_id, pk__in=linked
            ).values_list("pk", "display_name")
        }
        users = (
            []
            if row.user_id or row.kind != "PERSON" or row.external
            else (_available_users(user.organization_id))
        )
        similar = [
            _label(other)
            for other in recipients.similar_recipients(
                user.organization_id, row.name, exclude=row.pk
            )[:20]
        ]
        # What they have (#613) is linked only for a user with property somewhere; others would
        # get "not found" there (IAZ-5).
        from cya.inventory.property import Access

        property_link = Access(user).anywhere("property")
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("recipient history unavailable")
        return _unavailable(request)
    for event in events:
        event.label = EVENT_LABELS.get(event.event_type, event.event_type)
        event.values = _recorded(event.snapshot, names)
    return render(
        request,
        "inventory/recipient.html",
        {
            "title": row.name,
            "recipient": _label(row),
            "kind_choice": _kind_choice(row.kind, row.external),
            "kinds": KIND_CHOICES,
            "events": events,
            **history,
            "users": users,
            "similar": similar,
            "property_link": property_link,
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )
