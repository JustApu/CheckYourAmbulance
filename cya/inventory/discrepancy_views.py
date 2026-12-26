"""Discrepancy pages (SPEC 10.10 DSC-1, DSC-2, IAZ-2; issue #589).

The list and each discrepancy need *view stock* at its location; one the user may not view is
not found (IAZ-5). Changes need *adjust* there and go through cya.inventory.discrepancies, which
checks the grant again. A refused list page is audited (section 3.4); reading is not. Nothing here
shows a deadline: discrepancies have none (DSC-2).
"""

import logging
import uuid

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.models import User
from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import discrepancies, property_audits, transaction_views
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import InventoryDiscrepancy, InventoryDiscrepancyEvent
from cya.inventory.receiving import Access
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
PAGE_SIZE = 200
KIND_LABELS = {
    "OVERDRAW": "Overdraw",
    "TRANSFER_SHORT": "Short or failed transfer receipt",
    "COUNT_DIFFERENCE": "Count difference",
    "REVERSAL_IMPOSSIBLE": "Reversal that could not be made",
    "PROPERTY_FINDING": "Property finding",
}
STATUS_LABELS = {
    "OPEN": "Open",
    "INVESTIGATING": "Investigating",
    "RESOLVED": "Resolved",
    "DISMISSED": "Dismissed",
}
EVENT_LABELS = {
    "OPENED": "Opened",
    "STATUS_CHANGED": "Status changed",
    "ASSIGNED": "Assignment changed",
    "NOTE_ADDED": "Note added",
    "CORRECTION_LINKED": "Correction linked",
}
FILTERS = {
    "active": ("OPEN", "INVESTIGATING"),
    "closed": ("RESOLVED", "DISMISSED"),
    "all": None,
}
REFUSALS = {
    "DISCREPANCY_NOT_FOUND": "That discrepancy was not found.",
    "STALE_REVISION": "Someone changed this discrepancy. Review the latest details and try again.",
    "NO_CHANGE": "Nothing changed.",
    "INVALID_DISCREPANCY_STATUS": "Choose a status.",
    "DISMISSAL_REASON_REQUIRED": "Give a reason to dismiss the discrepancy.",
    "INVALID_DISCREPANCY_REASON": "Enter a reason of up to 2,000 characters.",
    "INVALID_DISCREPANCY_NOTE": "Enter a note of up to 2,000 characters.",
    "USER_NOT_FOUND": "Choose an active user of this agency.",
    "TRANSACTION_NOT_FOUND": "No posted transaction of this agency has that ID.",
    "CORRECTION_IS_SOURCE": "That transaction is the discrepancy's source, not a correction.",
    "CORRECTION_ALREADY_LINKED": "That correction is already linked.",
    "NOT_A_CORRECTION": "That transaction does not correct another one.",
    "NOT_LINKABLE": "A property finding is reconciled from its audit, not by a correction.",
}


def _deny(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), "VIEW_INVENTORY_DISCREPANCIES")


def _unavailable(request, template):
    return render(
        request,
        template,
        {
            "title": "Discrepancies unavailable",
            "error": "Discrepancies could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _label(row):
    row.kind_label = KIND_LABELS[row.kind]
    row.status_label = STATUS_LABELS[row.status]
    return row


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def discrepancy_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        # A grant at the agency root counts even before any location exists (IAZ-1).
        if not discrepancies.viewable_location_ids(user) and not discrepancies.allowed_at_root(
            user, "view_stock"
        ):
            return _deny(request, user)
        shown = request.GET.get("show", "active")
        if shown not in FILTERS:
            shown = "active"
        show_archived = request.GET.get("archived") == "1"
        found = discrepancies.visible_discrepancies(
            user, statuses=FILTERS[shown], show_archived=show_archived
        )
        rows = list(found[: PAGE_SIZE + 1])
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("discrepancy list unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/discrepancies.html")
    return render(
        request,
        "inventory/discrepancies.html",
        {
            "title": "Discrepancies",
            "rows": [_label(row) for row in rows[:PAGE_SIZE]],
            "more": len(rows) > PAGE_SIZE,
            "shown": shown,
            "show_archived": show_archived,
        },
    )


def _visible(user, discrepancy_id):
    """The discrepancy, if ``user`` may view stock at its location; otherwise not found (IAZ-5)."""
    try:
        discrepancy_id = canonical_id(discrepancy_id)
    except (TypeError, ValueError):
        raise Http404 from None
    row = (
        InventoryDiscrepancy.objects.filter(organization_id=user.organization_id, pk=discrepancy_id)
        .select_related(
            "location",
            "item",
            "variant",
            "assignee",
            "source_transaction",
            "source_count_line",
            "source_audit_finding__audit",
            "source_audit_finding__asset",
            "source_audit_finding__expected",
        )
        .first()
    )
    if row is None or not discrepancies.may(user, "view_stock", row.location_id):
        raise Http404
    return row


def _audit_finding(user, row):
    """The context of a PROPERTY_FINDING's audit finding (DSC-1, #616). Its fields are audit
    records, so they are shown only to a viewer who may both see the finding (property at its
    subject home) and view its audit (property at the audit's scope home), as on the audit page;
    any other viewer sees the discrepancy's own facts only (IAZ-2, IAZ-5)."""
    finding = row.source_audit_finding
    if finding is None:
        return None
    access = Access(user)
    if not (
        property_audits.may_see(access, finding.home_location_id)
        and property_audits.may_view(access, finding.audit)
    ):
        return None
    return {
        "finding": finding,
        "kind_label": property_audits.KIND_LABELS[finding.kind],
        "audit": finding.audit,
        "expected_quantity": (
            finding.expected.outstanding_quantity if finding.expected is not None else None
        ),
    }


def _command(request, user, row, action):
    context = _context(user, _operation_id(request))
    revision = int(request.POST.get("revision") or 0)
    if action == "status":
        return lambda: discrepancies.set_discrepancy_status(
            discrepancy_id=str(row.pk),
            revision=revision,
            status=request.POST.get("status", ""),
            reason=request.POST.get("reason", ""),
            **context,
        )
    if action == "assign":
        assignee = request.POST.get("assignee") or None
        return lambda: discrepancies.assign_discrepancy(
            discrepancy_id=str(row.pk), revision=revision, assignee_id=assignee, **context
        )
    if action == "note":
        return lambda: discrepancies.add_discrepancy_note(
            discrepancy_id=str(row.pk), note=request.POST.get("note", ""), **context
        )
    if action == "correction":
        return lambda: discrepancies.link_discrepancy_correction(
            discrepancy_id=str(row.pk),
            revision=revision,
            transaction_id=request.POST.get("transaction_id", "").strip(),
            **context,
        )
    raise CommandRefused("INVALID_ACTION")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def discrepancy_detail(request, discrepancy_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error = None
    status = 200
    try:
        row = _visible(user, discrepancy_id)
        can_manage = discrepancies.may(user, "adjust", row.location_id)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("discrepancy unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/discrepancy.html")
    if request.method == "POST":
        try:
            command = _command(request, user, row, request.POST.get("action", ""))
        except (CommandRefused, ValueError):
            error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            error, refused, _result = _run(request, user, command, REFUSALS)
            if refused == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
            if error is None:
                target = reverse("inventory-discrepancy", args=[row.pk])
                return HttpResponseRedirect(target + "?saved=1")
            status = refused
            row = _visible(user, discrepancy_id)
    try:
        events = list(
            InventoryDiscrepancyEvent.objects.filter(discrepancy=row)
            .select_related("actor_user", "assignee", "correction_transaction")
            .order_by("sequence")
        )
        users = (
            list(
                User.objects.filter(organization_id=user.organization_id, active=True).order_by(
                    "display_name", "id"
                )
            )
            if can_manage
            else []
        )
        audit_finding = _audit_finding(user, row)
        viewable = transaction_views.viewable(
            user,
            Access(user),
            [row.source_transaction_id] + [event.correction_transaction_id for event in events],
        )
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("discrepancy history unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/discrepancy.html")
    for event in events:
        event.label = EVENT_LABELS[event.event_type]
        event.status_label = STATUS_LABELS[event.status]
    return render(
        request,
        "inventory/discrepancy.html",
        {
            "title": f"Discrepancy: {KIND_LABELS[row.kind]}",
            "row": _label(row),
            "events": events,
            "can_manage": can_manage,
            "audit_finding": audit_finding,
            "viewable": viewable,
            "users": users,
            "statuses": tuple(STATUS_LABELS.items()),
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "saved": request.GET.get("saved") == "1" and error is None,
        },
        status=status,
    )
