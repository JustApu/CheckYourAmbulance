"""Property assignment pages (SPEC 10.13 PROP-5, PROP-6, IAZ-2, IAZ-5, CST-3; issue #613).

- ``/inventory/assignments/<id>/``: one assignment, its current terms and its history, with forms
  to return it, convert it and override its policy's terms. It needs ``property`` at the asset's
  home location, or at a returnable quantity's source location; another assignment reads as not
  found (IAZ-5). A quantity's outstanding and issued values show only with ``financial view`` at
  its source location (CST-3).
- ``/inventory/my-property/``: the open assignments to the recipient records linked to the
  signed-in user, assets and quantities. It needs no grant and shows nobody else's.
- ``/inventory/recipients/<id>/property/``: what one recipient has, the open assignments to them
  whose asset's home or quantity's source grants the viewer ``property`` (IAZ-5). A viewer with
  ``property`` nowhere gets "not found", so the page does not confirm the recipient exists.
- ``/inventory/return-policies/``: the default return policy of each category and item, with a
  form to set or remove one. It needs ``catalog`` at the agency root.

Assigning is on the asset's own page, and a quantity on the property page (``property_views``). Writes go through
cya.inventory.assignment, which checks every grant again under its own lock.
"""

import logging
import uuid

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandRefused
from cya.inventory import assignment as assignments
from cya.inventory import conditions, confirmation_views, costs, recovery, stock
from cya.inventory import property as assets
from cya.inventory.catalog_views import _context, _operation_id, _run, history_offset, history_page
from cya.inventory.item_labels import item_label
from cya.inventory.models import (
    MAX_RETURN_POLICY_DAYS,
    CatalogItem,
    PropertyAssignment,
    PropertyAssignmentEvent,
    Recipient,
)
from cya.inventory.person_links import holds_visible, person_links, visible_assignments
from cya.inventory.property_views import STATUS_LABELS, _forbidden, _homes, _locations, _require
from cya.routing.modules import INVENTORY, require_module
from cya.vehicle_checks.facade import vehicle_labels

logger = logging.getLogger(__name__)
CHOICE_LIMIT = 1000
INVALID = "The request was not valid. Reload the page and try again."
KIND_LABELS = {
    "TEMPORARY": "Temporary",
    "INDEFINITE": "Indefinite",
    "PERMANENT": "Permanent issue",
}
ASSIGNEE_LABELS = {
    "RECIPIENT": "A person",
    "VEHICLE": "A vehicle",
    "LOCATION": "A storage location",
    "ASSET": "Another asset",
}
POLICY_LABELS = {
    "DAYS": "A number of days",
    "INDEFINITE": "Indefinite",
    "NEVER_RETURNED": "Never returned",
    "NONE": "No default",
}
EVENT_LABELS = {
    "ASSIGNED": "Assigned",
    "RETURNED": "Returned",
    "CONVERTED": "Converted",
    "POLICY_OVERRIDDEN": "Policy overridden",
}
REFUSALS = {
    "ASSET_NOT_FOUND": "That asset was not found.",
    "ASSET_CLOSED": "This asset is retired or written off and cannot be assigned or changed.",
    "ASSET_ALREADY_ASSIGNED": "This asset is already assigned. Return it first.",
    "ASSET_PERMANENTLY_ISSUED": "This asset is already permanently issued.",
    "STALE_REVISION": "Someone else changed this. Reload the page and try again.",
    "ASSIGNEE_REQUIRED": "Choose who or what the asset is assigned to.",
    "ASSIGNEE_INVALID": "Choose one assignee: a person, a vehicle, a storage location or an asset.",
    "ASSIGNEE_ASSET_NOT_FOUND": "That asset was not found.",
    "ASSIGNEE_ASSET_CLOSED": "That asset is retired or written off. Choose another.",
    "ASSIGNMENT_CYCLE": (
        "That asset is assigned or attached to this one, so this would make the asset part of"
        " itself. Choose another asset."
    ),
    "RECIPIENT_NOT_FOUND": "That recipient was not found.",
    "RECIPIENT_INACTIVE": "That recipient is inactive. Choose an active recipient.",
    "VEHICLE_REQUIRED": "Choose a vehicle.",
    "VEHICLE_NOT_FOUND": "That vehicle was not found.",
    "VEHICLE_INACTIVE": "That vehicle is inactive. Choose an active vehicle.",
    "VEHICLE_NOT_OFFERED": "Enter the ambulance's name.",
    "AMBULANCE_NAME_REQUIRED": "Enter the ambulance's name.",
    "INVALID_AMBULANCE_NAME": "Enter an ambulance name of up to 200 characters.",
    "LOCATION_INVALID": "Choose an active storage location.",
    "INVALID_KIND": "Choose temporary, indefinite or permanent issue.",
    "KIND_REQUIRED": "This item has no default return policy. Choose the kind of assignment.",
    "EXPECTED_RETURN_REQUIRED": "A temporary assignment needs an expected return date.",
    "EXPECTED_RETURN_NOT_ALLOWED": "Only a temporary assignment has an expected return date.",
    "INVALID_EXPECTED_RETURN": "Enter the expected return date as a date.",
    "EXPECTED_RETURN_IN_PAST": "The expected return date cannot be in the past.",
    "OVERRIDE_REASON_REQUIRED": "Give a reason for not following the default return policy.",
    "PERMANENT_NEEDS_RECIPIENT": "Only a person can be permanently issued an asset.",
    "CUSTODIAN_NOT_ASSIGNEE": "The assigned person must be the asset's custodian first.",
    "REASON_REQUIRED": "Give a reason for this change.",
    "INVALID_REASON": "Give a reason of up to 2,000 characters.",
    "ASSIGNMENT_NOT_FOUND": "That assignment was not found.",
    "ASSIGNMENT_RETURNED": "This assignment was already returned.",
    "ASSIGNMENT_PERMANENT": "A permanent issue has no return terms. Convert it back first.",
    "NOT_A_CONVERSION": (
        "A conversion is between returnable and permanent. To change between temporary and"
        " indefinite, override the policy."
    ),
    "NOT_AN_OVERRIDE": "To issue permanently, convert the assignment.",
    "NO_CHANGE": "Nothing was changed.",
    "INVALID_SCOPE": INVALID,
    "INVALID_CATEGORY": "Enter a category of up to 100 characters, as the catalog shows it.",
    "ITEM_NOT_FOUND": "That catalog item was not found.",
    "ITEM_NOT_ASSIGNABLE": "Only a returnable or individually tracked inventory item has a policy.",
    "INVALID_RETURN_POLICY": "Choose a number of days, indefinite, never returned or no default.",
    "INVALID_RETURN_DAYS": f"Enter a whole number of days from 1 to {MAX_RETURN_POLICY_DAYS:,}.",
    # Returnable quantities (#613 part B).
    "INVALID_REVISION": INVALID,
    "INVALID_SUBJECT": INVALID,
    "INVALID_CONDITION": "Choose one of the active condition values.",
    "INVALID_QUANTITY": "Enter a whole number of 1 or more.",
    "CATALOG_ITEM_NOT_FOUND": "That catalog item was not found.",
    "CATALOG_VARIANT_NOT_FOUND": "That variant was not found.",
    "ITEM_NOT_RETURNABLE": "Only a returnable inventory item can be assigned as a quantity.",
    "CATALOG_ITEM_INACTIVE": "That item or variant is inactive, so it cannot be assigned.",
    "ITEM_INACTIVE": "That catalog item is inactive.",
    "VARIANT_INACTIVE": "That variant is inactive.",
    "VARIANT_REQUIRED": "That item has variants. Choose one.",
    "LOCATION_NOT_FOUND": "That storage location was not found.",
    "LOCATION_INACTIVE": "That storage location is inactive. Choose another.",
    "LOCATION_QUARANTINED": "Stock cannot be assigned out of a quarantine location.",
    "INSUFFICIENT_STOCK": "There is not that much of this item at that location.",
    "STOCK_NOT_USABLE": (
        "Not enough of this item at that location is usable: some is expired, quarantined or in"
        " transit."
    ),
    "TOO_MANY_STOCK_GROUPS": (
        "That quantity would take stock from too many lots at once. Assign a smaller quantity."
    ),
    "RETURN_EXCEEDS_OUTSTANDING": "That is more than this assignment still has out.",
    "NOTHING_OUTSTANDING": "Nothing of this assignment is outstanding.",
    "CONVERSION_EXCEEDS_QUANTITY": "That is more than this assignment has to convert.",
    "EXPIRED_STOCK": "Expired stock can be returned only into a quarantine location.",
}


def _unavailable(request, template, title):
    return render(
        request,
        template,
        {
            "title": title,
            "error": "This page could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _date(value):
    value = (value or "").strip()
    return value or None


def describe(assignment, names=None, vehicle_names=None):
    """Readable text for an assignment's assignee."""
    if assignment.assignee_kind == "RECIPIENT":
        return assignment.recipient.name if assignment.recipient else "A person"
    if assignment.assignee_kind == "VEHICLE":
        if assignment.vehicle_id:
            vehicle_names = vehicle_names or {}
            return vehicle_names.get(str(assignment.vehicle_id), "A vehicle")
        return assignment.vehicle_text
    if assignment.assignee_kind == "LOCATION":
        return assignment.location.name if assignment.location else "A storage location"
    if names is not None and str(assignment.target_asset_id) in names:
        return names[str(assignment.target_asset_id)]
    return "Another asset"


def terms(assignment, latest):
    """The current terms of an assignment, from its latest event."""
    assignment.current = latest
    assignment.kind_label = KIND_LABELS.get(latest.kind, latest.kind)
    assignment.returned = assignments.is_closed(latest)
    assignment.is_quantity = assignment.asset_id is None
    return assignment


def subject_place(assignment):
    """Where an assignment's ``property`` grant is read (IAZ-2): the asset's home, or the
    quantity's source location."""
    if assignment.asset_id is not None:
        return assignment.asset.home_location_id
    return assignment.home_location_id


def subject_text(assignment):
    """What was assigned, in words: an asset's ID, or a quantity of an item."""
    if assignment.asset_id is not None:
        return assignment.asset.asset_tag
    return f"{assignment.quantity:,} of {item_label(assignment)}"


def with_value(assignment, access, cache):
    """Attach a quantity's outstanding and issued quantities and, with financial view at its
    source location only (CST-3), their values (CST-2, CST-5). An asset's outstanding value, with
    financial view at its home, is its acquisition cost, or none once permanently issued."""
    assignment.show_value = False
    if assignment.asset_id is not None:
        if access is not None and access.allows(
            "financial_view", assignment.asset.home_location_id
        ):
            assignment.show_value = True
            value = costs.Value()
            if assignment.current.kind != "PERMANENT":
                cost = assignment.asset.acquisition_cost
                if cost is None:
                    value.unknown_quantity = 1
                else:
                    value.known, value.known_quantity = cost, 1
            assignment.outstanding_value = value
    else:
        assignment.outstanding = assignment.current.outstanding_quantity
        assignment.issued = assignment.current.issued_quantity
        if access is not None and access.allows("financial_view", assignment.home_location_id):
            assignment.show_value = True
            assignment.outstanding_value, assignment.issued_value = costs.assignment_value(
                assignment, cache
            )
    return assignment


def assignment_command(post, context, assignment_id):
    """The return, convert or override command a form posted; ValueError for a bad request."""
    action = post.get("action", "")
    revision = int(post.get("assignment_revision", ""))
    common = {"assignment_id": str(assignment_id), "revision": revision, **context}
    # A returnable quantity's forms may name how much and where (#613 part B); an asset's never
    # do, so its commands keep their part A requests.
    extra = {}
    quantity = (post.get("quantity") or "").strip()
    if quantity:
        extra["quantity"] = int(quantity)
    if action == "return":
        location = (post.get("return_location_id") or "").strip()
        if location:
            extra["location_id"] = str(uuid.UUID(location))
        # An asset's condition on return (PROP-12, #617), or none.
        condition = (post.get("condition_id") or "").strip()
        if condition:
            extra["condition_id"] = str(uuid.UUID(condition))
        return lambda: assignments.return_assignment(**extra, **common)
    if action in {"convert", "override"}:
        kind = post.get("kind", "")
        reason = post.get("reason", "")
        expected = _date(post.get("expected_return_on"))
        if action == "override":
            extra = {}
        command = (
            assignments.convert_assignment if action == "convert" else assignments.override_policy
        )
        return lambda: command(
            kind=kind, reason=reason, expected_return_on=expected, **extra, **common
        )
    raise ValueError("unknown action")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def assignment_detail(request, assignment_id):
    template = "inventory/assignment.html"
    user, access, response = _require(request, template)
    if response is not None:
        return response
    try:
        uuid.UUID(assignment_id)
        row = (
            PropertyAssignment.objects.select_related(
                "asset",
                "asset__item",
                "item",
                "variant",
                "home_location",
                "recipient",
                "location",
                "target_asset",
            )
            .filter(organization_id=user.organization_id, pk=assignment_id)
            .first()
        )
        # An assignment whose asset's home (or quantity's source) does not grant property reads as
        # not found (IAZ-5).
        if row is not None and not access.allows("property", subject_place(row)):
            row = None
    except ValueError:
        row = None
    except (DatabaseError, AuthorizationUnavailable):
        logger.error("property assignment unavailable")
        return _unavailable(request, template, "Assignment unavailable")
    if row is None:
        raise Http404
    error = status = None
    posted = None
    if request.method == "POST":
        # Its confirmation forms (PROP-7, PROP-8, issue #614); None when it is another.
        posted = confirmation_views.run_posted(request, user, row.pk)
    if posted is not None:
        error, status = posted
        if status == 403:
            return _forbidden(request)
        if error is None:
            return HttpResponseRedirect(reverse("inventory-assignment", args=[row.pk]) + "?saved=1")
    elif request.method == "POST":
        try:
            command = assignment_command(
                request.POST, _context(user, _operation_id(request)), row.pk
            )
        except (CommandRefused, ValueError):
            error, status = INVALID, 400
        else:
            error, status, _result = _run(request, user, command, REFUSALS)
            if status == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-assignment", args=[row.pk]) + "?saved=1"
                )
    try:
        vehicle_names = vehicle_labels(user.organization_id, [row.vehicle_id])
        latest = assignments.latest_event(row)
        events, history = history_page(
            PropertyAssignmentEvent.objects.filter(
                organization_id=user.organization_id, assignment=row
            )
            .select_related("actor_user")
            .order_by("-sequence"),
            history_offset(request),
        )
        target_visible = row.target_asset is not None and access.allows(
            "property", row.target_asset.home_location_id
        )
        terms(row, latest)
        with_value(row, access, {})
        # Where a quantity may come back: active locations that grant the viewer property.
        return_places = _homes(access, _locations(user.organization_id)) if row.is_quantity else []
        condition_choices = (
            [] if row.is_quantity else list(conditions.active_conditions(user.organization_id))
        )
        # Once nothing visible is left with them, their page reads as not found (IAZ-5).
        recipient_page = row.recipient_id is not None and holds_visible(
            user, access, row.recipient_id
        )
        confirmation = confirmation_views.panel(user, row, returned=row.returned)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("property assignment unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template, "Assignment unavailable")
    names = {str(row.target_asset_id): row.target_asset.asset_tag} if target_visible else {}
    for event in events:
        event.label = EVENT_LABELS.get(event.event_type, event.event_type)
        event.kind_label = KIND_LABELS.get(event.kind, event.kind)
        event.prior_label = STATUS_LABELS.get(event.prior_status, "")
    return render(
        request,
        template,
        {
            "title": f"Assignment of {subject_text(row)}",
            "subject": subject_text(row),
            "assignment": row,
            "return_places": return_places,
            "conditions": condition_choices,
            "recipient_page": recipient_page,
            "confirmation": confirmation,
            "assignee": describe(row, names, vehicle_names),
            "assignee_label": ASSIGNEE_LABELS.get(row.assignee_kind, row.assignee_kind),
            "target_visible": target_visible,
            "policy_label": POLICY_LABELS.get(row.return_policy or "NONE"),
            "prior_label": STATUS_LABELS.get(latest.prior_status, ""),
            "kinds": list(KIND_LABELS.items()),
            "events": events,
            **history,
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )


def _confirm_own(request, user):
    try:
        assignment_id = uuid.UUID(request.POST.get("assignment_id", ""))
    except ValueError:
        return INVALID, 400
    return confirmation_views.run_posted(request, user, assignment_id) or (INVALID, 400)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def my_property(request):
    """The property assigned to the signed-in user's recipient records (PROP-5). No grant. Its
    open confirmation requests are answered here (PROP-7, PROP-8, issue #614)."""
    template = "inventory/my_property.html"
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error = status = None
    if request.method == "POST":
        error, status = _confirm_own(request, user)
        if status == 403:
            return _forbidden(request)
        if error is None:
            return HttpResponseRedirect(reverse("inventory-my-property") + "?saved=1")
    try:
        mine = list(
            Recipient.objects.filter(organization_id=user.organization_id, user=user).values_list(
                "pk", flat=True
            )
        )
        rows = list(
            assignments.assignments_of(user, recipient_ids=mine).order_by(
                "asset__asset_tag", "item__name", "id"
            )[:CHOICE_LIMIT]
        )
        for row in rows:
            # No grant is read here, so no value is shown (CST-3).
            with_value(terms(row, assignments.latest_event(row)), None, None)
            row.subject = subject_text(row)
        confirmation_views.attach_open(user, rows)
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("my property unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template, "My property unavailable")
    return render(
        request,
        template,
        {
            "title": "My property",
            "assignments": rows,
            "linked": bool(mine),
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def recipient_property(request, recipient_id):
    """What one recipient has (PROP-5): their open assignments, assets and quantities, whose
    asset's home or quantity's source location grants the viewer ``property`` (IAZ-2, IAZ-5); the
    outstanding value only with financial view there (CST-3). Not found when the viewer may see
    none of them (IAZ-5)."""
    template = "inventory/recipient_property.html"
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = assets.Access(user)
        # A viewer with property nowhere sees no assignment, so the page would only confirm the
        # recipient exists: it reads as not found (IAZ-5).
        if not access.anywhere("property"):
            raise Http404
        uuid.UUID(recipient_id)
        recipient = Recipient.objects.filter(
            organization_id=user.organization_id, pk=recipient_id
        ).first()
        if recipient is None:
            raise Http404
        rows = []
        cache = {}
        for row in visible_assignments(user, access, recipient.pk):
            rows.append(with_value(terms(row, assignments.latest_event(row)), access, cache))
            if len(rows) >= CHOICE_LIMIT:
                break
        # Directory access is a separate permission: a viewer who may see none of the
        # recipient's assignments would only learn their name, so the page reads as not found
        # (IAZ-5, issue #613 review).
        if not rows:
            raise Http404
        # Recovery (PROP-9, issue #615): the open one if the viewer may see a line of it.
        open_recovery = recovery.open_recovery(user.organization_id, recipient.pk)
        if open_recovery is not None and not recovery.visible_lines(access, open_recovery):
            open_recovery = None
        may_recover = open_recovery is None and any(
            recovery.outstanding_after(row.current) for row in rows
        )
        today = stock.agency_today(user.organization)
        links = person_links(user, access, recipient, "inventory-recipient-property")
    except ValueError:
        raise Http404 from None
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("recipient property unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template, "Property unavailable")
    total = costs.Value()
    valued = [row for row in rows if row.show_value]
    for row in valued:
        total.add(row.outstanding_value)
    return render(
        request,
        template,
        {
            "title": f"What {recipient.name} has",
            "person_links": links,
            "recipient": recipient,
            "assignments": rows,
            "total": total if valued else None,
            "partial_total": len(valued) != len(rows),
            "recovery": open_recovery,
            "may_recover": may_recover,
            "today": today,
            "operation_id": str(uuid.uuid4()),
        },
    )


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(
        request, user, navigation.roles_for(user), "MANAGE_INVENTORY_RETURN_POLICIES"
    )


def _policy_command(post, context):
    scope = post.get("scope", "")
    policy = post.get("policy", "")
    revision = int(post.get("revision", ""))
    days_text = post.get("days", "").strip()
    days = int(days_text) if policy == "DAYS" and days_text else None
    if policy == "DAYS" and days is None:
        raise CommandRefused("INVALID_RETURN_DAYS")
    values = {"scope": scope, "policy": policy, "days": days, "revision": revision, **context}
    if scope == "CATEGORY":
        values["category"] = post.get("category", "")
    else:
        values["item_id"] = str(uuid.UUID(post.get("item_id", "")))
    return lambda: assignments.set_default_policy(**values)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def return_policies(request):
    template = "inventory/return_policies.html"
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        allowed = assets.Access(user).allows("catalog", None)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("return policy access unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template, "Return policies unavailable")
    if not allowed:
        return _deny(request, user)
    error = status = None
    if request.method == "POST":
        try:
            command = _policy_command(request.POST, _context(user, _operation_id(request)))
        except CommandRefused as refusal:
            if refusal.reason_code == "INVALID_RETURN_DAYS":
                error, status = REFUSALS["INVALID_RETURN_DAYS"], 409
            else:
                error, status = INVALID, 400
        except ValueError:
            error, status = INVALID, 400
        else:
            error, status, _result = _run(request, user, command, REFUSALS)
            if status == 403:
                # The command audited its own denial.
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(reverse("inventory-return-policies") + "?saved=1")
    try:
        org_id = user.organization_id
        categories, items = assignments.current_policies(org_id)
        catalog = list(
            CatalogItem.objects.filter(
                organization_id=org_id,
                kind="INVENTORY",
                tracking_mode__in=("RETURNABLE", "INDIVIDUAL"),
            ).order_by("name", "id")[:CHOICE_LIMIT]
        )
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("return policies unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template, "Return policies unavailable")
    # The categories of property items, and any category that has a policy even if no item has
    # that text any more (renaming a category leaves its policy behind).
    names = sorted({item.category for item in catalog if item.category} | set(categories))
    category_rows = []
    for name in names:
        row = categories.get(name)
        category_rows.append(
            {
                "name": name,
                "policy": row,
                "label": _policy_text(row),
                "revision": row.revision if row else 0,
                "orphaned": not any(item.category == name for item in catalog),
            }
        )
    item_rows = []
    for item in catalog:
        row = items.get(str(item.pk))
        item_rows.append(
            {
                "item": item,
                "policy": row,
                "label": _policy_text(row),
                "revision": row.revision if row else 0,
            }
        )
    return render(
        request,
        template,
        {
            "title": "Return policies",
            "categories": category_rows,
            "items": item_rows,
            "policies": list(POLICY_LABELS.items()),
            "max_days": MAX_RETURN_POLICY_DAYS,
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )


def _policy_text(row):
    if row is None or row.policy == "NONE":
        return "No default"
    if row.policy == "DAYS":
        return f"Return within {row.days} day{'s' if row.days != 1 else ''}"
    return POLICY_LABELS[row.policy]
