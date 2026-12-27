"""Files on a property incident (SPEC PHO-10, §17.10; issue #617 part B).

- ``POST /inventory/incidents/<id>/files/``: add one photo or PDF document. A file whose content
  starts ``%PDF-`` is a document, kept unaltered after its malware scan; anything else must be a
  photo, processed as a deficiency photo is (PHO-1, PHO-3, PHO-4). The file is written to the
  agency's file store before its command runs and removed again if the command refuses or
  replays; if the outcome is unknown it is kept, and the orphan sweep owns a leftover.
- ``GET /inventory/incidents/<id>/files/<file_id>/``: the file's content, for the PHO-10
  audience only. A photo is shown in the page, or downloaded with ``?download=1``; a document
  is always downloaded. A removed file is gone (410). Content comes from the server copy, or from
  the archive once the server copy has been removed. Never while viewing as another user.
- ``POST /inventory/incidents/<id>/files/<file_id>/remove/``: remove a file with a reason.
- ``POST /inventory/incidents/<id>/files/<file_id>/purge/``: an Administrator purges a removed
  file with a reason (PHO-7); the purge pipeline then deletes its copies.

Anyone outside the incident's audience gets a not-found answer (IAZ-5). The commands in
``cya.inventory.incident_files`` check every grant again under their locks.
"""

import logging
import uuid

from django.db import DatabaseError
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandRefused
from cya.deficiencies.photo_archive import PhotoArchiveUnavailable
from cya.deficiencies.record_uploads import (
    INVALID_UPLOAD,
    add_upload,
    content_of,
    file_response,
)
from cya.inventory import incident_files
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.incident_views import (
    INVALID,
    _forbidden,
    _unavailable,
    detail_response,
    load_incident,
)
from cya.inventory.models import PropertyIncidentFile
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)

REFUSALS = {
    "INCIDENT_NOT_FOUND": "That incident was not found.",
    "INCIDENT_RESOLVED": "This incident is resolved and takes no new files.",
    "FILE_LIMIT_REACHED": "This incident already holds 10 files. Remove one to add another.",
    "FILE_NOT_FOUND": "That file was not found.",
    "FILE_REMOVED": "That file was already removed.",
    "FILE_NOT_REMOVED": "Remove the file before purging it.",
    "FILE_PURGED": "That file was already purged.",
    "REASON_REQUIRED": "Give a reason.",
    "REASON_TOO_LONG": "Give a reason of up to 2,000 characters.",
    "INVALID_FILE": INVALID,
}


def _incident_for_files(request, incident_id):
    """``(user, access, row, may_resolve)`` when the user may see the incident's files; raises
    Http404 otherwise (IAZ-5)."""
    user = request.cya_user
    access, row, may_resolve = load_incident(user, incident_id)
    if row is None or not incident_files.may_see(user, access, row):
        raise Http404
    return user, access, row, may_resolve


def _saved(row, what):
    return HttpResponseRedirect(reverse("inventory-incident", args=[row.pk]) + f"?saved={what}")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["POST"])
def incident_file_add(request, incident_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    if getattr(request, "cya_view_as_context", None) is not None:
        return _forbidden(request)
    try:
        user, access, row, may_resolve = _incident_for_files(request, incident_id)
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("property incident unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/property_incident.html", "Incident unavailable")

    def failed(message, status):
        return detail_response(
            request, user, access, row, may_resolve, error=message, status=status
        )

    try:
        context = _context(user, _operation_id(request))
    except CommandRefused:
        return failed(INVALID, 400)
    error, status = add_upload(
        request,
        user.organization_id,
        lambda **values: _run(
            request,
            user,
            lambda: incident_files.add_file(incident_id=str(row.pk), **values, **context),
            REFUSALS,
        ),
    )
    if status == 403:
        return _forbidden(request)
    if error is not None:
        return failed(INVALID if error == INVALID_UPLOAD else error, status)
    return _saved(row, "file")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def incident_file(request, incident_id, file_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    if getattr(request, "cya_view_as_context", None) is not None:
        return _forbidden(request)
    if set(request.GET) - {"download"} or request.GET.getlist("download") not in ([], ["1"]):
        return HttpResponse(INVALID, status=400, content_type="text/plain; charset=utf-8")
    try:
        uuid.UUID(file_id)
        user, _access, row, _may_resolve = _incident_for_files(request, incident_id)
        file_row = (
            PropertyIncidentFile.objects.select_related("stored_file")
            .filter(organization_id=user.organization_id, incident=row, pk=file_id)
            .first()
        )
        if file_row is None:
            raise Http404
        if incident_files.is_removed(file_row):
            return HttpResponse(
                "This file was removed.", status=410, content_type="text/plain; charset=utf-8"
            )
        content = content_of(user.organization_id, file_row)
    except ValueError:
        raise Http404 from None
    except (DatabaseError, AuthorizationUnavailable, PhotoArchiveUnavailable) as failure:
        logger.error("incident file unavailable (%s)", type(failure).__name__)
        return HttpResponse(
            "The file can't be loaded just now. Try again later.",
            status=503,
            content_type="text/plain; charset=utf-8",
        )
    return file_response(
        file_row,
        content,
        f"incident-file-{file_row.sequence}",
        download=request.GET.get("download") == "1",
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["POST"])
def incident_file_remove(request, incident_id, file_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    if getattr(request, "cya_view_as_context", None) is not None:
        return _forbidden(request)
    try:
        uuid.UUID(file_id)
        # The uploader may remove their file while they can still see the incident, even
        # without seeing its files (PHO-10); anyone else needs to see the files.
        access, row, may_resolve = load_incident(user, incident_id)
        if row is None:
            raise Http404
        file_row = PropertyIncidentFile.objects.filter(
            organization_id=user.organization_id, incident=row, pk=file_id
        ).first()
        if file_row is not None and file_row.actor_user_id != user.pk:
            if not incident_files.may_see(user, access, row):
                file_row = None
    except ValueError:
        raise Http404 from None
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("property incident unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/property_incident.html", "Incident unavailable")
    if file_row is None:
        raise Http404
    try:
        context = _context(user, _operation_id(request))
    except CommandRefused:
        error, status = INVALID, 400
    else:
        error, status, _result = _run(
            request,
            user,
            lambda: incident_files.remove_file(
                file_id=str(file_row.pk), reason=request.POST.get("reason", ""), **context
            ),
            REFUSALS,
        )
        if status == 403:
            return _forbidden(request)
        if error is None:
            return _saved(row, "file-removed")
    return detail_response(request, user, access, row, may_resolve, error=error, status=status)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["POST"])
def incident_file_purge(request, incident_id, file_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    if getattr(request, "cya_view_as_context", None) is not None:
        return _forbidden(request)
    try:
        uuid.UUID(file_id)
        user, access, row, may_resolve = _incident_for_files(request, incident_id)
        file_row = PropertyIncidentFile.objects.filter(
            organization_id=user.organization_id, incident=row, pk=file_id
        ).first()
    except ValueError:
        raise Http404 from None
    except (DatabaseError, AuthorizationUnavailable) as failure:
        logger.error("property incident unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/property_incident.html", "Incident unavailable")
    if file_row is None:
        raise Http404
    try:
        context = _context(user, _operation_id(request))
    except CommandRefused:
        error, status = INVALID, 400
    else:
        error, status, _result = _run(
            request,
            user,
            lambda: incident_files.purge_file(
                file_id=str(file_row.pk), reason=request.POST.get("reason", ""), **context
            ),
            REFUSALS,
        )
        if status == 403:
            return _forbidden(request)
        if error is None:
            return _saved(row, "file-purged")
    return detail_response(request, user, access, row, may_resolve, error=error, status=status)
