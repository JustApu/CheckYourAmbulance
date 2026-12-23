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

from django.conf import settings
from django.db import DatabaseError
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandRefused
from cya.deficiencies.photo_archive import PhotoArchiveUnavailable, fetch_archive_file
from cya.deficiencies.photo_processing import (
    PDF_SIGNATURE,
    PhotoProcessingUnavailable,
    PhotoRefusedByScan,
    PhotoRejected,
    PhotoScanUnavailable,
    PhotoTooLarge,
    PhotoTooManyPixels,
    PhotoTypeNotAccepted,
    is_pdf,
    original_upload_sha256,
    process_upload,
    stage_document,
)
from cya.deficiencies.photo_store import PhotoStoreError, delete_file, read_file, write_file
from cya.deficiencies.stored_file_models import StoredFile, StoredFileEvent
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
from cya.routing import context as routing_context
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)

MAX_CONTENT_LENGTH = incident_files.MAX_FILE_BYTES + 64_000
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
# Upload failures before the command: (status, message).
UPLOAD_FAILURES = (
    (PhotoTooLarge, 413, "The file is larger than 20 MB."),
    (PhotoTypeNotAccepted, 415, "Add a JPEG, PNG or HEIC photo, or a PDF document."),
    (
        PhotoScanUnavailable,
        503,
        "The file could not be checked for malware just now, so it was not added. Try again later.",
    ),
    (PhotoProcessingUnavailable, 503, "Files can't be processed just now. Try again later."),
    (PhotoRefusedByScan, 422, "The malware check refused this file, so it was not added."),
    (PhotoTooManyPixels, 422, "The photo has too many pixels to add."),
    (PhotoRejected, 422, "The file could not be read."),
    (PhotoStoreError, 503, "Files can't be stored just now. Try again later."),
)
UPLOAD_ERRORS = tuple(error for error, _status, _message in UPLOAD_FAILURES)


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


def _peek_is_pdf(source):
    position = source.tell()
    try:
        source.seek(0)
        return is_pdf(source.read(len(PDF_SIGNATURE)))
    finally:
        source.seek(position)


def _process(source):
    """``(kind, content, width, height)`` for an accepted upload."""
    if _peek_is_pdf(source):
        content = stage_document(source, scanner_socket=settings.CYA_CLAMD_SOCKET)
        return StoredFile.PDF, content, None, None
    content, width, height = process_upload(
        source,
        scanner_socket=settings.CYA_CLAMD_SOCKET,
        decoder_socket=settings.CYA_PHOTO_DECODE_SOCKET,
    )
    return StoredFile.JPEG, content, width, height


def _upload(request):
    """The one uploaded file, or None for a malformed request."""
    content_length = request.META.get("CONTENT_LENGTH", "")
    if content_length:
        try:
            length = int(content_length)
        except ValueError:
            return None
        if length < 0:
            return None
        if length > MAX_CONTENT_LENGTH:
            raise PhotoTooLarge("upload exceeds the size limit")
    if not (request.content_type or "").startswith("multipart/form-data"):
        return None
    if set(request.FILES) != {"file"} or len(request.FILES.getlist("file")) != 1:
        return None
    source = request.FILES["file"]
    if source.size > incident_files.MAX_FILE_BYTES:
        raise PhotoTooLarge("upload exceeds the size limit")
    return source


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

    stored_file_id = str(uuid.uuid4())
    file_kind = StoredFile.JPEG
    written = False
    try:
        operation_id = _operation_id(request)
        source = _upload(request)
        if source is None:
            return failed(INVALID, 400)
        original_hash = original_upload_sha256(source)
        file_kind, content, width, height = _process(source)
        content_hash, size_bytes = write_file(
            settings.CYA_PHOTO_STORE_ROOT,
            user.organization_id,
            stored_file_id,
            content,
            kind=file_kind,
        )
        written = True
        context = _context(user, operation_id)
        error, status, result = _run(
            request,
            user,
            lambda: incident_files.add_file(
                incident_id=str(row.pk),
                stored_file_id=stored_file_id,
                kind=file_kind,
                original_sha256=original_hash,
                content_hash=content_hash,
                size_bytes=size_bytes,
                width=width,
                height=height,
                **context,
            ),
            REFUSALS,
        )
        if status == 503:
            # The command may have committed; keep the file, which the orphan sweep owns if not.
            written = False
        elif result is not None and not result.replayed:
            written = False  # the committed command owns the file
        if status == 403:
            return _forbidden(request)
        if error is not None:
            return failed(error, status)
        return _saved(row, "file")
    except CommandRefused:
        return failed(INVALID, 400)
    except UPLOAD_ERRORS as failure:
        if isinstance(failure, PhotoStoreError):
            logger.exception("incident file store unavailable")
        status, message = next(
            (status, message)
            for error, status, message in UPLOAD_FAILURES
            if isinstance(failure, error)
        )
        return failed(message, status)
    finally:
        if written:
            try:
                delete_file(
                    settings.CYA_PHOTO_STORE_ROOT,
                    user.organization_id,
                    stored_file_id,
                    kind=file_kind,
                )
            except PhotoStoreError:
                logger.exception("failed to clean an uncommitted incident file")


def _content(organization_id, file_row):
    """The file's bytes: the server copy, or the archive's once that copy is gone."""
    stored = file_row.stored_file
    try:
        content, content_hash = read_file(
            settings.CYA_PHOTO_STORE_ROOT, organization_id, stored.pk, kind=stored.kind
        )
    except PhotoStoreError:
        content, content_hash = None, None
    if content_hash == stored.content_hash:
        return content
    archived = (
        StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored.pk,
            event_type=StoredFileEvent.ARCHIVED,
        )
        .order_by("-sequence")
        .first()
    )
    if archived is None or not archived.archive_file_id:
        raise PhotoArchiveUnavailable("no confirmed archive copy")
    selection = routing_context.selected()
    if selection is not None and selection.offboarding_id is not None:
        # An offboarding agency makes no outbound call (TEN-14): only a kept server copy is read.
        raise PhotoArchiveUnavailable("archive reads are refused while the agency offboards")
    return fetch_archive_file(archived.archive_file_id, stored.content_hash)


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
        content = _content(user.organization_id, file_row)
    except ValueError:
        raise Http404 from None
    except (DatabaseError, AuthorizationUnavailable, PhotoArchiveUnavailable) as failure:
        logger.error("incident file unavailable (%s)", type(failure).__name__)
        return HttpResponse(
            "The file can't be loaded just now. Try again later.",
            status=503,
            content_type="text/plain; charset=utf-8",
        )
    if file_row.stored_file.kind == StoredFile.PDF:
        response = HttpResponse(content, content_type="application/pdf")
        disposition = f'attachment; filename="incident-file-{file_row.sequence}.pdf"'
    else:
        response = HttpResponse(content, content_type="image/jpeg")
        disposition = (
            f'attachment; filename="incident-file-{file_row.sequence}.jpg"'
            if request.GET.get("download") == "1"
            else "inline"
        )
    response["Content-Disposition"] = disposition
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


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
