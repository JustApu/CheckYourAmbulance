"""The Purchasing start page and the setup of the agency's lists (SPEC 20.0.0 PAL-1, PAL-4)."""

import logging

from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict
from cya.purchasing import lists, references
from cya.purchasing.access import user_groups
from cya.purchasing.models import (
    CATEGORY,
    COST_CENTER,
    LOCATION,
    MAX_ADDRESS,
    MAX_DEPTH,
    MAX_NAME,
    PROJECT,
)
from cya.shell import navigation
from cya.shell.views import deny_section

logger = logging.getLogger(__name__)

UNAVAILABLE = "The change could not be confirmed. Reload the page before trying again."
# A purchasing location's link when the form keeps it as it is.
KEEP = "keep"
# kind: (its address, plural, singular, what it is for)
LISTS = {
    CATEGORY: ("categories", "Categories", "category", "What kind of thing is bought."),
    COST_CENTER: (
        "cost-centers",
        "Cost centers",
        "cost center",
        "Which part of the agency a purchase is for.",
    ),
    PROJECT: ("projects", "Projects", "project", "An event, a grant or other work with an end."),
    LOCATION: (
        "locations",
        "Purchasing locations",
        "purchasing location",
        "The agency's own places, each with a delivery address.",
    ),
}
KINDS = {slug: kind for kind, (slug, *_words) in LISTS.items()}
FIELD_ERRORS = {
    "name": f"Enter a name of at most {MAX_NAME} characters.",
    "address": f"Enter the delivery address, at most {MAX_ADDRESS} characters.",
    "parent": "Choose a value from the list.",
    "storage_location": "Choose a storage location from the list.",
}
REFUSALS = {
    "INVALID_VALUE": "Check the form and try again.",
    "NAME_IN_USE": "Another value in the same place already has this name. Choose another name.",
    "PARENT_NOT_FOUND": "The value to put it under no longer exists. Choose another.",
    "PARENT_RETIRED": "The value it is under is retired. Restore that one first, or choose another.",
    "PARENT_BENEATH": "A value cannot be put under itself or under one that is beneath it.",
    "TOO_DEEP": f"A list has at most {MAX_DEPTH} levels. Put it under a higher value.",
    "LIST_FULL": f"A list has at most {lists.MAX_ACTIVE} values in use. Retire one first.",
    "VALUES_BENEATH": "Values under this one are still in use. Retire them first.",
    "VALUE_RETIRED": "This value is retired. Restore it before changing it.",
    "STALE_VALUE": "Someone else changed this value. Reload the page to see it.",
    "VALUE_NOT_FOUND": "This value no longer exists.",
    "NO_CHANGE": "Nothing is different from what is saved.",
    "NO_INVENTORY": "The agency does not have Inventory, so the storage location cannot change.",
    "STORAGE_LOCATION_NOT_FOUND": (
        "This storage location is not in use, or you may not see it. Choose another."
    ),
}
CONFLICTS = {
    "STALE_VALUE",
    "VALUE_RETIRED",
    "VALUES_BENEATH",
    "PARENT_NOT_FOUND",
    "PARENT_RETIRED",
    "NAME_IN_USE",
    "LIST_FULL",
    "NO_CHANGE",
    "NO_INVENTORY",
}
EVENTS = {
    "CREATED": "Added",
    "CHANGED": "Changed",
    "RETIRED": "Retired",
    "RESTORED": "Restored",
}


def _open(request, group):
    """(user, groups, None), or (None, None, the response) for someone without the group."""
    user = request.cya_user
    if user is None:
        return None, None, sign_in_redirect(request)
    groups = user_groups(user)
    if group not in groups:
        roles = navigation.roles_for(user)
        return None, None, deny_section(request, user, roles, f"{group}_PURCHASING".upper())
    return user, groups, None


def _navigation(groups, current):
    pages = [("", "Overview", reverse("purchasing"))]
    if lists.GROUP in groups:
        pages += [
            (kind, plural, reverse("purchasing-list", args=[slug]))
            for kind, (slug, plural, *_words) in LISTS.items()
        ]
    return {
        "label": "Purchasing",
        "workspaces": [
            {"label": label, "url": url, "current": key == current, "exact": key == current}
            for key, label, url in pages
        ],
    }


def _page(request, template, groups, context, *, status=200, current=""):
    context = {
        "cya_module_nav": _navigation(groups, current),
        "saved": request.method == "GET" and request.GET.get("saved") == "1",
        **context,
    }
    return render(request, f"purchasing/{template}.html", context, status=status)


def _refusal(refusal):
    code, field = refusal.reason_code, getattr(refusal, "field", None)
    text = FIELD_ERRORS.get(field) if code == "INVALID_VALUE" else None
    status = 409 if code in CONFLICTS else 400
    return status, text or REFUSALS.get(code, REFUSALS["INVALID_VALUE"]), field


def _save(request, user, command, **values):
    """Run one change. (result, None), or (None, (status, message, the field at fault))."""
    operation_id = admin_pages.operation_id_from(request)
    if operation_id is None:
        return None, (400, REFUSALS["INVALID_VALUE"], None)
    ids = {**admin_pages.context_ids(user), "operation_id": operation_id}
    try:
        result = command(**values, **ids)
    except CommandRefused as refusal:
        return None, _refusal(refusal)
    except OperationConflict:
        return None, (409, REFUSALS["INVALID_VALUE"], None)
    except admin_pages.UNAVAILABLE as error:
        logger.error("purchasing change unavailable (%s)", type(error).__name__)
        return None, (503, UNAVAILABLE, None)
    if result.operation_reused:
        return None, (409, REFUSALS["INVALID_VALUE"], None)
    return result.body, None


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _revision(request):
    value = request.POST.get("revision", "")
    return int(value) if value.isascii() and value.isdigit() and len(value) < 10 else -1


@never_cache
@require_GET
def home(request):
    """What is here before requests and orders exist (issues #627 and #629): the lists."""
    user, groups, refused = _open(request, "view")
    if refused:
        return refused
    rows = []
    if lists.GROUP in groups:
        values = lists.current_values(str(user.organization_id)).values()
        rows = [
            {
                "label": plural,
                "about": about,
                "url": reverse("purchasing-list", args=[slug]),
                "count": sum(value.active and value.kind == kind for value in values),
            }
            for kind, (slug, plural, _singular, about) in LISTS.items()
        ]
    return _page(request, "home", groups, {"title": "Purchasing", "top": True, "lists": rows})


def _kind(slug):
    if slug not in KINDS:
        raise Http404
    return KINDS[slug]


@never_cache
@require_GET
def value_list(request, kind):
    user, groups, refused = _open(request, lists.GROUP)
    if refused:
        return refused
    kind = _kind(kind)
    slug, plural, singular, about = LISTS[kind]
    values = list(lists.current_values(str(user.organization_id), kind).values())
    context = {
        "title": plural,
        "top": True,
        "singular": singular,
        "about": about,
        "is_location": kind == LOCATION,
        "in_use": [value for value in values if value.active],
        "retired": [value for value in values if not value.active],
        "new_url": reverse("purchasing-value-new", args=[slug]),
    }
    return _page(request, "list", groups, context, current=kind)


def _read(request, prior=None):
    """What the form says, as a ValueText; the command checks it."""
    storage = request.POST.get("storage_location", "")
    if storage == KEEP and prior:
        storage = prior.text.storage_location_id
    return lists.ValueText(
        name=request.POST.get("name", ""),
        parent_id=request.POST.get("parent") or None,
        address=request.POST.get("address", ""),
        storage_location_id=storage or None,
    )


def _storage_choice(user, value):
    """How the form offers the storage location of a purchasing location (PAL-4, PLK-3).

    The page never says which location is linked to someone who may not see it, or while the
    agency does not have Inventory.
    """
    linked = value.text.storage_location_id if value else None
    if not references.storage_available():
        return {"kept": "module" if linked else None, "options": None}
    options = references.storage_locations(user)
    hidden = linked is not None and linked not in options
    return {"kept": "hidden" if hidden else None, "options": options.items()}


def _value_form(request, user, groups, kind, context, failed, value=None):
    """The one form of a value, with what was typed when it was refused."""
    status, error, field = failed or (200, None, None)
    values = lists.current_values(str(user.organization_id), kind)
    own = lists.beneath(values, value.id) if value else ()
    storage = _storage_choice(user, value) if kind == LOCATION else None
    if failed and "name" in request.POST:
        form = {
            name: request.POST.get(name, "")
            for name in ("name", "parent", "address", "storage_location")
        }
    else:
        text = value.text if value else lists.ValueText("")
        form = {
            "name": text.name,
            "parent": text.parent_id or "",
            "address": text.address,
            "storage_location": KEEP
            if storage and storage["kept"]
            else text.storage_location_id or "",
        }
    context = {
        "form": form,
        "parents": [other for other in values.values() if other.active and other.id not in own],
        "is_location": kind == LOCATION,
        "storage": storage,
        "keep": KEEP,
        "max_name": MAX_NAME,
        "max_address": MAX_ADDRESS,
        "error": error,
        "error_field": field,
        "operation_id": admin_pages.new_operation_id(),
        "back": reverse("purchasing-list", args=[LISTS[kind][0]]),
        "back_label": LISTS[kind][1],
        "singular": LISTS[kind][2],
        **context,
    }
    return _page(request, "value", groups, context, status=status, current=kind)


@never_cache
@require_http_methods(["GET", "POST"])
def new_value(request, kind):
    user, groups, refused = _open(request, lists.GROUP)
    if refused:
        return refused
    kind, failed = _kind(kind), None
    slug, _plural, singular, _about = LISTS[kind]
    if request.method == "POST":
        try:
            body, failed = _save(request, user, lists.create_value, kind=kind, text=_read(request))
        except CommandDenied:
            return _forbidden(request)
        if body is not None:
            return HttpResponseRedirect(reverse("purchasing-list", args=[slug]) + "?saved=1")
    context = {"title": f"Add a {singular}", "submit": f"Add the {singular}"}
    return _value_form(request, user, groups, kind, context, failed)


def _change(request, user, value):
    """Run what the page's form asks for: a change, retiring the value, or restoring it."""
    values = {"value_id": value.id, "expected_revision": _revision(request)}
    stage = request.POST.get("stage", "")
    if stage == "retire":
        return _save(request, user, lists.retire_value, **values)
    if stage == "restore":
        return _save(request, user, lists.restore_value, **values)
    return _save(request, user, lists.change_value, text=_read(request, value), **values)


def _history(user, value_id, values):
    rows = lists.history(str(user.organization_id), value_id)
    return [
        {
            "row": row,
            "event": EVENTS[row.event],
            "who": row.actor_user.display_name or row.actor_user.email,
            # Where it stood then, by the name that value has now.
            "under": values[str(row.parent_id)].path if row.parent_id else "",
        }
        for row in rows
    ]


@never_cache
@require_http_methods(["GET", "POST"])
def value(request, value_id):
    """Change one value, retire or restore it, and see what it said before."""
    user, groups, refused = _open(request, lists.GROUP)
    if refused:
        return refused
    value_id, failed = str(value_id), None
    found = lists.current_values(str(user.organization_id)).get(value_id)
    if found is None:
        raise Http404
    if request.method == "POST":
        try:
            body, failed = _change(request, user, found)
        except CommandDenied:
            return _forbidden(request)
        if body is not None:
            url = reverse("purchasing-value", args=[value_id])
            return HttpResponseRedirect(f"{url}?saved=1")
    values = lists.current_values(str(user.organization_id), found.kind)
    found = values[value_id]
    context = {
        "title": found.path,
        "value": found,
        # After a refusal the page keeps the revision it was opened with.
        "revision": _revision(request) if failed else found.revision,
        "active_operation_id": admin_pages.new_operation_id(),
        "submit": "Save the change",
        "history": _history(user, value_id, values),
    }
    return _value_form(request, user, groups, found.kind, context, failed, value=found)
