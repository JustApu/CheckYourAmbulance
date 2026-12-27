"""Supplier directory pages (SPEC 10.6 CAT-8, issue #582).

Both pages need the agency-wide catalog grant (IAZ-2); a refusal is audited (section 3.4).
The receiving page (MOV-1) may also add a supplier, with the same catalog grant (CAT-8).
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

from cya.accounts.returns import sign_in_redirect
from cya.core.audit_commands import CommandRefused
from cya.inventory import suppliers
from cya.inventory.catalog_views import (
    _active,
    _allowed,
    _context,
    _operation_id,
    _run,
    _Unavailable,
    history_offset,
    history_page,
    recorded_values,
)
from cya.inventory.models import CatalogSupplierItem, Supplier, SupplierEvent
from cya.routing.modules import (
    INVENTORY,
    MAINTENANCE,
    SUPPLIER_DIRECTORY,
    module_is_subscribed,
    require_module,
)

logger = logging.getLogger(__name__)


def _shown_snapshot(snapshot):
    """An event's record as the history shows it: the matching key is derived from the name and
    is not shown (snapshots from issue #675 on carry it; older ones do not). The service vendor mark
    is shown only where maintenance is used, as its box is."""
    if not isinstance(snapshot, dict):
        return snapshot
    hidden = {"name_key"} if module_is_subscribed(MAINTENANCE) else {"name_key", suppliers.VENDOR}
    return {key: value for key, value in snapshot.items() if key not in hidden}


PAGE_SIZE = 100
EVENT_LABELS = {
    "CREATED": "Supplier added",
    "UPDATED": "Supplier changed",
    "DEACTIVATED": "Supplier made inactive",
    "REACTIVATED": "Supplier made active",
}
REFUSALS = {
    "SUPPLIER_NAME_EXISTS": "Another supplier already has that name.",
    "INVALID_SUPPLIER_NAME": "Enter a supplier name of up to 200 characters.",
    "INVALID_SUPPLIER_EMAIL": "Enter a valid email address, or leave it blank.",
    "INVALID_SUPPLIER_WEBSITE": "Enter a website starting with https:// or http://, or leave it blank.",
    "INVALID_SUPPLIER_PHONE": "Enter a phone number of up to 40 characters.",
    "INVALID_SUPPLIER_SUPPLIER_TYPE": "Enter a type of up to 100 characters.",
    "INVALID_SUPPLIER_CONTACT_PERSON": "Enter a contact person of up to 200 characters.",
    "INVALID_SUPPLIER_ADDRESS": "Enter an address of up to 1,000 characters.",
    "INVALID_SUPPLIER_ACCOUNT_NUMBER": "Enter an account number of up to 100 characters.",
    "INVALID_SUPPLIER_NOTES": "Enter notes of up to 2,000 characters.",
    "INVALID_SUPPLIER_SERVICE_VENDOR": "Reload the page and say again whether this is a service vendor.",
    "STALE_REVISION": "Someone else changed this supplier. Reload the page and try again.",
    "NO_CHANGE": "Nothing was changed.",
    "SUPPLIER_NOT_FOUND": "That supplier was not found.",
}


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), "MANAGE_INVENTORY_SUPPLIERS")


def _unavailable(request):
    return render(
        request,
        "inventory/suppliers.html",
        {
            "title": "Suppliers unavailable",
            "error": "The supplier directory could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _form(post):
    """The posted fields. A browser sends nothing for an unticked box, so the form says when it
    showed the service vendor box; without that the mark is left as it is (MVN-1). A malformed
    answer goes on as None: the command refuses it and records the refusal."""
    values = {field: post.get(field, "") for field in suppliers.FIELDS}
    shown, ticked = post.getlist("service_vendor_shown"), post.getlist("service_vendor")
    if shown not in ([], ["1"]) or ticked not in ([], ["1"]) or (ticked and not shown):
        values[suppliers.VENDOR] = None
    elif shown:
        values[suppliers.VENDOR] = bool(ticked)
    return values


@never_cache
@require_module(SUPPLIER_DIRECTORY)
@require_http_methods(["GET", "POST"])
def supplier_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not _allowed(user):
            return _deny(request, user)
    except _Unavailable:
        return _unavailable(request)
    error = status = None
    form = {}
    if request.method == "POST":
        form = request.POST
        try:
            operation_id = _operation_id(request)
            values = _form(request.POST)
        except CommandRefused:
            error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            error, status, result = _run(
                request,
                user,
                lambda: suppliers.create_supplier(values=values, **_context(user, operation_id)),
                REFUSALS,
            )
            if status == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
            if error is None:
                target = reverse("inventory-supplier", args=[result.body["supplier_id"]])
                return HttpResponseRedirect(target + "?saved=1")
    query = request.GET.get("q", "").strip()[:100]
    show_inactive = request.GET.get("inactive") == "1"
    try:
        offset = min(max(0, int(request.GET.get("offset", "0"))), 1000000)
    except ValueError:
        offset = 0
    rows = Supplier.objects.filter(organization_id=user.organization_id)
    if not show_inactive:
        rows = rows.filter(active=True)
    if query:
        rows = rows.filter(
            Q(name__icontains=query)
            | Q(supplier_type__icontains=query)
            | Q(contact_person__icontains=query)
        )
    try:
        rows = list(rows.order_by("name", "id")[offset : offset + PAGE_SIZE + 1])
    except DatabaseError:
        logger.error("supplier list unavailable")
        return _unavailable(request)
    return render(
        request,
        "inventory/suppliers.html",
        {
            "title": "Suppliers",
            "suppliers": rows[:PAGE_SIZE],
            "more": len(rows) > PAGE_SIZE,
            "offset": offset,
            "next_offset": offset + PAGE_SIZE,
            "previous_offset": max(0, offset - PAGE_SIZE),
            "query": query,
            "show_inactive": show_inactive,
            "error": error,
            "form": form,
            "maintenance": module_is_subscribed(MAINTENANCE),
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )


@never_cache
@require_module(SUPPLIER_DIRECTORY)
@require_http_methods(["GET", "POST"])
def supplier_detail(request, supplier_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not _allowed(user):
            return _deny(request, user)
    except _Unavailable:
        return _unavailable(request)
    try:
        uuid.UUID(supplier_id)
        row = Supplier.objects.filter(organization_id=user.organization_id, pk=supplier_id).first()
    except ValueError:
        row = None
    except DatabaseError:
        logger.error("supplier unavailable")
        return _unavailable(request)
    if row is None:
        raise Http404
    error = status = None
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            operation_id = _operation_id(request)
            revision = int(request.POST.get("revision", ""))
            if action not in {"set_active", "update"}:
                raise ValueError("unknown action")
            # Exactly "1" or "0": a missing or malformed state never deactivates a supplier.
            active = _active(request.POST) if action == "set_active" else None
            values = _form(request.POST) if action == "update" else None
        except (CommandRefused, ValueError):
            error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            context = _context(user, operation_id)
            if action == "set_active":

                def command():
                    return suppliers.set_supplier_active(
                        supplier_id=str(row.pk), revision=revision, active=active, **context
                    )
            else:

                def command():
                    return suppliers.update_supplier(
                        supplier_id=str(row.pk), revision=revision, values=values, **context
                    )

            error, status, _result = _run(request, user, command, REFUSALS)
            if status == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-supplier", args=[row.pk]) + "?saved=1"
                )
        row.refresh_from_db()
    try:
        events, history = history_page(
            SupplierEvent.objects.filter(organization_id=user.organization_id, supplier=row)
            .select_related("actor_user")
            .order_by("-sequence"),
            history_offset(request),
        )
        # Catalog items are Inventory's; the directory is shared (SPEC 19.0.0 MNT-9, issue #805).
        inventory = module_is_subscribed(INVENTORY)
        items = (
            list(
                CatalogSupplierItem.objects.filter(
                    organization_id=user.organization_id, supplier=row
                )
                .select_related("item", "variant")
                .order_by("-active", "item__name", "variant_key", "id")
            )
            if inventory
            else []
        )
    except DatabaseError:
        logger.error("supplier history unavailable")
        return _unavailable(request)
    for event in events:
        event.label = EVENT_LABELS.get(event.event_type, event.event_type)
        event.values = recorded_values(_shown_snapshot(event.snapshot))
    return render(
        request,
        "inventory/supplier.html",
        {
            "title": row.name,
            "supplier": row,
            "events": events,
            **history,
            "items": items,
            "inventory": inventory,
            "maintenance": module_is_subscribed(MAINTENANCE),
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )
