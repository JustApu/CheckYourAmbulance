"""Acknowledgment and possession verification pages (SPEC 10.13 PROP-7, PROP-8, IAZ-2, IAZ-5;
issue #614).

``/inventory/confirmation-policies/`` sets which categories and items need either; it needs
*inventory settings* at the agency root. The requests themselves are answered on My property and
on the assignment's page (``assignment_views``), which use the helpers here. Every write goes
through cya.inventory.confirmations, which checks the grant again under its own lock.
"""

import logging
import uuid

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandRefused
from cya.inventory import confirmations, stock
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.incidents import is_own
from cya.inventory.models import (
    MAX_CONFIRMATION_DAYS,
    MAX_CONFIRMATION_INTERVAL,
    PROPERTY_CONFIRMATION_NEEDS,
    CatalogItem,
)
from cya.inventory.property_views import _forbidden
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
CHOICE_LIMIT = 1000
INVALID = "The request was not valid. Reload the page and try again."
DAYS = f"a whole number of days from 1 to {MAX_CONFIRMATION_DAYS}"
NEED_LABELS = {
    confirmations.ACKNOWLEDGMENT: "Acknowledgment",
    confirmations.POSSESSION: "Possession verification",
}
NEED_TEXTS = {
    confirmations.ACKNOWLEDGMENT: (
        "The person a property is assigned to confirms that they received it. A policy applies"
        " to assignments made after you set it."
    ),
    confirmations.POSSESSION: (
        "The person confirms periodically that they still have it. The first period starts when"
        " you set the policy, or when the property is assigned if that is later. Permanently"
        " issued property is left out."
    ),
}
# What the holder is asked to agree to.
STATEMENTS = {
    confirmations.ACKNOWLEDGMENT: "I received this property",
    confirmations.POSSESSION: "I still have this property",
}
UNIT_LABELS = {"DAYS": "days", "WEEKS": "weeks", "MONTHS": "months"}
EVENT_LABELS = {
    "REQUESTED": "Requested",
    "REMINDED": "Reminder sent",
    "MISSED": "Deadline missed",
    "CONFIRMED": "Confirmed",
    "CLOSED": "No longer needed",
    "EXEMPTED": "Exempted",
}
REFUSALS = {
    "INVALID_RESPOND_DAYS": f"Enter the deadline as {DAYS}.",
    "INVALID_REMINDER_DAYS": f"Enter the reminder interval as {DAYS}.",
    "INVALID_INTERVAL": (
        f"Enter how often to ask: a whole number from 1 to {MAX_CONFIRMATION_INTERVAL}, in days,"
        " weeks or months."
    ),
    "DEADLINE_AFTER_NEXT": "The deadline must come before the next request is due.",
    "INVALID_POLICY": INVALID,
    "INVALID_NEED": INVALID,
    "INVALID_SCOPE": INVALID,
    "INVALID_CATEGORY": "Enter a category of up to 100 characters, as the catalog shows it.",
    "ITEM_NOT_FOUND": "That catalog item was not found.",
    "ITEM_NOT_ASSIGNABLE": "Only a returnable or individually tracked inventory item has a policy.",
    "STALE_REVISION": "Someone else changed this. Reload the page and try again.",
    "NO_CHANGE": "Nothing was changed.",
    "ASSIGNMENT_NOT_FOUND": "That assignment was not found.",
    "ASSIGNMENT_RETURNED": "This property was already returned.",
    "NOT_A_RECIPIENT": "Only property assigned to a person or organization is confirmed.",
    "REQUEST_NOT_FOUND": "That request was replaced by a newer one. Reload the page.",
    "REQUEST_CLOSED": "This confirmation is no longer needed.",
    "ALREADY_CONFIRMED": "This was already confirmed.",
    "THEIR_ACCOUNT_CONFIRMS": "This person has an account and must confirm it themselves.",
    "EVIDENCE_REQUIRED": "Describe the evidence, in up to 2,000 characters.",
    "EVIDENCE_NOT_ALLOWED": INVALID,
    "INVALID_CONFIRMED_ON": (
        "Enter the date it was confirmed: not in the future, and not before it could be asked for."
    ),
    "REASON_REQUIRED": "Give a reason of up to 2,000 characters.",
}


def _number(value, code):
    value = (value or "").strip()
    try:
        return int(value)
    except ValueError:
        raise CommandRefused(code) from None


# The requests of an assignment ------------------------------------------------------------------


def command(post, context, assignment_id):
    """The confirmation command a form posted, or None when its action is another page's."""
    action = post.get("action", "")
    if action == "confirm":
        values = {
            "assignment_id": str(assignment_id),
            "need": post.get("need", ""),
            "request_id": str(uuid.UUID(post.get("request_id", ""))),
        }
        if "confirmed_on" in post:  # the staff form
            values["confirmed_on"] = post["confirmed_on"]
            values["evidence"] = post.get("evidence", "")
        return lambda: confirmations.confirm(**values, **context)
    if action in ("require", "exempt"):
        values = {
            "assignment_id": str(assignment_id),
            "revision": int(post.get("acknowledgment_revision", "")),
            "required": action == "require",
            "reason": post.get("reason", ""),
        }
        if action == "require":
            values["respond_days"] = _number(post.get("respond_days"), "INVALID_RESPOND_DAYS")
            values["reminder_days"] = _number(post.get("reminder_days"), "INVALID_REMINDER_DAYS")
        return lambda: confirmations.set_acknowledgment(**values, **context)
    return None


def run_posted(request, user, assignment_id):
    """Run a posted confirmation form: ``(error, status)``, both None on success, or None when
    the form is not one of these."""
    try:
        found = command(request.POST, _context(user, _operation_id(request)), assignment_id)
    except CommandRefused as refusal:
        code = refusal.reason_code
        return REFUSALS.get(code, INVALID), 409 if code in REFUSALS else 400
    except ValueError:
        return INVALID, 400
    if found is None:
        return None
    error, status, _result = _run(request, user, found, REFUSALS)
    return error, status


def describe_state(state, today):
    """Attach the labels a template shows to a State."""
    state.label = NEED_LABELS[state.need]
    state.statement = STATEMENTS[state.need]
    state.overdue = state.open and today > state.request.due_on
    if state.confirmed is not None:
        state.status = "Confirmed"
    elif state.open:
        state.status = "Overdue" if state.overdue else "Waiting for confirmation"
    elif state.ended is not None:
        state.status = EVENT_LABELS[state.ended.event_type]
    else:
        state.status = "Not requested"
    for row in state.rows:
        row.label = EVENT_LABELS[row.event_type]
    return state


def attach_open(user, rows):
    """Give each assignment its open requests, for My property."""
    today = stock.agency_today(user.organization)
    ids = [row.pk for row in rows]
    by_need = [
        confirmations.states_of(user.organization_id, need, ids)
        for need in PROPERTY_CONFIRMATION_NEEDS
    ]
    for row in rows:
        found = [states.get(str(row.pk)) for states in by_need]
        row.confirmations = [describe_state(s, today) for s in found if s is not None and s.open]


def panel(user, row, *, returned):
    """What the assignment page shows of its confirmations; None unless it is to a recipient."""
    if row.assignee_kind != "RECIPIENT":
        return None
    today = stock.agency_today(user.organization)
    states = [
        describe_state(confirmations.state_of(row, need), today)
        for need in PROPERTY_CONFIRMATION_NEEDS
    ]
    acknowledgment = states[0]
    return {
        "states": states,
        "own": is_own(user, row),
        "has_account": row.recipient.user_id is not None,
        "returned": returned,
        "acknowledgment": acknowledgment,
        "may_require": not returned
        and not acknowledgment.open
        and acknowledgment.confirmed is None,
        "may_exempt": not returned
        and not acknowledgment.exempt
        and acknowledgment.confirmed is None,
        "today": today,
        "respond_days": confirmations.DEFAULT_RESPOND_DAYS,
        "reminder_days": confirmations.DEFAULT_REMINDER_DAYS,
        "max_days": MAX_CONFIRMATION_DAYS,
    }


# Policies ---------------------------------------------------------------------------------------


def _policy_command(post, context):
    need, scope, policy = post.get("need", ""), post.get("scope", ""), post.get("policy", "")
    values = {
        "need": need,
        "scope": scope,
        "policy": policy,
        "revision": int(post.get("revision", "")),
    }
    if scope == "CATEGORY":
        values["category"] = post.get("category", "")
    else:
        values["item_id"] = str(uuid.UUID(post.get("item_id", "")))
    if policy == "REQUIRED":
        values["respond_days"] = _number(post.get("respond_days"), "INVALID_RESPOND_DAYS")
        values["reminder_days"] = _number(post.get("reminder_days"), "INVALID_REMINDER_DAYS")
        if need == confirmations.POSSESSION:
            values["interval_count"] = _number(post.get("interval_count"), "INVALID_INTERVAL")
            values["interval_unit"] = post.get("interval_unit", "")
    return lambda: confirmations.set_policy(**values, **context)


def _policy_text(row):
    if row is None or row.policy == "NONE":
        return "No policy"
    text = f"answer within {row.respond_days} days, reminder every {row.reminder_days} days"
    if row.interval_unit is not None:
        return f"Every {row.interval_count} {UNIT_LABELS[row.interval_unit]}, {text}"
    return f"Required, {text}"


def _policy_rows(need, policies, catalog):
    def entry(name, row, **extra):
        return {
            "name": name,
            "policy": row if row is not None and row.policy == "REQUIRED" else None,
            "label": _policy_text(row),
            "revision": row.revision if row else 0,
            **extra,
        }

    # The categories of property items, and any that has a policy though no item has it now.
    used = {item.category for item in catalog if item.category}
    categories = [
        entry(name, policies.category(name), orphaned=name not in used)
        for name in sorted(used | policies.categories())
    ]
    items = [entry(item.name, policies.item(item.pk), item=item) for item in catalog]
    return {
        "need": need,
        "label": NEED_LABELS[need],
        "text": NEED_TEXTS[need],
        "repeats": need == confirmations.POSSESSION,
        "categories": categories,
        "items": items,
    }


def _unavailable(request, template):
    return render(
        request,
        template,
        {
            "title": "Property confirmations unavailable",
            "error": "This page could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def confirmation_policies(request):
    template = "inventory/confirmation_policies.html"
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        allowed = stock.allowed_at_root(user, "inventory_settings")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("confirmation policy access unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    if not allowed:
        from cya.shell import navigation
        from cya.shell.views import deny_section

        return deny_section(
            request, user, navigation.roles_for(user), "MANAGE_PROPERTY_CONFIRMATIONS"
        )
    error = status = None
    if request.method == "POST":
        try:
            posted = _policy_command(request.POST, _context(user, _operation_id(request)))
        except CommandRefused as refusal:
            error, status = REFUSALS.get(refusal.reason_code, INVALID), 409
        except ValueError:
            error, status = INVALID, 400
        else:
            error, status, _result = _run(request, user, posted, REFUSALS)
            if status == 403:
                # The command audited its own denial.
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(reverse("inventory-confirmation-policies") + "?saved=1")
    try:
        catalog = list(
            CatalogItem.objects.filter(
                organization_id=user.organization_id,
                kind="INVENTORY",
                tracking_mode__in=("RETURNABLE", "INDIVIDUAL"),
            ).order_by("name", "id")[:CHOICE_LIMIT]
        )
        needs = [
            _policy_rows(need, confirmations.Policies(user.organization_id, need), catalog)
            for need in PROPERTY_CONFIRMATION_NEEDS
        ]
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("confirmation policies unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": "Property confirmations",
            "needs": needs,
            "units": list(UNIT_LABELS.items()),
            "respond_days": confirmations.DEFAULT_RESPOND_DAYS,
            "reminder_days": confirmations.DEFAULT_REMINDER_DAYS,
            "max_days": MAX_CONFIRMATION_DAYS,
            "max_interval": MAX_CONFIRMATION_INTERVAL,
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )
