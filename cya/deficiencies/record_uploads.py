"""Receiving and serving a record's photo or PDF document (SPEC PHO-10, PHO-11, §17.10).

A file whose content starts ``%PDF-`` is a document, kept unaltered after its malware scan;
anything else must be a photo, processed as a deficiency photo is (PHO-1, PHO-3, PHO-4). The pages
of each record check who may do this; these functions do not.
"""

import logging
import uuid

from django.conf import settings
from django.http import HttpResponse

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
from cya.routing import context as routing_context
from cya.stored_files.models import StoredFile, StoredFileEvent

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 20_000_000
MAX_EDGE = 2048
MAX_CONTENT_LENGTH = MAX_FILE_BYTES + 64_000
INVALID_UPLOAD = "INVALID_UPLOAD"
# PHO-5, with documents (PHO-10, PHO-11): shown before a file is chosen.
FILE_WARNING = (
    "Do not photograph patients, patient information or anything that identifies a person, "
    "and do not add documents that contain patient information."
)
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


def valid_file(kind, hashes, size_bytes, width, height):
    """Whether these describe a stored photo (with its width and height) or document (without)."""
    for value in hashes:
        if not isinstance(value, str) or len(value) != 64 or value.strip("0123456789abcdef"):
            return False
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int):
        return False
    if not 1 <= size_bytes <= MAX_FILE_BYTES:
        return False
    if kind == StoredFile.PDF:
        return width is None and height is None
    return kind == StoredFile.JPEG and all(
        isinstance(edge, int) and not isinstance(edge, bool) and 1 <= edge <= MAX_EDGE
        for edge in (width, height)
    )


def _peek_is_pdf(source):
    position = source.tell()
    try:
        source.seek(0)
        return is_pdf(source.read(len(PDF_SIGNATURE)))
    finally:
        source.seek(position)


def process(source):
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


def received(request):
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
    if source.size > MAX_FILE_BYTES:
        raise PhotoTooLarge("upload exceeds the size limit")
    return source


def add_upload(request, organization_id, run):
    """Store the uploaded file and record it with ``run``; ``(error, status)``, None when added.

    ``run(**values)`` runs the record's own command and answers ``(error, status, result)``, as the
    pages' own runners do. The file is written to the agency's store before the command and is
    removed again if the command refuses or replays. If the outcome is unknown it is kept, and the
    orphan sweep owns a leftover. The error is INVALID_UPLOAD for a malformed request.
    """
    stored_file_id = str(uuid.uuid4())
    file_kind = StoredFile.JPEG
    written = False
    try:
        source = received(request)
        if source is None:
            return INVALID_UPLOAD, 400
        original_hash = original_upload_sha256(source)
        file_kind, content, width, height = process(source)
        content_hash, size_bytes = write_file(
            settings.CYA_PHOTO_STORE_ROOT,
            organization_id,
            stored_file_id,
            content,
            kind=file_kind,
        )
        written = True
        error, status, result = run(
            stored_file_id=stored_file_id,
            kind=file_kind,
            original_sha256=original_hash,
            content_hash=content_hash,
            size_bytes=size_bytes,
            width=width,
            height=height,
        )
        if status == 503:
            # The command may have committed; keep the file, which the orphan sweep owns if not.
            written = False
        elif result is not None and not result.replayed:
            written = False  # the committed command owns the file
        return error, status
    except UPLOAD_ERRORS as failure:
        if isinstance(failure, PhotoStoreError):
            logger.exception("record file store unavailable")
        status, message = next(
            (status, message)
            for error, status, message in UPLOAD_FAILURES
            if isinstance(failure, error)
        )
        return message, status
    finally:
        if written:
            try:
                delete_file(
                    settings.CYA_PHOTO_STORE_ROOT,
                    organization_id,
                    stored_file_id,
                    kind=file_kind,
                )
            except PhotoStoreError:
                logger.exception("failed to clean an uncommitted record file")


def content_of(organization_id, file_row):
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


def file_response(file_row, content, name, *, download):
    """A photo shown in the page, or downloaded; a document is always downloaded (PHO-10)."""
    pdf = file_row.stored_file.kind == StoredFile.PDF
    response = HttpResponse(content, content_type="application/pdf" if pdf else "image/jpeg")
    response["Content-Disposition"] = (
        f'attachment; filename="{name}.{"pdf" if pdf else "jpg"}"' if pdf or download else "inline"
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
