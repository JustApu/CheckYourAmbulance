"""Property audit pages (SPEC 10.13 PROP-10, PROP-11, IAZ-2, IAZ-5; issue #616).

- **Audits** (``/inventory/property-audits/``): the audits the user may see (property at their
  scope home location), and the schedules that are due or overdue.
- **Open an audit** (``/inventory/property-audits/new/``): the scope, or a schedule.
- **Schedules** (``/inventory/property-audits/schedules/``): the schedules the user may see, with
  their next due date; set a schedule and stop one.
- **An audit** (``/inventory/property-audits/<id>/``): the expected entries and findings the user
  may see (property at each subject's home location), a form to record a finding (by asset tag,
  barcode or serial, or an expected quantity assignment), finish and cancel, and a reconciliation
  form per finding that needs attention, then the history.

Every change goes through cya.inventory.property_audits, which checks the grants again. A refused
list is audited (section 3.4); reading is not.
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
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import conditions, property_audits
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import (
    PropertyAudit,
    PropertyAuditEvent,
    PropertyAuditResolution,
    Recipient,
    StorageLocation,
)
from cya.inventory.receiving import Access
from cya.routing.modules import INVENTORY, require_module
from cya.vehicle_checks.facade import vehicle_labels, vehicle_options

logger = logging.getLogger(__name__)

STATUS_LABELS = {
    "OPEN": "Open",
    "FINISHED": "Finished, to reconcile",
    "CANCELLED": "Cancelled",
    "RECONCILED": "Reconciled",
}
EVENT_LABELS = {
    "OPENED": "Opened",
    "FINDINGS_RECORDED": "Findings recorded",
    "FINISHED": "Finished",
    "CANCELLED": "Cancelled",
    "FINDING_RECONCILED": "Finding reconciled",
}
OUTCOME_LABELS = {
    "CONFIRMED_RECORD": "The record was right",
    "RECORDS_CORRECTED": "Records corrected",
    "NO_ACTION": "No action",
}
UNIT_LABELS = {"DAYS": "days", "WEEKS": "weeks", "MONTHS": "months"}
FILTERS = {
    "open": ("OPEN",),
    "finished": ("FINISHED",),
    "reconciled": ("RECONCILED",),
    "cancelled": ("CANCELLED",),
}
ACTIONS = frozenset({"record", "finish", "cancel", "reconcile"})
REFUSALS = {
    "AUDIT_NOT_FOUND": "That audit was not found.",
    "AUDIT_NOT_OPEN": "This audit is no longer open.",
    "AUDIT_NOT_FINISHED": "Only a finished audit's findings are reconciled.",
    "AUDIT_SCOPE_TOO_LARGE": (
        "That scope covers more than 2,000 items. Choose a narrower home location or narrowing."
    ),
    "INVALID_SCOPE": "Choose a home location and at most one narrowing.",
    "HOME_LOCATION_INVALID": "Choose an active home location.",
    "INVALID_TITLE": "The title is too long or has invalid characters.",
    "SCHEDULE_NOT_FOUND": "That schedule was not found.",
    "SCHEDULE_STOPPED": "That schedule is stopped.",
    "SCHEDULE_EXISTS": "This scope already has a schedule. Stop it, or change it from the list.",
    "INVALID_RECURRENCE": "Choose an interval of 1 to 365 days, weeks or months and a start date.",
    "ASSET_NOT_FOUND": "No property matches that tag, barcode or serial number.",
    "ASSET_NOT_VISIBLE": "That property is at a home location where you may not see property.",
    "ASSET_CLOSED": "A retired or written-off asset keeps its condition.",
    "ASSIGNMENT_NOT_FOUND": "That assignment was not found.",
    "ASSIGNMENT_NOT_OPEN": "That assignment is returned, or was a permanent issue.",
    "DUPLICATE_FINDING": "This property already has a finding. Replace it instead.",
    "FINDING_ALREADY_REPLACED": "That finding was already replaced. Replace the newest one.",
    "FINDING_NOT_FOUND": "That finding was not found.",
    "FINDING_ALREADY_RECONCILED": "That finding is already reconciled.",
    "INVALID_FINDING": "Name one item, and at most one holder.",
    "INVALID_FINDINGS": "Record between 1 and 100 findings at a time.",
    "INVALID_QUANTITY": "Enter the quantity found, a whole number, for a quantity only.",
    "INVALID_CONDITION": "Choose one of the active conditions, for an asset only.",
    "INVALID_NOTE": "The note is too long.",
    "LOCATION_INVALID": "Choose a storage location.",
    "RECIPIENT_NOT_FOUND": "That recipient was not found.",
    "VEHICLE_NOT_FOUND": "That vehicle was not found.",
    "CANCEL_REASON_REQUIRED": "Enter the reason for cancelling.",
    "INVALID_REASON": "The reason is too long.",
    "INVALID_OUTCOME": "Choose an outcome.",
    "REASON_REQUIRED": "Enter the reason no action is needed.",
    "LINK_REQUIRED": "Name the record that corrected it.",
    "INVALID_LINK": "Only corrected records are linked.",
    "LINK_NOT_OF_ASSET": "That record is not of this finding's property.",
    "STALE_REVISION": "Someone changed this audit. Review it and try again.",
}


def _deny(request, user, action):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), action)


def _unavailable(request, template):
    return render(
        request,
        template,
        {
            "title": "Property audits unavailable",
            "error": "Property audits could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _may_audit(user, access):
    """Property at one location or more, or at the agency root (PROP-10, IAZ-2)."""
    return access.anywhere("property") or property_audits.may_at(access, "property", None)


def _homes(user, access):
    """Active locations property may belong to, where the user has property, and the root."""
    options = []
    if property_audits.may_at(access, "property", None):
        options.append(("", "The whole agency"))
    options += [
        (str(found.pk), found.name)
        for found in StorageLocation.objects.filter(
            organization_id=user.organization_id, state="ACTIVE"
        )
        .exclude(kind="IN_TRANSIT")
        .order_by("name", "id")
        if access.may("property", found.pk)
    ]
    return options


def _scope_form(user, access):

    return {
        "homes": _homes(user, access),
        "locations": [
            (str(found.pk), found.name)
            for found in StorageLocation.objects.filter(
                organization_id=user.organization_id, state="ACTIVE"
            ).order_by("name", "id")
        ],
        "vehicles": [
            (str(found.pk), found.display_name) for found in vehicle_options(user.organization_id)
        ],
        "recipients": [
            (str(found.pk), found.name)
            for found in Recipient.objects.filter(organization_id=user.organization_id).order_by(
                "name", "id"
            )
        ],
    }


def _scope_values(request):
    """The scope a form names: the home location and the one narrowing chosen."""
    values = {"home_location_id": request.POST.get("home_location_id") or None}
    narrowing = request.POST.get("narrowing", "")
    if narrowing == "category":
        values["category"] = request.POST.get("category", "")
    elif narrowing == "vehicle_text":
        values["vehicle_text"] = request.POST.get("vehicle_text", "")
    elif narrowing in ("location", "vehicle", "custodian", "responsible"):
        values[f"{narrowing}_id"] = request.POST.get(f"{narrowing}_id") or None
    elif narrowing:
        raise ValueError("unknown narrowing")
    return values


def _scope_label(row, vehicle_name=None):
    parts = [row.home_location.name if row.home_location_id else "The whole agency"]
    if row.category:
        parts.append(f"category {row.category}")
    if row.location_id:
        parts.append(f"at {row.location.name}")
    if row.vehicle_id:
        if vehicle_name is None:
            vehicle_name = vehicle_labels(row.organization_id, [row.vehicle_id]).get(
                str(row.vehicle_id), ""
            )
        parts.append(f"on {vehicle_name}")
    if row.vehicle_text:
        parts.append(f"on {row.vehicle_text}")
    if row.custodian_id:
        parts.append(f"held by {row.custodian.name}")
    if row.responsible_id:
        parts.append(f"responsibility of {row.responsible.name}")
    return ", ".join(parts)


_SCOPE_RELATED = ("home_location", "location", "custodian", "responsible")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def audit_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = Access(user)
        if not _may_audit(user, access):
            return _deny(request, user, "VIEW_PROPERTY_AUDITS")
        shown = request.GET.get("show", "open")
        if shown not in FILTERS:
            shown = "open"
        show_archived = request.GET.get("archived") == "1"
        rows, more = property_audits.visible_audits(
            user, FILTERS[shown], show_archived=show_archived
        )
        labels = vehicle_labels(user.organization_id, [row.vehicle_id for row in rows])
        for row in rows:
            row.status_label = STATUS_LABELS[row.status]
            row.scope_label = _scope_label(row, labels.get(str(row.vehicle_id), ""))
        due = [
            row
            for row in property_audits.visible_schedules(user)
            if row.state in ("due", "overdue")
        ]
        labels = vehicle_labels(user.organization_id, [row.vehicle_id for row in due])
        for row in due:
            row.scope_label = _scope_label(row, labels.get(str(row.vehicle_id), ""))
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("property audit list unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/property_audits.html")
    return render(
        request,
        "inventory/property_audits.html",
        {
            "title": "Property audits",
            "rows": rows,
            "more": more,
            "shown": shown,
            "show_archived": show_archived,
            "due": due,
        },
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def audit_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status = None, 200
    try:
        access = Access(user)
        if not _may_audit(user, access):
            return _deny(request, user, "OPEN_PROPERTY_AUDIT")
        if request.method == "POST":
            schedule_id = request.POST.get("schedule_id") or None
            title = request.POST.get("title", "")
            try:
                context = _context(user, _operation_id(request))
                if schedule_id:
                    values = {"schedule_id": schedule_id, "title": title}
                else:
                    values = {"scope": _scope_values(request), "title": title}
            except CommandRefused:
                error, status = "The request was not valid. Reload the page and try again.", 400
            except ValueError:
                error, status = REFUSALS["INVALID_SCOPE"], 400
            else:
                error, refused, result = _run(
                    request,
                    user,
                    lambda: property_audits.open_audit(**values, **context),
                    REFUSALS,
                )
                if refused == 403:
                    return _forbidden(request)
                if error is None:
                    target = reverse("inventory-property-audit", args=[result.body["audit_id"]])
                    return HttpResponseRedirect(target)
                status = refused
        schedules = [
            row for row in property_audits.visible_schedules(user) if row.state != "stopped"
        ]
        labels = vehicle_labels(user.organization_id, [row.vehicle_id for row in schedules])
        for row in schedules:
            row.scope_label = _scope_label(row, labels.get(str(row.vehicle_id), ""))
        context = {
            "title": "Open a property audit",
            "error": error,
            "operation_id": str(uuid.uuid4()),
            "schedules": schedules,
            **_scope_form(user, access),
        }
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("property audit form unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/property_audit_new.html")
    return render(request, "inventory/property_audit_new.html", context, status=status)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def schedule_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status = None, 200
    try:
        access = Access(user)
        if not _may_audit(user, access):
            return _deny(request, user, "VIEW_PROPERTY_AUDIT_SCHEDULES")
        if request.method == "POST":
            action = request.POST.get("action", "")
            try:
                context = _context(user, _operation_id(request))
                if action == "stop":
                    values = {
                        "schedule_id": request.POST.get("schedule_id", ""),
                        "revision": int(request.POST.get("revision") or 0),
                    }
                    command = property_audits.stop_schedule
                elif action == "set":
                    values = {
                        "scope": _scope_values(request),
                        "interval_unit": request.POST.get("interval_unit", ""),
                        "interval_count": int(request.POST.get("interval_count") or 0),
                        "anchor_on": request.POST.get("anchor_on", ""),
                        "title": request.POST.get("title", ""),
                    }
                    command = property_audits.set_schedule
                else:
                    raise ValueError("unknown action")
            except (CommandRefused, ValueError):
                error, status = "The request was not valid. Reload the page and try again.", 400
            else:
                error, refused, _result = _run(
                    request, user, lambda: command(**values, **context), REFUSALS
                )
                if refused == 403:
                    return _forbidden(request)
                if error is None:
                    return HttpResponseRedirect(reverse("inventory-property-audit-schedules"))
                status = refused
        rows = property_audits.visible_schedules(user)
        labels = vehicle_labels(user.organization_id, [row.vehicle_id for row in rows])
        for row in rows:
            row.scope_label = _scope_label(row, labels.get(str(row.vehicle_id), ""))
            row.unit_label = UNIT_LABELS[row.interval_unit]
        context = {
            "title": "Property audit schedules",
            "rows": rows,
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **_scope_form(user, access),
        }
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("property audit schedules unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/property_audit_schedules.html")
    return render(request, "inventory/property_audit_schedules.html", context, status=status)


def _visible(user, access, audit_id):
    """The audit, if ``user`` may see it; otherwise not found (IAZ-5)."""
    try:
        audit_id = canonical_id(audit_id)
    except (TypeError, ValueError):
        raise Http404 from None
    row = (
        PropertyAudit.objects.filter(organization_id=user.organization_id, pk=audit_id)
        .select_related(*_SCOPE_RELATED, "opened_by", "finished_by", "cancelled_by")
        .first()
    )
    if row is None or not property_audits.may_view(access, row):
        raise Http404
    return row


def _command(request, user, row, action):
    context = _context(user, _operation_id(request))
    revision = int(request.POST.get("revision") or 0)
    if action == "record":
        entry = {}
        code = request.POST.get("asset_code", "").strip()
        listed = request.POST.get("assignment_id", "").strip()
        other = request.POST.get("other_assignment_id", "").strip()
        if listed and other and listed != other:
            raise ValueError("two assignments named")
        # An assignment not on the expected list is entered by its ID (an unexpected finding).
        assignment_id = listed or other
        if code:
            entry["asset_code"] = code
        if assignment_id:
            entry["assignment_id"] = assignment_id
            entry["quantity"] = int(request.POST.get("quantity") or -1)
        for field in (
            "found_location_id",
            "found_recipient_id",
            "found_vehicle_id",
            "condition_id",
            "replaces_finding_id",
        ):
            if request.POST.get(field):
                entry[field] = request.POST[field]
        entry["damaged"] = request.POST.get("damaged") == "on"
        entry["note"] = request.POST.get("note", "")
        return lambda: property_audits.record_findings(
            audit_id=str(row.pk), findings=[entry], **context
        )
    if action == "finish":
        return lambda: property_audits.finish_audit(
            audit_id=str(row.pk), revision=revision, **context
        )
    if action == "cancel":
        reason = request.POST.get("reason", "")
        return lambda: property_audits.cancel_audit(
            audit_id=str(row.pk), revision=revision, reason=reason, **context
        )
    if action == "reconcile":
        values = {
            "finding_id": request.POST.get("finding_id", ""),
            "outcome": request.POST.get("outcome", ""),
            "reason": request.POST.get("reason", ""),
            "link_kind": request.POST.get("link_kind") or None,
            "link_id": request.POST.get("link_id") or None,
        }
        return lambda: property_audits.reconcile_finding(
            audit_id=str(row.pk), revision=revision, **values, **context
        )
    raise ValueError("unknown action")


def _history(row):
    return [
        {
            "sequence": event.sequence,
            "label": EVENT_LABELS[event.event_type],
            "recorded_at": event.recorded_at,
            "actor": event.actor_user.display_name,
        }
        for event in PropertyAuditEvent.objects.filter(audit=row)
        .select_related("actor_user")
        .order_by("sequence")
    ]


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def audit_detail(request, audit_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status = None, 200
    try:
        access = Access(user)
        row = _visible(user, access, audit_id)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("property audit unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/property_audit.html")
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action not in ACTIONS:
                raise ValueError("unknown action")
            command = _command(request, user, row, action)
        except (CommandRefused, ValueError):
            error, status = "The request was not valid. Reload the page and try again.", 400
        else:
            error, refused, _result = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                target = reverse("inventory-property-audit", args=[row.pk])
                return HttpResponseRedirect(f"{target}?saved={action}")
            status = refused
        try:
            row = _visible(user, access, audit_id)
        except (DatabaseError, AuthorizationUnavailable, ValueError):
            return _unavailable(request, "inventory/property_audit.html")
    try:
        expected = property_audits.visible_expected(access, row)
        findings = property_audits.visible_findings(access, row)
        vehicle_names = vehicle_labels(
            user.organization_id, [finding.found_vehicle_id for finding in findings]
        )
        replaced = {str(finding.replaces_id) for finding in findings if finding.replaces_id}
        resolutions = {
            str(found.finding_id): found
            for found in PropertyAuditResolution.objects.filter(audit=row)
        }
        for finding in findings:
            finding.found_vehicle_label = vehicle_names.get(str(finding.found_vehicle_id), "")
            finding.kind_label = property_audits.KIND_LABELS[finding.kind]
            finding.is_current = str(finding.pk) not in replaced
            # Not ``finding.resolution``: that is the reverse one-to-one descriptor, which raises
            # on read when set to None and no row exists.
            finding.reconciled = resolutions.get(str(finding.pk))
            if finding.reconciled is not None:
                finding.outcome_label = OUTCOME_LABELS[finding.reconciled.outcome]
            finding.reconcilable = (
                row.status == "FINISHED"
                and finding.is_current
                and finding.kind != "FOUND_OK"
                and finding.reconciled is None
                and property_audits.may_reconcile(access, row, finding)
            )
            finding.discrepancy_ids = [
                str(pk) for pk in finding.discrepancies.values_list("pk", flat=True)
            ]
        found_keys = {
            ("asset", str(finding.asset_id))
            if finding.asset_id
            else ("assignment", str(finding.assignment_id))
            for finding in findings
            if finding.is_current
        }
        for entry in expected:
            key = (
                ("asset", str(entry.asset_id))
                if entry.asset_id
                else ("assignment", str(entry.assignment_id))
            )
            entry.found = key in found_keys
        open_audit = row.status == "OPEN"
        context = {
            "title": f"Property audit: {row.title or _scope_label(row)}",
            "row": row,
            "status_label": STATUS_LABELS[row.status],
            "scope_label": _scope_label(row),
            "expected": expected,
            "findings": findings,
            "open_audit": open_audit,
            "may_manage": property_audits.may_view(access, row),
            "quantity_entries": [entry for entry in expected if entry.assignment_id],
            "conditions": conditions.active_conditions(user.organization_id) if open_audit else [],
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "saved": request.GET.get("saved") if error is None else None,
            "history": _history(row),
            **(_scope_form(user, access) if open_audit else {}),
        }
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("property audit page unavailable")
        return _unavailable(request, "inventory/property_audit.html")
    return render(request, "inventory/property_audit.html", context, status=status)


__all__ = ["audit_detail", "audit_list", "audit_new", "schedule_list"]
