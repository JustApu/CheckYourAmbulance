"""Property recovery pages (SPEC 10.13 PROP-9, IAZ-2, IAZ-5; issue #615).

``/inventory/property-recoveries/`` lists the recoveries that have at least one line the viewer
may manage, and starts one (the form is on the recipient's property page). A recovery's own page
shows those lines, records an exception, and finishes or cancels it. Both pages always say that
they show only the viewer's own locations, and never whether anything else is hidden. Returning
property stays on the assignment's page. Every write goes through cya.inventory.recovery, which
checks each grant again under its own lock.
"""

import logging
import uuid

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.authorization.backend import AuthorizationUnavailable
from cya.inventory import recovery as recoveries
from cya.inventory import stock
from cya.inventory.assignment_views import subject_text
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import MAX_RECOVERY_REASON, PropertyRecovery
from cya.inventory.person_links import person_links
from cya.inventory.property_views import _forbidden, _require
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
LIST_LIMIT = 100
INVALID = "The request was not valid. Reload the page and try again."
CAUSE_LABELS = {"LEAVING": "Leaving", "INACTIVE": "Made inactive"}
STATUS_LABELS = {"FINISHED": "Finished", "CANCELLED": "Cancelled"}
DISPOSITION_LABELS = {
    "STILL_OWED": "Still owed",
    "LOST": "Lost",
    "AGREED_TO_KEEP": "Agreed that they keep it",
    "OTHER": "Other",
}
EVENT_LABELS = {
    "LISTED": "Listed",
    "RECOVERED": "Returned",
    "REMOVED": "No longer to be returned",
    "EXCEPTION": "Exception",
}
REFUSALS = {
    "RECIPIENT_NOT_FOUND": "That recipient has nothing to return at a location you may manage.",
    "RECOVERY_OPEN": "A recovery for this recipient is already open.",
    "RECOVERY_NOT_FOUND": "That recovery was not found.",
    "RECOVERY_CLOSED": "This recovery has already ended.",
    "LINE_NOT_FOUND": "That line was not found.",
    "STALE_REVISION": "This line changed since you opened the page. Check it and try again.",
    "NOTHING_OUTSTANDING": "Nothing of this line is outstanding any more.",
    "LINES_OUTSTANDING": (
        "Some property is neither returned nor given an exception. Settle every line first."
    ),
    "RECIPIENT_INACTIVE": (
        "This recipient is inactive. Finish the recovery, or make them active before cancelling."
    ),
    "INVALID_DISPOSITION": "Choose what was decided.",
    "INVALID_LEAVES_ON": "Enter the date they leave as today or later, for an active recipient.",
    "REASON_REQUIRED": f"Give a reason of up to {MAX_RECOVERY_REASON:,} characters.",
}


def _unavailable(request, template):
    return render(
        request,
        template,
        {
            "title": "Property recovery unavailable",
            "error": "This page could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _describe(recovery, ending, lines):
    recovery.ending = ending
    recovery.status = STATUS_LABELS[ending.event_type] if ending else "Open"
    recovery.cause_label = CAUSE_LABELS.get(recovery.cause, recovery.cause)
    recovery.unsettled = sum(not line.settled for line in lines)
    return recovery


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def recovery_list(request):
    template = "inventory/recoveries.html"
    user, access, response = _require(request, template)
    if response is not None:
        return response
    error = status = None
    if request.method == "POST":
        try:
            context = _context(user, _operation_id(request))
            recipient_id = str(uuid.UUID(request.POST.get("recipient_id", "")))
        except ValueError:
            error, status = INVALID, 400
        else:
            leaves_on = request.POST.get("leaves_on", "").strip() or None
            error, status, result = _run(
                request,
                user,
                lambda: recoveries.start_recovery(
                    recipient_id=recipient_id, leaves_on=leaves_on, **context
                ),
                REFUSALS,
            )
            if status == 403:
                return _forbidden(request)
            if error is None:
                target = reverse("inventory-recovery", args=[result.body["recovery_id"]])
                return HttpResponseRedirect(target + "?saved=1")
    try:
        started = PropertyRecovery.objects.filter(
            organization_id=user.organization_id, event_type="STARTED"
        ).select_related("recipient")
        endings = {
            row.start_id: row
            for row in PropertyRecovery.objects.filter(
                organization_id=user.organization_id, start__isnull=False
            )
        }
        active, ended = [], []
        for row in started.order_by("-recorded_at", "id"):
            ending = endings.get(row.pk)
            chosen = active if ending is None else ended
            if len(chosen) >= LIST_LIMIT:
                continue
            lines = recoveries.visible_lines(access, row)
            if lines:
                chosen.append(_describe(row, ending, lines))
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("property recoveries unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": "Property recovery",
            "open_recoveries": active,
            "ended_recoveries": ended,
            "limit": LIST_LIMIT,
            "error": error,
        },
        status=status or 200,
    )


def _command(post, context, recovery_id):
    action = post.get("action", "")
    if action == "exception":
        values = {
            "recovery_id": recovery_id,
            "assignment_id": str(uuid.UUID(post.get("assignment_id", ""))),
            "revision": int(post.get("revision", "")),
            "disposition": post.get("disposition", ""),
            "reason": post.get("reason", ""),
        }
        return lambda: recoveries.record_exception(**values, **context)
    if action == "finish":
        return lambda: recoveries.finish_recovery(recovery_id=recovery_id, **context)
    if action == "cancel":
        reason = post.get("reason", "")
        return lambda: recoveries.cancel_recovery(recovery_id=recovery_id, reason=reason, **context)
    raise ValueError("unknown action")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def recovery_detail(request, recovery_id):
    template = "inventory/recovery.html"
    user, access, response = _require(request, template)
    if response is not None:
        return response

    def load():
        row = (
            PropertyRecovery.objects.filter(
                organization_id=user.organization_id, pk=recovery_id, event_type="STARTED"
            )
            .select_related("recipient", "actor_user")
            .first()
        )
        lines = recoveries.visible_lines(access, row) if row is not None else []
        if not lines:
            # A recovery with nothing the viewer may manage reads as not found (IAZ-5).
            raise Http404
        return row, lines

    try:
        uuid.UUID(recovery_id)
    except ValueError:
        raise Http404 from None
    error = status = None
    try:
        row, lines = load()
        if request.method == "POST":
            try:
                command = _command(
                    request.POST, _context(user, _operation_id(request)), recovery_id
                )
            except ValueError:
                error, status = INVALID, 400
            else:
                error, status, _result = _run(request, user, command, REFUSALS)
                if status == 403:
                    return _forbidden(request)
                if error is None:
                    target = reverse("inventory-recovery", args=[recovery_id])
                    return HttpResponseRedirect(target + "?saved=1")
                row, lines = load()
        ending = recoveries.ending_of(row)
        today = stock.agency_today(user.organization)
        links = person_links(user, access, row.recipient, "inventory-recovery")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("property recovery unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    for line in lines:
        line.text = subject_text(line.assignment)
        line.is_quantity = line.assignment.asset_id is None
        line.item_name = "" if line.is_quantity else line.assignment.asset.item.name
        if line.outstanding == 0:
            line.status = "Returned" if line.recovered else "No longer to be returned"
        elif line.exception is not None:
            line.status = DISPOSITION_LABELS[line.exception.disposition]
        else:
            line.status = "To be returned"
        for step in line.rows:
            step.label = EVENT_LABELS[step.event_type]
            step.disposition_label = DISPOSITION_LABELS.get(step.disposition, "")
    _describe(row, ending, lines)
    return render(
        request,
        template,
        {
            "title": f"Property recovery: {row.recipient.name}",
            "person_links": links,
            "recovery": row,
            "lines": lines,
            "overdue": ending is None
            and row.leaves_on is not None
            and row.leaves_on < today
            and row.unsettled > 0,
            "dispositions": list(DISPOSITION_LABELS.items()),
            "max_reason": MAX_RECOVERY_REASON,
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )
