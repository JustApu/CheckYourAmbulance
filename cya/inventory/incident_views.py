"""Property incident pages (SPEC 10.13 PROP-12, IAZ-2, IAZ-5, OQ-110; issue #617).

- ``/inventory/incidents/``: the incidents the signed-in user may see: those whose asset's home,
  or quantity assignment's source, grants them ``property``, and their own (reported by them, or
  about an assignment to a recipient record linked to them). Others are absent (IAZ-5).
- ``/inventory/incidents/new/?asset=<id>`` or ``?assignment=<id>``: report a loss, damage or
  malfunction. Staff with ``property`` at the subject's home report on an asset or an open
  assignment; anyone reports on an open assignment to themselves. Another subject reads as not
  found.
- ``/inventory/incidents/<id>/``: one incident, with the form to resolve it for a viewer with
  ``property`` at its subject's home. Another viewer sees it only if it is their own. Its files
  (PHO-10) are listed for the audience ``incident_files.may_see`` names, with links and forms
  from ``cya.inventory.incident_file_views``; while viewing as another user, only who added each
  file and when.

Writes go through cya.inventory.incidents, which checks every grant again under its own lock.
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
from cya.inventory import archive, conditions, incident_files, incidents
from cya.inventory import assignment as assignments
from cya.inventory import property as assets
from cya.inventory.assignment_views import subject_text
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import (
    MAX_INCIDENT_DESCRIPTION,
    MAX_INCIDENT_REASON,
    PROPERTY_INCIDENT_KINDS,
    PROPERTY_INCIDENT_MAX_FILES,
    PROPERTY_INCIDENT_QUANTITY_KINDS,
    PropertyAsset,
    PropertyAssignment,
    PropertyIncident,
    PropertyIncidentEvent,
)
from cya.inventory.property_views import INCIDENT_KIND_LABELS as KIND_LABELS
from cya.inventory.property_views import STATUS_LABELS
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
LIST_LIMIT = 200
INVALID = "The request was not valid. Reload the page and try again."
OUTCOME_LABELS = {
    "AVAILABLE": "Back in service",
    "UNAVAILABLE": "Out of service",
    "RECOVERED": "Found",
    "RETIRED": "Retired",
    "WRITTEN_OFF": "Written off",
    "RECORDED": "Recorded only",
}
STATE_LABELS = {"OPEN": "Open", "RESOLVED": "Resolved"}
EVENT_LABELS = {"REPORTED": "Reported", "RESOLVED": "Resolved"}
FILE_KIND_LABELS = {"JPEG": "Photo", "PDF": "PDF document"}
SAVED_MESSAGES = {
    "1": "The incident was saved.",
    "file": "The file was added.",
    "file-removed": "The file was removed.",
    "file-purged": "The file was purged. Its copies are deleted shortly.",
}
# PHO-5, with documents (PHO-10).
FILE_WARNING = (
    "Do not photograph patients, patient information or anything that identifies a person, "
    "and do not add documents that contain patient information."
)
REFUSALS = {
    "ASSET_NOT_FOUND": "That asset was not found.",
    "ASSIGNMENT_NOT_FOUND": "That assignment was not found.",
    "ASSIGNMENT_RETURNED": "That assignment has been returned. Report on the asset instead.",
    "ASSET_CLOSED": "This asset is retired or written off and takes no new report.",
    "INVALID_SUBJECT": INVALID,
    "INVALID_KIND": "Choose what happened.",
    "INVALID_DESCRIPTION": "Describe what happened in up to 2,000 characters.",
    "DESCRIPTION_REQUIRED": "Describe what happened.",
    "INVALID_CONDITION": "Choose one of the active condition values.",
    "INCIDENT_NOT_FOUND": "That incident was not found.",
    "INCIDENT_RESOLVED": "This incident is already resolved.",
    "STALE_REVISION": "Someone else changed this incident. Reload the page and try again.",
    "INVALID_OUTCOME": "Choose an outcome.",
    "INVALID_REASON": "Give a reason of up to 2,000 characters.",
    "REASON_REQUIRED": "Give a reason for that outcome.",
    "INVALID_RECOVERED_STATUS": "Choose whether the found asset is in or out of service.",
    "RECOVERY_NEEDS_LOSS": "Only a lost asset can be found.",
    "OUTCOME_NOT_ALLOWED": "That outcome is not available for this incident.",
}


def _unavailable(request, template, title):
    return render(
        request,
        template,
        {
            "title": title,
            "error": "Incidents could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _subject_label(row):
    """What an incident is about, as a reader names it."""
    if row.asset_id is not None:
        return f"{row.asset.asset_tag} ({row.asset.item.name})"
    return subject_text(row.assignment)


def _label(row):
    row.kind_label = KIND_LABELS.get(row.kind, row.kind)
    row.state_label = STATE_LABELS.get(row.status, row.status)
    row.outcome_label = OUTCOME_LABELS.get(row.outcome or "", "")
    row.recovered_label = STATUS_LABELS.get(row.recovered_status or "", "")
    row.subject = _subject_label(row)
    return row


def _visible(user, access):
    """The incidents ``user`` may see (IAZ-5)."""
    rows = incidents.own_incidents(user)
    if access.anywhere("property"):
        rows = rows | incidents.managed_incidents(user, access)
    return rows.distinct()


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def incident_list(request):
    template = "inventory/property_incidents.html"
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = assets.Access(user)
        show_archived = request.GET.get("archived") == "1"
        visible = archive.hide(
            _visible(user, access),
            user.organization_id,
            "INCIDENT",
            show_archived=show_archived,
        )
        rows = list(
            visible.select_related(
                "asset__item", "assignment__asset__item", "assignment__item"
            ).order_by("status", "-reported_at", "-id")[:LIST_LIMIT]
        )
        for row in rows:
            _label(row)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("property incidents unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template, "Incidents unavailable")
    return render(
        request,
        template,
        {
            "title": "Property incidents",
            "open_rows": [row for row in rows if row.status == "OPEN"],
            "resolved_rows": [row for row in rows if row.status != "OPEN"],
            "limited": len(rows) == LIST_LIMIT,
            "show_archived": show_archived,
        },
    )


def _report_subject(request, user, access):
    """``(asset, assignment)`` the report page names, or None when the user may not report on it
    or it is not there (IAZ-5: either reads as not found)."""
    asset_id = request.GET.get("asset") or request.POST.get("asset_id") or ""
    assignment_id = request.GET.get("assignment") or request.POST.get("assignment_id") or ""
    if bool(asset_id) == bool(assignment_id):
        return None
    try:
        if asset_id:
            uuid.UUID(asset_id)
            asset = (
                PropertyAsset.objects.select_related("item")
                .filter(
                    organization_id=user.organization_id,
                    pk=asset_id,
                    item__isnull=False,
                    home_location__isnull=False,
                )
                .first()
            )
            if asset is None or not access.allows("property", asset.home_location_id):
                return None
            return asset, None
        uuid.UUID(assignment_id)
        assignment = (
            PropertyAssignment.objects.select_related("asset__item", "item", "variant")
            .filter(organization_id=user.organization_id, pk=assignment_id)
            .first()
        )
    except ValueError:
        return None
    if assignment is None:
        return None
    if not incidents.is_own(user, assignment) and not access.allows(
        "property", incidents.home_of(assignment=assignment)
    ):
        return None
    if assignments.is_closed(assignments.latest_event(assignment)):
        return None
    return assignment.asset, assignment


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def incident_new(request):
    template = "inventory/property_incident_new.html"
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = assets.Access(user)
        subject = _report_subject(request, user, access)
        choices = conditions.active_conditions(user.organization_id)
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("incident report unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template, "Report unavailable")
    if subject is None:
        raise Http404
    asset, assignment = subject
    form = {"kind": "", "description": "", "condition_id": ""}
    error, status = None, 200
    if request.method == "POST":
        form = {
            "kind": request.POST.get("kind", ""),
            "description": request.POST.get("description", ""),
            "condition_id": (request.POST.get("condition_id") or "").strip(),
        }
        context = _context(user, _operation_id(request))
        named = (
            {"assignment_id": str(assignment.pk)}
            if assignment is not None
            else {"asset_id": str(asset.pk)}
        )
        try:
            condition_id = str(uuid.UUID(form["condition_id"])) if form["condition_id"] else None
        except ValueError:
            error, status = INVALID, 400
        else:
            error, status, result = _run(
                request,
                user,
                lambda: incidents.report_incident(
                    kind=form["kind"],
                    description=form["description"],
                    condition_id=condition_id,
                    **named,
                    **context,
                ),
                REFUSALS,
            )
            if status == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-incident", args=[result.body["incident_id"]]) + "?saved=1"
                )
    kinds = PROPERTY_INCIDENT_KINDS if asset is not None else PROPERTY_INCIDENT_QUANTITY_KINDS
    return render(
        request,
        template,
        {
            "title": "Report a problem",
            "subject": (
                f"{asset.asset_tag} ({asset.item.name})"
                if asset is not None
                else subject_text(assignment)
            ),
            "asset": asset,
            "assignment": assignment,
            "kinds": [(kind, KIND_LABELS[kind]) for kind in kinds],
            "conditions": choices if asset is not None else [],
            "max_description": MAX_INCIDENT_DESCRIPTION,
            "form": form,
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )


def _resolve_command(request, user, row):
    revision = int(request.POST.get("revision", ""))
    outcome = request.POST.get("outcome", "")
    recovered = request.POST.get("recovered_status") or None
    if outcome != "RECOVERED":
        recovered = None
    context = _context(user, _operation_id(request))
    return lambda: incidents.resolve_incident(
        incident_id=str(row.pk),
        revision=revision,
        outcome=outcome,
        reason=request.POST.get("reason", ""),
        recovered_status=recovered,
        **context,
    )


TEMPLATE = "inventory/property_incident.html"


def load_incident(user, incident_id):
    """``(access, row, may_resolve)`` for an incident ``user`` may see; ``row`` is None for one
    they may not see or that does not exist. Raises DatabaseError or AuthorizationUnavailable."""
    access = assets.Access(user)
    try:
        uuid.UUID(incident_id)
    except ValueError:
        return access, None, False
    row = (
        PropertyIncident.objects.select_related(
            "asset__item",
            "assignment__asset__item",
            "assignment__item",
            "assignment__variant",
            "reported_by",
            "resolved_by",
        )
        .filter(organization_id=user.organization_id, pk=incident_id)
        .first()
    )
    if row is not None and not incidents.may_view(user, access, row):
        row = None
    may_resolve = row is not None and incidents.may_resolve(access, row)
    return access, row, may_resolve


def _files_context(request, user, access, row):
    """The incident's files for the PHO-10 audience; only who and when while viewing as."""
    troubleshooting = getattr(request, "cya_view_as_context", None) is not None
    if not incident_files.may_see(user, access, row):
        # Who may not see the files may still remove their own (PHO-10), without opening them.
        own = [] if troubleshooting else list(incident_files.current_files(row))
        own = [item for item in own if item.actor_user_id == user.pk]
        for item in own:
            item.kind_label = FILE_KIND_LABELS.get(item.stored_file.kind, "File")
        return {"files_visible": False, "own_files": own}
    files = list(incident_files.current_files(row))
    for item in files:
        item.kind_label = FILE_KIND_LABELS.get(item.stored_file.kind, "File")
        item.may_remove = not troubleshooting and incident_files.may_remove(user, access, item, row)
    removed = list(incident_files.removed_files(row))
    purges = incident_files.purges_by_file(row)
    may_purge = (
        not troubleshooting and access is not None and incident_files.may_purge(access.roles)
    )
    for event in removed:
        event.kind_label = FILE_KIND_LABELS.get(event.file.stored_file.kind, "File")
        event.purge = purges.get(event.file_id)
        event.may_purge = may_purge and event.purge is None
    return {
        "files_visible": True,
        "troubleshooting": troubleshooting,
        "files": files,
        "removed_files": removed,
        "may_add_file": (
            not troubleshooting
            and row.status == "OPEN"
            and len(files) < PROPERTY_INCIDENT_MAX_FILES
        ),
        "max_files": PROPERTY_INCIDENT_MAX_FILES,
        "file_warning": FILE_WARNING,
    }


def detail_response(request, user, access, row, may_resolve, *, error=None, status=200):
    """Render the incident page, with ``error`` from a refused change."""
    try:
        outcomes = (
            [(value, OUTCOME_LABELS[value]) for value in incidents.outcomes_for(row)]
            if may_resolve and row.status == "OPEN"
            else []
        )
        events = list(
            PropertyIncidentEvent.objects.filter(organization_id=user.organization_id, incident=row)
            .select_related("actor_user")
            .order_by("sequence")
        )
        asset_visible = row.asset_id is not None and access.allows(
            "property", row.asset.home_location_id
        )
        assignment_visible = row.assignment_id is not None and access.allows(
            "property", incidents.home_of(assignment=row.assignment)
        )
        files = _files_context(request, user, access, row)
        # The value as it was named when the incident was reported (PROP-12).
        seen = (row.reported_condition_id, row.reported_at)
        reported_condition = (
            conditions.names_at(user.organization_id, [seen]).get((str(seen[0]), seen[1]))
            if row.reported_condition_id
            else None
        )
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("property incident unavailable (%s)", type(failure).__name__)
        return _unavailable(request, TEMPLATE, "Incident unavailable")
    for event in events:
        event.label = EVENT_LABELS.get(event.event_type, event.event_type)
    _label(row)
    return render(
        request,
        TEMPLATE,
        {
            "title": f"Incident: {row.subject}",
            "incident": row,
            "reported_condition": reported_condition,
            "events": events,
            "outcomes": outcomes,
            "recovered_choices": [
                (value, STATUS_LABELS[value]) for value in incidents.RECOVERED_STATUSES
            ],
            "asset_visible": asset_visible,
            "assignment_visible": assignment_visible,
            "max_reason": MAX_INCIDENT_REASON,
            "saved": SAVED_MESSAGES.get(request.GET.get("saved", "")) if error is None else None,
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **files,
        },
        status=status,
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def incident_detail(request, incident_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access, row, may_resolve = load_incident(user, incident_id)
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("property incident unavailable (%s)", type(failure).__name__)
        return _unavailable(request, TEMPLATE, "Incident unavailable")
    if row is None:
        raise Http404
    error, status = None, 200
    if request.method == "POST":
        if not may_resolve or request.POST.get("action") != "resolve":
            return _forbidden(request)
        try:
            command = _resolve_command(request, user, row)
        except (CommandRefused, ValueError):
            error, status = INVALID, 400
        else:
            error, status, _result = _run(request, user, command, REFUSALS)
            if status == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-incident", args=[row.pk]) + "?saved=1"
                )
    return detail_response(request, user, access, row, may_resolve, error=error, status=status)
