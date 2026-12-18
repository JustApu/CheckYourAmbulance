"""Views for eligibility groups, issuance templates, compliance and size preferences
(SPEC 10.13 PROP-13, 10.5 IAZ-2, IAZ-5; issue #618).

Eligibility groups and issuance templates are managed by *inventory settings* at the agency root
and readable by property managers. Entitlement compliance is visible to property managers. Size
preferences are visible and editable only by property managers and the linked person themselves.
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
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import entitlements, stock
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import (
    ISSUANCE_LINE_RETURN_POLICIES,
    CatalogItem,
    CatalogVariant,
    EligibilityGroup,
    EligibilityGroupEvent,
    EligibilityGroupMember,
    IssuanceTemplate,
    IssuanceTemplateEvent,
    IssuanceTemplateLine,
    Recipient,
    SizePreference,
)
from cya.inventory.property import Access as PropertyAccess
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
INVALID_REQUEST = "The request was not valid. Reload the page and try again."

REFUSALS = {
    "INVALID_GROUP_NAME": "Enter a group name of up to 200 characters.",
    "INVALID_TEMPLATE_NAME": "Enter a template name of up to 200 characters.",
    "INVALID_DESCRIPTION": "The description is too long or contains invalid characters.",
    "GROUP_NAME_EXISTS": "Another eligibility group already has that name.",
    "TEMPLATE_NAME_EXISTS": "Another issuance template already has that name.",
    "GROUP_NOT_FOUND": "That eligibility group was not found.",
    "GROUP_INACTIVE": "Activate the eligibility group before adding members.",
    "TEMPLATE_NOT_FOUND": "That issuance template was not found.",
    "LINE_NOT_FOUND": "That template line was not found.",
    "RECIPIENT_NOT_FOUND": "That recipient was not found.",
    "MEMBER_ALREADY_ACTIVE": "That recipient is already in this eligibility group.",
    "MEMBER_NOT_ACTIVE": "That recipient is not an active member of this group.",
    "ITEM_NOT_FOUND": "Choose an active inventory catalog item.",
    "ITEM_INACTIVE": "That catalog item is inactive.",
    "VARIANT_NOT_FOUND": "That variant does not belong to the chosen item.",
    "VARIANT_INACTIVE": "That variant is inactive.",
    "INVALID_QUANTITY_LIMIT": "Enter a quantity limit of at least 1.",
    "INVALID_REPLACEMENT_INTERVAL": "Enter a replacement interval in whole days (1 to 36,500).",
    "INVALID_RETURN_POLICY": "Choose a valid return policy.",
    "INVALID_RETURN_POLICY_DAYS": "Enter return-policy days between 1 and 3,650.",
    "INVALID_NOTES": "Notes are too long or contain invalid characters.",
    "SIZE_PREFERENCE_EMPTY": "Choose a preferred variant or enter a size label.",
    "SIZE_PREFERENCE_FORBIDDEN": "You are not permitted to change these size preferences.",
    "SIZE_PREFERENCE_NOT_FOUND": "That size preference was not found.",
    "INVALID_SIZE_LABEL": "Enter a size label of up to 100 characters.",
    "INVALID_EXCEPTION_TYPE": "Choose a valid exception type.",
    "INVALID_EXTRA_QUANTITY": "Enter a whole extra quantity of at least 1.",
    "REASON_REQUIRED": "Enter a reason for the exception.",
    "INVALID_EXPIRES_ON": "Enter a valid expiration date (YYYY-MM-DD).",
    "EXCEPTION_NOT_FOUND": "That issuance exception was not found.",
    "STALE_REVISION": "Someone else changed this record. Reload the page and try again.",
    "NO_CHANGE": "Nothing was changed.",
    "INVALID_ACTIVE_STATE": INVALID_REQUEST,
}


def _deny(request, user, action):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), action)


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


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


def _can_manage_settings(user):
    return stock.allowed_at_root(user, "inventory_settings")


def _can_view_policies(user):
    return _can_manage_settings(user) or PropertyAccess(user).anywhere("property")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def eligibility_groups(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    template = "inventory/eligibility_groups.html"
    try:
        can_manage = _can_manage_settings(user)
        if not can_manage and not PropertyAccess(user).anywhere("property"):
            return _deny(request, user, "VIEW_ELIGIBILITY_GROUPS")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("eligibility groups unavailable (%s)", type(error).__name__)
        return _unavailable(request, template, "Eligibility groups unavailable")
    error, status = None, 200
    form = {}
    if request.method == "POST":
        if not can_manage:
            return _forbidden(request)
        context = _context(user, _operation_id(request))
        values = {
            "name": request.POST.get("name", ""),
            "description": request.POST.get("description", ""),
        }
        error, refused, _res = _run(
            request, user, lambda: entitlements.create_group(values=values, **context), REFUSALS
        )
        if refused == 403:
            return _forbidden(request)
        if error is None:
            return HttpResponseRedirect(reverse("inventory-eligibility-groups") + "?saved=1")
        status = refused
        form = values
    try:
        groups = list(
            EligibilityGroup.objects.filter(organization_id=user.organization_id).order_by(
                "-active", "name", "id"
            )
        )
    except DatabaseError:
        logger.error("eligibility groups unavailable")
        return _unavailable(request, template, "Eligibility groups unavailable")
    return render(
        request,
        template,
        {
            "title": "Eligibility groups",
            "groups": groups,
            "can_manage": can_manage,
            "error": error,
            "form": form,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )


def _group_command(request, user, group, action):
    context = _context(user, _operation_id(request))
    if action == "update":
        rev = int(request.POST.get("revision", ""))
        values = {
            "name": request.POST.get("name", ""),
            "description": request.POST.get("description", ""),
        }
        return lambda: entitlements.update_group(
            group_id=str(group.pk), revision=rev, values=values, **context
        )
    if action == "set_active":
        rev = int(request.POST.get("revision", ""))
        active = request.POST.get("active")
        if active not in ("1", "0"):
            raise ValueError("invalid active state")
        return lambda: entitlements.set_group_active(
            group_id=str(group.pk), revision=rev, active=active == "1", **context
        )
    if action == "add_member":
        recipient_id = canonical_id(request.POST.get("recipient_id", ""))
        return lambda: entitlements.add_group_member(
            group_id=str(group.pk), recipient_id=recipient_id, **context
        )
    if action == "remove_member":
        recipient_id = canonical_id(request.POST.get("recipient_id", ""))
        return lambda: entitlements.remove_group_member(
            group_id=str(group.pk), recipient_id=recipient_id, **context
        )
    raise CommandRefused("INVALID_ACTION")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def eligibility_group_detail(request, group_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    template = "inventory/eligibility_group_detail.html"
    try:
        can_manage = _can_manage_settings(user)
        if not can_manage and not PropertyAccess(user).anywhere("property"):
            return _deny(request, user, "VIEW_ELIGIBILITY_GROUP")
        gid = canonical_id(group_id)
        group = EligibilityGroup.objects.filter(
            organization_id=user.organization_id, pk=gid
        ).first()
    except ValueError:
        return render(request, "shell/not_found.html", {"title": "Not found"}, status=404)
    except (DatabaseError, AuthorizationUnavailable) as error:
        logger.error("eligibility group detail unavailable (%s)", type(error).__name__)
        return _unavailable(request, template, "Eligibility group unavailable")
    if group is None:
        return render(request, "shell/not_found.html", {"title": "Not found"}, status=404)
    error, status = None, 200
    if request.method == "POST":
        if not can_manage:
            return _forbidden(request)
        action = request.POST.get("action", "")
        try:
            command = _group_command(request, user, group, action)
        except (CommandRefused, TypeError, ValueError):
            error, status = INVALID_REQUEST, 400
        else:
            error, refused, _res = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-eligibility-group", args=[group.pk]) + "?saved=1"
                )
            status = refused
    try:
        members = list(
            EligibilityGroupMember.objects.filter(
                organization_id=user.organization_id, group=group, active=True
            )
            .select_related("recipient")
            .order_by("recipient__name", "id")
        )
        active_recipient_ids = {m.recipient_id for m in members}
        available_recipients = list(
            Recipient.objects.filter(organization_id=user.organization_id, active=True)
            .exclude(pk__in=active_recipient_ids)
            .order_by("name", "id")
        )
        events = list(
            EligibilityGroupEvent.objects.filter(organization_id=user.organization_id, group=group)
            .select_related("actor_user")
            .order_by("-sequence")[:30]
        )
    except DatabaseError:
        logger.error("eligibility group detail unavailable")
        return _unavailable(request, template, "Eligibility group unavailable")
    return render(
        request,
        template,
        {
            "title": group.name,
            "group": group,
            "members": members,
            "available_recipients": available_recipients,
            "events": events,
            "can_manage": can_manage,
            "error": error,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def issuance_templates(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    template = "inventory/issuance_templates.html"
    try:
        can_manage = _can_manage_settings(user)
        if not can_manage and not PropertyAccess(user).anywhere("property"):
            return _deny(request, user, "VIEW_ISSUANCE_TEMPLATES")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("issuance templates unavailable (%s)", type(error).__name__)
        return _unavailable(request, template, "Issuance templates unavailable")
    error, status = None, 200
    form = {}
    if request.method == "POST":
        if not can_manage:
            return _forbidden(request)
        context = _context(user, _operation_id(request))
        values = {
            "name": request.POST.get("name", ""),
            "description": request.POST.get("description", ""),
            "eligibility_group_id": request.POST.get("eligibility_group_id", ""),
        }
        error, refused, _res = _run(
            request, user, lambda: entitlements.create_template(values=values, **context), REFUSALS
        )
        if refused == 403:
            return _forbidden(request)
        if error is None:
            return HttpResponseRedirect(reverse("inventory-issuance-templates") + "?saved=1")
        status = refused
        form = values
    try:
        templates = list(
            IssuanceTemplate.objects.filter(organization_id=user.organization_id)
            .select_related("eligibility_group")
            .order_by("-active", "name", "id")
        )
        groups = list(
            EligibilityGroup.objects.filter(
                organization_id=user.organization_id, active=True
            ).order_by("name", "id")
        )
    except DatabaseError:
        logger.error("issuance templates unavailable")
        return _unavailable(request, template, "Issuance templates unavailable")
    return render(
        request,
        template,
        {
            "title": "Issuance templates",
            "templates": templates,
            "groups": groups,
            "can_manage": can_manage,
            "error": error,
            "form": form,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )


def _line_values(post):
    return {
        "item_id": post.get("item_id", ""),
        "variant_id": post.get("variant_id", ""),
        "required": post.get("required") == "1",
        "quantity_limit": post.get("quantity_limit", "1"),
        "replacement_interval_days": post.get("replacement_interval_days", ""),
        "return_policy": post.get("return_policy", "INHERIT"),
        "return_policy_days": post.get("return_policy_days", ""),
        "notes": post.get("notes", ""),
    }


def _template_command(request, user, tpl, action):
    context = _context(user, _operation_id(request))
    if action == "update":
        rev = int(request.POST.get("revision", ""))
        values = {
            "name": request.POST.get("name", ""),
            "description": request.POST.get("description", ""),
            "eligibility_group_id": request.POST.get("eligibility_group_id", ""),
        }
        return lambda: entitlements.update_template(
            template_id=str(tpl.pk), revision=rev, values=values, **context
        )
    if action == "set_active":
        rev = int(request.POST.get("revision", ""))
        active = request.POST.get("active")
        if active not in ("1", "0"):
            raise ValueError("invalid active state")
        return lambda: entitlements.set_template_active(
            template_id=str(tpl.pk), revision=rev, active=active == "1", **context
        )
    if action == "add_line":
        values = _line_values(request.POST)
        return lambda: entitlements.add_template_line(
            template_id=str(tpl.pk), values=values, **context
        )
    if action == "update_line":
        line_id = canonical_id(request.POST.get("line_id", ""))
        rev = int(request.POST.get("revision", ""))
        values = _line_values(request.POST)
        return lambda: entitlements.update_template_line(
            line_id=line_id, revision=rev, values=values, **context
        )
    if action == "set_line_active":
        line_id = canonical_id(request.POST.get("line_id", ""))
        rev = int(request.POST.get("revision", ""))
        active = request.POST.get("active")
        if active not in ("1", "0"):
            raise ValueError("invalid active state")
        return lambda: entitlements.set_template_line_active(
            line_id=line_id, revision=rev, active=active == "1", **context
        )
    raise CommandRefused("INVALID_ACTION")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def issuance_template_detail(request, template_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    template = "inventory/issuance_template_detail.html"
    try:
        can_manage = _can_manage_settings(user)
        if not can_manage and not PropertyAccess(user).anywhere("property"):
            return _deny(request, user, "VIEW_ISSUANCE_TEMPLATE")
        tid = canonical_id(template_id)
        tpl = (
            IssuanceTemplate.objects.filter(organization_id=user.organization_id, pk=tid)
            .select_related("eligibility_group")
            .first()
        )
    except ValueError:
        return render(request, "shell/not_found.html", {"title": "Not found"}, status=404)
    except (DatabaseError, AuthorizationUnavailable) as error:
        logger.error("issuance template detail unavailable (%s)", type(error).__name__)
        return _unavailable(request, template, "Issuance template unavailable")
    if tpl is None:
        return render(request, "shell/not_found.html", {"title": "Not found"}, status=404)
    error, status = None, 200
    if request.method == "POST":
        if not can_manage:
            return _forbidden(request)
        action = request.POST.get("action", "")
        try:
            command = _template_command(request, user, tpl, action)
        except (CommandRefused, TypeError, ValueError):
            error, status = INVALID_REQUEST, 400
        else:
            error, refused, _res = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-issuance-template", args=[tpl.pk]) + "?saved=1"
                )
            status = refused
    try:
        lines = list(
            IssuanceTemplateLine.objects.filter(organization_id=user.organization_id, template=tpl)
            .select_related("item", "variant")
            .order_by("-active", "item__name", "id")
        )
        groups = list(
            EligibilityGroup.objects.filter(
                organization_id=user.organization_id, active=True
            ).order_by("name", "id")
        )
        items = list(
            CatalogItem.objects.filter(
                organization_id=user.organization_id, kind="INVENTORY", active=True
            ).order_by("name", "id")
        )
        variants = list(
            CatalogVariant.objects.filter(
                organization_id=user.organization_id, item__in=items, active=True
            )
            .select_related("item")
            .order_by("item__name", "internal_id", "id")
        )
        events = list(
            IssuanceTemplateEvent.objects.filter(organization_id=user.organization_id, template=tpl)
            .select_related("actor_user")
            .order_by("-sequence")[:30]
        )
    except DatabaseError:
        logger.error("issuance template detail unavailable")
        return _unavailable(request, template, "Issuance template unavailable")
    return render(
        request,
        template,
        {
            "title": tpl.name,
            "tpl": tpl,
            "lines": lines,
            "groups": groups,
            "items": items,
            "variants": variants,
            "return_policies": ISSUANCE_LINE_RETURN_POLICIES,
            "events": events,
            "can_manage": can_manage,
            "error": error,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def entitlements_overview(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    template = "inventory/entitlements.html"
    try:
        if not PropertyAccess(user).anywhere("property"):
            return _deny(request, user, "VIEW_ENTITLEMENTS")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("entitlements overview unavailable (%s)", type(error).__name__)
        return _unavailable(request, template, "Entitlements unavailable")
    error, status = None, 200
    if request.method == "POST":
        action = request.POST.get("action", "")
        context = _context(user, _operation_id(request))
        try:
            if action == "grant_exception":
                recipient_id = canonical_id(request.POST.get("recipient_id", ""))
                line_id = canonical_id(request.POST.get("line_id", ""))
                exception_type = request.POST.get("exception_type", "")
                extra_quantity = request.POST.get("extra_quantity", "")
                reason = request.POST.get("reason", "")
                expires_on = request.POST.get("expires_on", "")
                command = lambda: entitlements.grant_exception(  # noqa: E731
                    recipient_id=recipient_id,
                    line_id=line_id,
                    exception_type=exception_type,
                    extra_quantity=extra_quantity or None,
                    reason=reason,
                    expires_on=expires_on or None,
                    **context,
                )
            elif action == "revoke_exception":
                exception_id = canonical_id(request.POST.get("exception_id", ""))
                revision = int(request.POST.get("revision", ""))
                command = lambda: entitlements.revoke_exception(  # noqa: E731
                    exception_id=exception_id, revision=revision, **context
                )
            else:
                raise CommandRefused("INVALID_ACTION")
        except (CommandRefused, TypeError, ValueError):
            error, status = INVALID_REQUEST, 400
        else:
            error, refused, _res = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(reverse("inventory-entitlements") + "?saved=1")
            status = refused
    try:
        summary = entitlements.compliance_summary(user.organization_id)
        for row in summary:
            row["evaluations"] = entitlements.recipient_entitlements(
                user.organization_id, row["recipient"], include_size_preferences=True
            )
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("entitlements overview unavailable (%s)", type(error).__name__)
        return _unavailable(request, template, "Entitlements unavailable")
    return render(
        request,
        template,
        {
            "title": "Entitlement compliance",
            "summary": summary,
            "error": error,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def size_preferences(request):
    """Size preferences (PROP-13): visible and editable only by property managers and the
    linked person themselves."""
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    template = "inventory/size_preferences.html"
    try:
        is_manager = PropertyAccess(user).anywhere("property")
        own_recipient = Recipient.objects.filter(
            organization_id=user.organization_id, user=user
        ).first()
        requested_id = (
            request.POST.get("recipient_id") or request.GET.get("recipient") or ""
        ).strip()
        if requested_id:
            rid = canonical_id(requested_id)
            recipient = Recipient.objects.filter(
                organization_id=user.organization_id, pk=rid
            ).first()
            if recipient is None:
                return render(request, "shell/not_found.html", {"title": "Not found"}, status=404)
            if not entitlements.may_view_size_preferences(user, recipient):
                return _deny(request, user, "VIEW_SIZE_PREFERENCES")
        else:
            recipient = own_recipient
    except ValueError:
        return render(request, "shell/not_found.html", {"title": "Not found"}, status=404)
    except (DatabaseError, AuthorizationUnavailable) as error:
        logger.error("size preferences unavailable (%s)", type(error).__name__)
        return _unavailable(request, template, "Size preferences unavailable")

    error, status = None, 200
    if request.method == "POST":
        if recipient is None:
            return _forbidden(request)
        action = request.POST.get("action", "")
        context = _context(user, _operation_id(request))
        try:
            item_id = canonical_id(request.POST.get("item_id", ""))
            if action == "set":
                variant_id = request.POST.get("preferred_variant_id", "")
                size_label = request.POST.get("size_label", "")
                notes = request.POST.get("notes", "")
                command = lambda: entitlements.set_size_preference(  # noqa: E731
                    recipient_id=str(recipient.pk),
                    item_id=item_id,
                    preferred_variant_id=variant_id or None,
                    size_label=size_label,
                    notes=notes,
                    **context,
                )
            elif action == "clear":
                command = lambda: entitlements.clear_size_preference(  # noqa: E731
                    recipient_id=str(recipient.pk),
                    item_id=item_id,
                    **context,
                )
            else:
                raise CommandRefused("INVALID_ACTION")
        except (CommandRefused, TypeError, ValueError):
            error, status = INVALID_REQUEST, 400
        else:
            error, refused, _res = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-size-preferences") + f"?recipient={recipient.pk}&saved=1"
                )
            status = refused
    try:
        recipients = (
            list(
                Recipient.objects.filter(
                    organization_id=user.organization_id, active=True
                ).order_by("name", "id")
            )
            if is_manager
            else ([own_recipient] if own_recipient else [])
        )
        prefs = (
            list(
                SizePreference.objects.filter(
                    organization_id=user.organization_id, recipient=recipient, active=True
                )
                .select_related("item", "preferred_variant")
                .order_by("item__name", "id")
            )
            if recipient is not None
            else []
        )
        items = list(
            CatalogItem.objects.filter(
                organization_id=user.organization_id, kind="INVENTORY", active=True
            ).order_by("name", "id")
        )
        variants = list(
            CatalogVariant.objects.filter(
                organization_id=user.organization_id, item__in=items, active=True
            )
            .select_related("item")
            .order_by("item__name", "internal_id", "id")
        )
    except DatabaseError:
        logger.error("size preferences unavailable")
        return _unavailable(request, template, "Size preferences unavailable")
    return render(
        request,
        template,
        {
            "title": "Size preferences",
            "recipient": recipient,
            "recipients": recipients,
            "is_manager": is_manager,
            "preferences": prefs,
            "items": items,
            "variants": variants,
            "error": error,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )
