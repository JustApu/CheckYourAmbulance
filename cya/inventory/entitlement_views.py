"""Issuance policy and entitlement pages (SPEC 10.13 PROP-13, IAZ-2, IAZ-5; issue #618).

``eligibility-groups/`` and ``issuance-templates/`` need *inventory settings* at the agency root;
a group's members are shown and changed only with *directory* as well (IAZ-2).
``entitlements/`` and a recipient's own entitlements page need *property* somewhere, count only
what the viewer may manage, and say so. ``my-sizes/`` is a person's own size preferences and needs
no grant. Nothing here issues property. Every write goes through cya.inventory.entitlements, which
checks the grant again under its own lock.
"""

import dataclasses
import logging
import uuid
from urllib.parse import urlencode

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandRefused
from cya.inventory import entitlements, stock
from cya.inventory.assignment_views import KIND_LABELS
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.item_labels import ItemChoice, item_label, safe_choice_options
from cya.inventory.models import (
    MAX_ISSUANCE_LINES,
    MAX_ISSUANCE_NAME,
    MAX_ISSUANCE_QUANTITY,
    MAX_ISSUANCE_TEXT,
    MAX_REPLACEMENT_DAYS,
    MAX_RETURN_POLICY_DAYS,
    MAX_SIZE_TEXT,
    CatalogItem,
    CatalogVariant,
    EligibilityGroup,
    IssuanceException,
    IssuanceTemplate,
    IssuanceTemplateLine,
    Recipient,
    SizePreference,
)
from cya.inventory.person_links import person_links
from cya.inventory.property_views import _forbidden, _require
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
CHOICE_LIMIT = 1000
PAGE_SIZE = 100
INVALID = "The request was not valid. Reload the page and try again."
STATUS_LABELS = {
    "MISSING": "Missing",
    "REPLACEMENT_DUE": "May be replaced",
    "OVER": "Over the limit",
    "WAIVED": "Not needed",
    "MET": "Met",
    "OPTIONAL": "May have it",
}
EXCEPTION_LABELS = {
    "EXTRA": "Allow more",
    "WAIVED": "Not needed",
    "EARLY": "Replace early",
}
RETURN_LABELS = {
    "DAYS": "Return after a number of days",
    "INDEFINITE": "Returnable, no date",
    "NEVER_RETURNED": "Never returned",
}
REFUSALS = {
    "INVALID_NAME": f"Enter a name of up to {MAX_ISSUANCE_NAME} characters.",
    "INVALID_DESCRIPTION": f"Enter a description of up to {MAX_ISSUANCE_TEXT:,} characters.",
    "NAME_IN_USE": "Another active one already has this name.",
    "NO_CHANGE": "Nothing was changed.",
    "STALE_REVISION": "Someone else changed this. Reload the page and try again.",
    "GROUP_NOT_FOUND": "That group was not found.",
    "GROUP_INACTIVE": "That group is inactive.",
    "TEMPLATE_NOT_FOUND": "That template was not found, or is inactive.",
    "RECIPIENT_NOT_FOUND": "That recipient was not found.",
    "RECIPIENT_INACTIVE": "That recipient is inactive.",
    "ITEM_NOT_FOUND": "That catalog item was not found.",
    "ITEM_NOT_ASSIGNABLE": "Only a returnable or individually tracked item can be listed.",
    "VARIANT_NOT_FOUND": "That variant was not found.",
    "ITEM_LISTED_TWICE": "That item is already listed.",
    "TOO_MANY_LINES": f"A template lists up to {MAX_ISSUANCE_LINES} items.",
    "INVALID_QUANTITY": f"Enter a quantity from 1 to {MAX_ISSUANCE_QUANTITY:,}.",
    "INVALID_REPLACEMENT": (
        f"Enter the replacement interval as 1 to {MAX_REPLACEMENT_DAYS:,} days, or leave it empty."
    ),
    "INVALID_RETURN_POLICY": (
        f"For a number of days, enter 1 to {MAX_RETURN_POLICY_DAYS:,}. Otherwise leave it empty."
    ),
    "LINE_NOT_FOUND": "The template no longer lists that item.",
    "LINE_OPTIONAL": "An optional item is never needed, so there is nothing to waive.",
    "NO_REPLACEMENT_INTERVAL": "That item has no replacement interval.",
    "INVALID_ENDS_ON": "Enter the last day as today or later, or leave it empty.",
    "REASON_REQUIRED": f"Give a reason of up to {MAX_ISSUANCE_TEXT:,} characters.",
    "EXCEPTION_NOT_FOUND": "That exception was not found.",
    "EXCEPTION_REVOKED": "That exception was already ended.",
    "INVALID_SIZE": f"Choose a variant or enter a size of up to {MAX_SIZE_TEXT} characters.",
}


def _unavailable(request, template):
    return render(
        request,
        template,
        {
            "title": "Issuance policies unavailable",
            "error": "This page could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _settings_user(request, template):
    """The user who may set policies up, or the response to send instead."""
    user = request.cya_user
    if user is None:
        return None, sign_in_redirect(request)
    try:
        allowed = stock.allowed_at_root(user, "inventory_settings")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("issuance policy access unavailable (%s)", type(failure).__name__)
        return None, _unavailable(request, template)
    if not allowed:
        from cya.shell import navigation
        from cya.shell.views import deny_section

        roles = navigation.roles_for(user)
        return None, deny_section(request, user, roles, "MANAGE_ISSUANCE_POLICIES")
    return user, None


def _post(request, user, make):
    """Run the command a form posted: ``(error, status, result, response)``."""
    try:
        command = make(request.POST, _context(user, _operation_id(request)))
    except CommandRefused as refusal:
        return REFUSALS.get(refusal.reason_code, INVALID), 409, None, None
    except ValueError:
        return INVALID, 400, None, None
    error, status, result = _run(request, user, command, REFUSALS)
    return error, status, result, (_forbidden(request) if status == 403 else None)


def _id(value):
    return str(uuid.UUID((value or "").strip()))


def _optional_id(value):
    return _id(value) if (value or "").strip() else None


def _number(value, code):
    try:
        return int((value or "").strip())
    except ValueError:
        raise CommandRefused(code) from None


def _optional_number(value, code):
    return _number(value, code) if (value or "").strip() else None


def _item_choice(value):
    item, _separator, variant = (value or "").partition(":")
    return _id(item), _optional_id(variant)


def _item_choices(org_id):
    """Active property items, each as a whole and by active variant."""
    items = list(
        CatalogItem.objects.filter(
            organization_id=org_id,
            kind="INVENTORY",
            tracking_mode__in=entitlements.PROPERTY_MODES,
            active=True,
        ).order_by("name", "id")[:CHOICE_LIMIT]
    )
    variants = {}
    for row in CatalogVariant.objects.filter(
        organization_id=org_id, item__in=items, active=True
    ).order_by("internal_id", "id"):
        variants.setdefault(row.item_id, []).append(row)
    choices = []
    for item in items:
        choices.append(
            ItemChoice(str(item.pk), item, suffix="any variant")
            if item.pk in variants
            else ItemChoice(str(item.pk), item)
        )
        choices.extend(
            ItemChoice(f"{item.pk}:{row.pk}", item, row) for row in variants.get(item.pk, ())
        )
    return safe_choice_options(choices)


def _subject(row):
    return item_label(row)


def _sorted(rows):
    return sorted(rows.values(), key=lambda row: (not row.active, row.name.casefold(), row.key))


def _limits():
    return {
        "max_name": MAX_ISSUANCE_NAME,
        "max_text": MAX_ISSUANCE_TEXT,
        "max_quantity": MAX_ISSUANCE_QUANTITY,
        "max_replacement": MAX_REPLACEMENT_DAYS,
        "max_return": MAX_RETURN_POLICY_DAYS,
        "max_size": MAX_SIZE_TEXT,
    }


# Groups ---------------------------------------------------------------------------------------


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def group_list(request):
    template = "inventory/eligibility_groups.html"
    user, response = _settings_user(request, template)
    if response is not None:
        return response
    error = status = None
    if request.method == "POST":
        error, status, result, response = _post(
            request,
            user,
            lambda post, context: (
                lambda: entitlements.set_group(
                    revision=0,
                    name=post.get("name", ""),
                    description=post.get("description", ""),
                    **context,
                )
            ),
        )
        if response is not None:
            return response
        if error is None:
            target = reverse("inventory-eligibility-group", args=[result.body["group_id"]])
            return HttpResponseRedirect(target + "?saved=1")
    try:
        groups = _sorted(entitlements.groups_of(user.organization_id))
        counts = {}
        for (group, _recipient), row in entitlements.memberships(user.organization_id).items():
            if row.member and row.recipient.active:
                counts[group] = counts.get(group, 0) + 1
        for group in groups:
            group.members = counts.get(group.key, 0)
    except DatabaseError as failure:
        logger.error("eligibility groups unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": "Eligibility groups",
            "groups": groups,
            "form": request.POST if error else {},
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **_limits(),
        },
        status=status or 200,
    )


def _group_command(post, context, group_id):
    action = post.get("action", "")
    if action in ("add", "remove"):
        recipient_id = _id(post.get("recipient_id"))
        return lambda: entitlements.set_member(
            group_id=group_id, recipient_id=recipient_id, member=action == "add", **context
        )
    if action != "save":
        raise ValueError("unknown action")
    revision = int(post.get("revision", ""))
    return lambda: entitlements.set_group(
        group_id=group_id,
        revision=revision,
        name=post.get("name", ""),
        description=post.get("description", ""),
        active="active" in post,
        **context,
    )


def _versions(model, org_id, key):
    """A group's or template's versions, newest first."""
    return list(
        (
            model.objects.filter(organization_id=org_id, pk=key, series__isnull=True)
            | model.objects.filter(organization_id=org_id, series_id=key)
        )
        .select_related("actor_user")
        .order_by("-revision")
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def group_detail(request, group_id):
    template = "inventory/eligibility_group.html"
    user, response = _settings_user(request, template)
    if response is not None:
        return response
    org_id = user.organization_id
    try:
        group_id = _id(group_id)
    except ValueError:
        raise Http404 from None
    error = status = None
    try:
        versions = _versions(EligibilityGroup, org_id, group_id)
        if not versions:
            raise Http404
        if request.method == "POST":
            error, status, _result, response = _post(
                request, user, lambda post, context: _group_command(post, context, group_id)
            )
            if response is not None:
                return response
            if error is None:
                target = reverse("inventory-eligibility-group", args=[group_id])
                return HttpResponseRedirect(target + "?saved=1")
            versions = _versions(EligibilityGroup, org_id, group_id)
        # Names come from the recipient directory, which has its own permission (IAZ-2, PROP-4).
        may_see_people = stock.allowed_at_root(user, "directory")
        rows = (
            entitlements.memberships(org_id, group_id=group_id).values() if may_see_people else ()
        )
        members = sorted(
            (row.recipient for row in rows if row.member),
            key=lambda row: (row.name.casefold(), str(row.pk)),
        )
        others = []
        if may_see_people:
            found = Recipient.objects.filter(organization_id=org_id, active=True).exclude(
                pk__in=[row.pk for row in members]
            )
            others = list(found.order_by("name", "id")[:CHOICE_LIMIT])
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("eligibility group unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": versions[0].name,
            "group": versions[0],
            "versions": versions,
            "may_see_people": may_see_people,
            "members": members,
            "others": others,
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **_limits(),
        },
        status=status or 200,
    )


# Templates ------------------------------------------------------------------------------------


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def template_list(request):
    template = "inventory/issuance_templates.html"
    user, response = _settings_user(request, template)
    if response is not None:
        return response
    org_id = user.organization_id
    error = status = None
    if request.method == "POST":

        def make(post, context):
            group_id = _optional_id(post.get("group_id"))
            return lambda: entitlements.set_template(
                revision=0,
                name=post.get("name", ""),
                description=post.get("description", ""),
                group_id=group_id,
                lines=[],
                **context,
            )

        error, status, result, response = _post(request, user, make)
        if response is not None:
            return response
        if error is None:
            target = reverse("inventory-issuance-template", args=[result.body["template_id"]])
            return HttpResponseRedirect(target + "?saved=1")
    try:
        groups = entitlements.groups_of(org_id)
        templates = _sorted(entitlements.templates_of(org_id))
        counts = {}
        for pk in IssuanceTemplateLine.objects.filter(
            organization_id=org_id, template__in=[row.pk for row in templates]
        ).values_list("template_id", flat=True):
            counts[pk] = counts.get(pk, 0) + 1
        for row in templates:
            row.group_name = groups[str(row.group_id)].name if row.group_id else "Everyone"
            row.count = counts.get(row.pk, 0)
    except DatabaseError as failure:
        logger.error("issuance templates unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": "Issuance templates",
            "templates": templates,
            "groups": [row for row in _sorted(groups) if row.active],
            "form": request.POST if error else {},
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **_limits(),
        },
        status=status or 200,
    )


def _template_command(post, context, org_id, template_id):
    """The next version a form asks for. It starts from the version the form was made from, so
    sending the same form again asks for the same thing."""
    revision = int(post.get("revision", ""))
    base = next(
        (
            row
            for row in _versions(IssuanceTemplate, org_id, template_id)
            if row.revision == revision
        ),
        None,
    )
    if base is None:
        raise CommandRefused("STALE_REVISION")
    values = {
        "name": base.name,
        "description": base.description,
        "group_id": None if base.group_id is None else str(base.group_id),
        "active": base.active,
        "lines": entitlements.lines_as_specs(base),
    }
    action = post.get("action", "")
    if action == "save":
        values |= {
            "name": post.get("name", ""),
            "description": post.get("description", ""),
            "group_id": _optional_id(post.get("group_id")),
            "active": "active" in post,
        }
    elif action in ("add_line", "change_line"):
        terms = {
            "required": post.get("required") == "1",
            "quantity": _number(post.get("quantity"), "INVALID_QUANTITY"),
            "replacement_days": _optional_number(
                post.get("replacement_days"), "INVALID_REPLACEMENT"
            ),
            "return_policy": post.get("return_policy", "") or None,
            "return_days": _optional_number(post.get("return_days"), "INVALID_RETURN_POLICY"),
        }
        if action == "add_line":
            item_id, variant_id = _item_choice(post.get("item"))
            values["lines"].append(
                entitlements.LineSpec(item_id=item_id, variant_id=variant_id, **terms)
            )
        else:
            place = _line_place(post, values["lines"])
            values["lines"][place] = dataclasses.replace(values["lines"][place], **terms)
    elif action == "remove_line":
        del values["lines"][_line_place(post, values["lines"])]
    else:
        raise ValueError("unknown action")
    return lambda: entitlements.set_template(
        template_id=template_id, revision=revision, **values, **context
    )


def _line_place(post, lines):
    number = int(post.get("line_number", ""))
    if not 1 <= number <= len(lines):
        raise ValueError("unknown line")
    return number - 1


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def template_detail(request, template_id):
    template = "inventory/issuance_template.html"
    user, response = _settings_user(request, template)
    if response is not None:
        return response
    org_id = user.organization_id
    try:
        template_id = _id(template_id)
    except ValueError:
        raise Http404 from None
    error = status = None
    try:
        versions = _versions(IssuanceTemplate, org_id, template_id)
        if not versions:
            raise Http404
        if request.method == "POST":
            error, status, _result, response = _post(
                request,
                user,
                lambda post, context: _template_command(post, context, org_id, template_id),
            )
            if response is not None:
                return response
            if error is None:
                target = reverse("inventory-issuance-template", args=[template_id])
                return HttpResponseRedirect(target + "?saved=1")
            versions = _versions(IssuanceTemplate, org_id, template_id)
        current = versions[0]
        lines = list(current.lines.select_related("item", "variant").order_by("line_number"))
        for line in lines:
            line.subject = _subject(line)
        groups = [
            row
            for row in _sorted(entitlements.groups_of(org_id))
            if row.active or row.key == str(current.group_id)
        ]
        choices, ambiguous_choices = _item_choices(org_id)
    except DatabaseError as failure:
        logger.error("issuance template unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": current.name,
            "template": current,
            "group_key": str(current.group_id or ""),
            "versions": versions,
            "lines": lines,
            "groups": groups,
            "items": choices,
            "ambiguous_choices": ambiguous_choices,
            "return_policies": list(RETURN_LABELS.items()),
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **_limits(),
        },
        status=status or 200,
    )


# Entitlements ---------------------------------------------------------------------------------


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def entitlement_list(request):
    """Compliance with the templates: each active recipient's lines, counted by status."""
    template = "inventory/entitlements.html"
    user, access, response = _require(request, template)
    if response is not None:
        return response
    try:
        offset = min(max(0, int(request.GET.get("offset", "0"))), 1_000_000)
    except ValueError:
        offset = 0
    query = request.GET.get("q", "").strip()[:100]
    try:
        people = Recipient.objects.filter(organization_id=user.organization_id, active=True)
        if query:
            people = people.filter(name__icontains=query)
        people = list(people.order_by("name", "id")[offset : offset + PAGE_SIZE + 1])
        shown = people[:PAGE_SIZE]
        book = entitlements.Book(
            user.organization, access, recipient_ids=[person.pk for person in shown]
        )
        rows = []
        for person in shown:
            found = book.of(person)
            counts = [
                (label, sum(row.status == status for row in found))
                for status, label in STATUS_LABELS.items()
                if status not in ("MET", "OPTIONAL")
            ]
            rows.append(
                {
                    "recipient": person,
                    "templates": sorted({row.template.name for row in found}),
                    "counts": counts,
                    "complies": bool(found) and not any(row.missing for row in found),
                }
            )
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("entitlements unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": "Entitlements",
            "rows": rows,
            "columns": [
                label for key, label in STATUS_LABELS.items() if key not in ("MET", "OPTIONAL")
            ],
            "any_template": bool(book.templates),
            "query": query,
            "more": len(people) > PAGE_SIZE,
            "offset": offset,
            "next_offset": offset + PAGE_SIZE,
            "previous_offset": max(0, offset - PAGE_SIZE),
        },
    )


def _size_command(post, context, recipient_id):
    item_id = _id(post.get("item_id"))
    revision = int(post.get("revision", ""))
    variant_id = _optional_id(post.get("variant_id"))
    return lambda: entitlements.set_size(
        recipient_id=recipient_id,
        item_id=item_id,
        revision=revision,
        variant_id=variant_id,
        size="" if variant_id else post.get("size", ""),
        **context,
    )


def _recipient_command(post, context, recipient_id):
    action = post.get("action", "")
    if action == "size":
        return _size_command(post, context, recipient_id)
    reason = post.get("reason", "")
    if action == "revoke":
        exception_id = _id(post.get("exception_id"))
        return lambda: entitlements.revoke_exception(
            exception_id=exception_id, reason=reason, **context
        )
    if action != "grant":
        raise ValueError("unknown action")
    template_id, _separator, subject = post.get("line", "").partition(":")
    item_id, variant_id = _item_choice(subject)
    values = {
        "template_id": _id(template_id),
        "item_id": item_id,
        "variant_id": variant_id,
        "kind": post.get("kind", ""),
        "quantity": _optional_number(post.get("quantity"), "INVALID_QUANTITY"),
        "ends_on": post.get("ends_on", "").strip() or None,
    }
    return lambda: entitlements.grant_exception(
        recipient_id=recipient_id, reason=reason, **values, **context
    )


def _sizes(org_id, recipient, items):
    """Each item with the recipient's preference and its active variants, for the size forms."""
    held = {
        row.item_id: row
        for row in SizePreference.objects.filter(
            organization_id=org_id, recipient=recipient
        ).select_related("item", "variant")
    }
    items = {item.pk: item for item in items} | {pk: row.item for pk, row in held.items()}
    variants = {}
    for row in CatalogVariant.objects.filter(
        organization_id=org_id, item_id__in=list(items)
    ).order_by("internal_id", "id"):
        chosen = held.get(row.item_id)
        if row.active or (chosen is not None and chosen.variant_id == row.pk):
            variants.setdefault(row.item_id, []).append(row)
    return [
        {"item": item, "preference": held.get(pk), "variants": variants.get(pk, [])}
        for pk, item in sorted(items.items(), key=lambda pair: (pair[1].name.casefold(), pair[0]))
    ]


def _describe(row, recipient, today):
    """What the page shows of one entitlement, with where to go to issue it."""
    row.subject = _subject(row.line)
    row.status_label = STATUS_LABELS[row.status]
    terms = row.terms(today)
    row.terms_text = ""
    if terms is not None:
        kind, expected = terms
        row.terms_text = KIND_LABELS[kind] + (f", due {expected.isoformat()}" if expected else "")
    row.key = f"{row.template.key}:{row.line.item_id}:{row.line.variant_id or ''}"
    row.link = None
    if row.suggested and recipient.active and row.line.item.active:
        item = row.line.item
        query = {"q": item.name}
        if item.tracking_mode == "RETURNABLE":
            chosen = f"{item.pk}:{row.variant.pk}" if row.variant else str(item.pk)
            query = {"item": chosen, "recipient": recipient.pk, "quantity": row.suggested}
        row.link = reverse("inventory-property") + "?" + urlencode(query)
    return row


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def recipient_entitlements(request, recipient_id):
    template = "inventory/recipient_entitlements.html"
    user, access, response = _require(request, template)
    if response is not None:
        return response
    org_id = user.organization_id
    error = status = None
    try:
        recipient = (
            Recipient.objects.filter(organization_id=org_id, pk=_id(recipient_id))
            .select_related("organization")
            .first()
        )
    except ValueError:
        raise Http404 from None
    except DatabaseError as failure:
        logger.error("recipient entitlements unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    if recipient is None:
        raise Http404
    if request.method == "POST":
        error, status, _result, response = _post(
            request,
            user,
            lambda post, context: _recipient_command(post, context, str(recipient.pk)),
        )
        if response is not None:
            return response
        if error is None:
            target = reverse("inventory-recipient-entitlements", args=[recipient.pk])
            return HttpResponseRedirect(target + "?saved=1")
    try:
        today = stock.agency_today(user.organization)
        rows = [
            _describe(row, recipient, today)
            for row in entitlements.entitlements_of(user, recipient, access)
        ]
        names = {key: row.name for key, row in entitlements.templates_of(org_id).items()}
        exceptions = list(
            IssuanceException.objects.filter(
                organization_id=org_id, recipient=recipient, grant__isnull=True
            )
            .select_related("item", "variant", "actor_user", "revocation", "revocation__actor_user")
            .order_by("-recorded_at", "-id")[:PAGE_SIZE]
        )
        for row in exceptions:
            row.subject = _subject(row)
            row.kind_label = EXCEPTION_LABELS[row.kind]
            row.template_name = names[str(row.template_id)]
            row.revoked = getattr(row, "revocation", None)
            row.ended = row.ends_on is not None and row.ends_on < today
        sizes = _sizes(org_id, recipient, [row.line.item for row in rows])
        links = person_links(user, access, recipient, "inventory-recipient-entitlements")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("recipient entitlements unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": f"Entitlements of {recipient.name}",
            "person_links": links,
            "recipient": recipient,
            "rows": rows,
            "exceptions": exceptions,
            "exception_kinds": list(EXCEPTION_LABELS.items()),
            "sizes": sizes,
            "today": today,
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **_limits(),
        },
        status=status or 200,
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def my_sizes(request):
    """The signed-in person's own size preferences, for the items their templates list."""
    template = "inventory/my_sizes.html"
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error = status = None
    try:
        recipient = Recipient.objects.filter(
            organization_id=user.organization_id, user=user
        ).first()
    except DatabaseError as failure:
        logger.error("size preferences unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    if request.method == "POST":
        if recipient is None:
            return _forbidden(request)
        error, status, _result, response = _post(
            request,
            user,
            lambda post, context: _size_command(post, context, str(recipient.pk)),
        )
        if response is not None:
            return response
        if error is None:
            return HttpResponseRedirect(reverse("inventory-my-sizes") + "?saved=1")
    try:
        sizes = []
        if recipient is not None:
            items = entitlements.items_for(user.organization_id, recipient)
            sizes = _sizes(user.organization_id, recipient, items)
    except DatabaseError as failure:
        logger.error("size preferences unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": "My sizes",
            "recipient": recipient,
            "sizes": sizes,
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **_limits(),
        },
        status=status or 200,
    )
