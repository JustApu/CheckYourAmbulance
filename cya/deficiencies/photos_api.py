"""Authenticated API for private deficiency-photo records and image streams."""

import logging
import uuid
from datetime import UTC
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Exists, OuterRef
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.models import User
from cya.authorization.backend import AuthorizationUnavailable
from cya.authorization.policy import ResourceContext, permitted
from cya.core.audit_commands import CommandDenied, OperationConflict, OutcomeUnknown, RetryLater
from cya.core.audit_transactions import AuditPersistenceFailure
from cya.deficiencies import photo_commands, subjects
from cya.deficiencies.api import Rejected, _json_body, _reply
from cya.deficiencies.models import (
    Deficiency,
    DeficiencyPhoto,
    DeficiencyPhotoEvent,
    DeficiencyProjection,
    PhotoPurgeDelivery,
    PhotoPurgeOutbox,
    StoredFileEvent,
)
from cya.deficiencies.photo_archive import PhotoArchiveUnavailable, fetch_archive_file
from cya.deficiencies.photo_processing import (
    PhotoProcessingUnavailable,
    PhotoRefusedByScan,
    PhotoRejected,
    PhotoScanUnavailable,
    PhotoTooLarge,
    PhotoTooManyPixels,
    PhotoTypeNotAccepted,
    original_upload_sha256,
    process_upload,
)
from cya.deficiencies.photo_store import PhotoStoreError, delete_file, read_file, write_file
from cya.deficiencies.service import DeficiencyError, canonical
from cya.deficiencies.transitions import ACTIVE_STATUSES
from cya.inspections.workflow_views import roles_for

logger = logging.getLogger(__name__)

JSON_FIELDS = frozenset({"operation_id", "reason"})
MAX_CONTENT_LENGTH = 20_000_000 + 64_000
MAX_PHOTOS = 10
MAX_REMOVED_PAGE = 50
PHOTO_WARNING = (
    "Do not photograph patients, patient information or anything that identifies a person."
)


def _correlation_id():
    return str(uuid.uuid4())


def _parent(user, deficiency_id, about_asset=False):
    """The problem, if it is of the kind of the route that asks: a vehicle's or an asset's."""
    try:
        deficiency_id = canonical(deficiency_id, "deficiency_id")
    except DeficiencyError:
        return None
    if about_asset:
        return Deficiency.all_subjects.filter(
            organization_id=user.organization_id, pk=deficiency_id, asset_id__isnull=False
        ).first()
    return Deficiency.objects.filter(
        organization_id=user.organization_id,
        pk=deficiency_id,
        vehicle_id__isnull=False,
    ).first()


def _policy(user, roles, about_asset):
    """``may(action, author_id=None)`` by the policy of the problem's module (MAZ-6)."""
    if about_asset:
        return subjects.asset_access(user).may

    def may(action, *, author_id=None):
        context = None if author_id is None else ResourceContext(author_id=author_id)
        return permitted(action, str(user.pk), roles, context=context)

    return may


def _failure(error, correlation_id):
    if isinstance(error, Rejected):
        return _reply(error.status, error.code, correlation_id, error.field_errors)
    if isinstance(error, DeficiencyError):
        fields = [(error.path, error.code)] if error.path else []
        return _reply(error.status, error.code, correlation_id, fields)
    if isinstance(error, CommandDenied):
        return _reply(403, "FORBIDDEN", correlation_id)
    if isinstance(error, OperationConflict):
        return _reply(409, "OPERATION_OWNED_BY_ANOTHER_ACTOR", correlation_id)
    if isinstance(error, AuditPersistenceFailure):
        return _reply(503, "AUDIT_UNAVAILABLE", correlation_id)
    if isinstance(error, AuthorizationUnavailable):
        return _reply(503, "CONFIGURATION_UNAVAILABLE", correlation_id)
    if isinstance(error, (RetryLater, OutcomeUnknown, DatabaseError)):
        return _reply(503, "RETRY_LATER", correlation_id)
    logger.exception("deficiency photo operation failed")
    return _reply(503, "PHOTO_UNAVAILABLE", correlation_id)


def _event_rows(photos, organization_id):
    ids = [row.pk for row in photos]
    by_photo = {identifier: [] for identifier in ids}
    for event in (
        DeficiencyPhotoEvent.objects.filter(organization_id=organization_id, photo_id__in=ids)
        .select_related("actor_user")
        .order_by("photo_id", "sequence")
    ):
        by_photo[event.photo_id].append(event)
    return by_photo


def _display_time(value, zone):
    return value.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S %Z")


def _is_troubleshooting(request):
    return getattr(request, "cya_view_as_context", None) is not None


def _serialize_photo(user, may, photo, events, zone, troubleshooting, about_asset=False):
    if troubleshooting:
        # PHO-6: during view-as, a photo's existence, uploader and time are the only details
        # disclosed. In particular, do not reveal removal/purge status, reasons or actors.
        return {
            "id": str(photo.pk),
            "added_at": photo.recorded_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "added_at_display": _display_time(photo.recorded_at, zone),
            "added_by": {
                "id": str(photo.actor_user_id),
                "display_name": photo.actor_user.display_name,
            },
            "image_url": None,
        }
    removal = next(
        (event for event in events if event.event_type == DeficiencyPhotoEvent.REMOVE), None
    )
    purge = next(
        (event for event in events if event.event_type == DeficiencyPhotoEvent.PURGE), None
    )
    delivery = None
    if purge is not None:
        delivery = (
            PhotoPurgeDelivery.objects.filter(
                organization_id=user.organization_id,
                outbox__photo_id=photo.pk,
            )
            .select_related("outbox")
            .first()
        )
    purged = purge is not None
    removed = removal is not None
    state = "PURGED" if purged and delivery else "REMOVED" if removed else "ACTIVE"
    image_url = None
    if not troubleshooting and not removed and not purged:
        if about_asset:
            image_url = f"{subjects.problem_link(photo.deficiency_id)}photos/{photo.pk}/image"
        else:
            image_url = reverse(
                "api-deficiency-photo-image",
                kwargs={"deficiency_id": str(photo.deficiency_id), "photo_id": str(photo.pk)},
            )
    can_remove = (
        not removed
        and not purged
        and may("remove_deficiency_photo", author_id=str(photo.actor_user_id))
    )
    can_purge = bool(removed and not purged and may("purge_deficiency_photo"))
    row = {
        "id": str(photo.pk),
        "added_at": photo.recorded_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "added_at_display": _display_time(photo.recorded_at, zone),
        "added_by": {"id": str(photo.actor_user_id), "display_name": photo.actor_user.display_name},
        "width": photo.stored_file.width,
        "height": photo.stored_file.height,
        "size_bytes": photo.stored_file.size_bytes,
        "state": state,
        "image_url": image_url,
        "can_remove": can_remove,
        "can_purge": can_purge,
        "removal": None,
        "purge": None,
    }
    if removal is not None:
        removal_by = (
            {
                "id": str(removal.actor_user_id),
                "display_name": removal.actor_user.display_name,
            }
            if removal.actor_user_id
            else {
                "id": removal.service_identity,
                "display_name": "Restore process",
                "kind": "SERVICE",
                "service_identity": removal.service_identity,
            }
        )
        row["removal"] = {
            "at": removal.recorded_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "at_display": _display_time(removal.recorded_at, zone),
            "by": removal_by,
            "reason": removal.reason,
        }
    if purge is not None:
        purge_outbox = (
            PhotoPurgeOutbox.objects.filter(organization_id=user.organization_id, photo_id=photo.pk)
            .select_related("actor_user")
            .first()
        )
        purge_actor = purge.actor_user or (
            purge_outbox.actor_user if purge_outbox is not None else None
        )
        purge_actor_id = (
            str(purge.actor_user_id)
            if purge.actor_user_id
            else str(purge_outbox.request_actor_id)
            if purge_outbox is not None
            else ""
        )
        restored_by_service = bool(
            purge_outbox and purge_outbox.service_identity == "worker.photo_purge_restore"
        )
        if restored_by_service:
            requested_by = User.objects.filter(
                organization_id=user.organization_id,
                pk=purge_outbox.request_actor_id,
            ).first()
            purge_actor_id = purge_outbox.service_identity
            purge_actor_name = "Restore process"
        else:
            requested_by = None
            purge_actor_name = (
                purge_actor.display_name
                if purge_actor is not None
                else "User not in restored snapshot"
            )
        row["purge"] = {
            "at": purge.recorded_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "at_display": _display_time(purge.recorded_at, zone),
            "by": {
                "id": purge_actor_id,
                "display_name": purge_actor_name,
                **(
                    {
                        "kind": "SERVICE",
                        "service_identity": purge_outbox.service_identity,
                    }
                    if restored_by_service
                    else {}
                ),
            },
            "reason": purge.reason,
            "state": "RECORDED" if delivery else "PENDING",
        }
        if restored_by_service:
            row["purge"]["requested_by"] = {
                "id": str(purge_outbox.request_actor_id),
                "display_name": (
                    requested_by.display_name
                    if requested_by is not None
                    else "User not in restored snapshot"
                ),
            }
    return row


@never_cache
@require_http_methods(["GET", "POST"])
def photos(request, deficiency_id, about_asset=False):
    correlation_id = _correlation_id()
    user = getattr(request, "cya_user", None)
    if user is None:
        return _reply(401, "AUTHENTICATION_REQUIRED", correlation_id)
    deficiency = _parent(user, deficiency_id, about_asset)
    if deficiency is None:
        return _reply(404, "NOT_FOUND", correlation_id)
    if request.method == "POST":
        return _add_photo(request, user, deficiency, correlation_id, about_asset)

    try:
        if set(request.GET) - {"removed_before"} or len(request.GET.getlist("removed_before")) > 1:
            return _reply(400, "MALFORMED_REQUEST", correlation_id)
        cursor = request.GET.get("removed_before")
        try:
            removed_before = int(cursor) if cursor is not None else None
            if removed_before is not None and removed_before < 1:
                raise ValueError
        except ValueError:
            return _reply(400, "MALFORMED_REQUEST", correlation_id)
        removal_exists = DeficiencyPhotoEvent.objects.filter(
            organization_id=user.organization_id,
            photo_id=OuterRef("pk"),
            event_type=DeficiencyPhotoEvent.REMOVE,
        )
        photo_query = DeficiencyPhoto.objects.filter(
            organization_id=user.organization_id, deficiency_id=deficiency.pk
        ).annotate(has_removal=Exists(removal_exists))
        active_photos = list(
            photo_query.filter(has_removal=False)
            .select_related("actor_user", "stored_file")
            .order_by("sequence")[:MAX_PHOTOS]
        )
        removed_query = photo_query.filter(has_removal=True)
        removed_total = removed_query.count()
        if removed_before is not None:
            removed_query = removed_query.filter(sequence__lt=removed_before)
        removed_page = list(
            removed_query.select_related("actor_user", "stored_file").order_by("-sequence")[
                : MAX_REMOVED_PAGE + 1
            ]
        )
        removed_has_more = len(removed_page) > MAX_REMOVED_PAGE
        removed_photos = removed_page[:MAX_REMOVED_PAGE]
        removed_next_cursor = (
            removed_photos[-1].sequence if removed_has_more and removed_photos else None
        )
        photos = active_photos + removed_photos
        events = _event_rows(photos, user.organization_id)
        may = _policy(user, roles_for(user), about_asset)
        troubleshooting = _is_troubleshooting(request)
        projection = (
            DeficiencyProjection.all_subjects.filter(
                organization_id=user.organization_id, deficiency_id=deficiency.pk
            )
            .values("status")
            .first()
        )
        zone = ZoneInfo(user.organization.station_zone)
        rows = [
            _serialize_photo(user, may, photo, events[photo.pk], zone, troubleshooting, about_asset)
            for photo in photos
        ]
        active = rows[: len(active_photos)]
        removed = [] if troubleshooting else rows[len(active_photos) :]
        return JsonResponse(
            {
                "status": "OK",
                "correlation_id": correlation_id,
                "limits": {
                    "max_bytes": 20_000_000,
                    "max_photos": MAX_PHOTOS,
                    "remaining": max(0, MAX_PHOTOS - len(active)),
                    "accepted": ["JPEG", "PNG", "HEIC"],
                    "warning": PHOTO_WARNING,
                    "can_add": bool(
                        not troubleshooting
                        and projection
                        and projection["status"] in ACTIVE_STATUSES
                        and len(active) < MAX_PHOTOS
                        and may("add_deficiency_photo")
                    ),
                },
                "photos": active,
                "removed": removed,
                "removed_total": 0 if troubleshooting else removed_total,
                "removed_next_cursor": None if troubleshooting else removed_next_cursor,
                "removed_has_more": False if troubleshooting else removed_has_more,
                "images_withheld": troubleshooting,
            }
        )
    except (DatabaseError, AuthorizationUnavailable):
        logger.exception("deficiency photo list is unavailable")
        return _reply(503, "PHOTO_UNAVAILABLE", correlation_id)


def _add_photo(request, user, deficiency, correlation_id, about_asset=False):
    projection = (
        DeficiencyProjection.all_subjects.filter(
            organization_id=user.organization_id, deficiency_id=deficiency.pk
        )
        .values("status")
        .first()
    )
    if projection is None:
        return _reply(404, "NOT_FOUND", correlation_id)
    if projection["status"] not in ACTIVE_STATUSES:
        return _reply(409, "DEFICIENCY_CLOSED", correlation_id)
    if not _policy(user, roles_for(user), about_asset)("add_deficiency_photo"):
        return _reply(403, "FORBIDDEN", correlation_id)
    content_length = request.META.get("CONTENT_LENGTH", "")
    if content_length:
        try:
            length = int(content_length)
            if length < 0:
                raise ValueError
            if length > MAX_CONTENT_LENGTH:
                return _reply(413, "PHOTO_TOO_LARGE", correlation_id)
        except ValueError:
            return _reply(400, "MALFORMED_REQUEST", correlation_id)
    if not (request.content_type or "").startswith("multipart/form-data"):
        return _reply(400, "MALFORMED_REQUEST", correlation_id)
    if (
        set(request.POST) != {"operation_id"}
        or len(request.POST.getlist("operation_id")) != 1
        or set(request.FILES) != {"photo"}
    ):
        return _reply(400, "MALFORMED_REQUEST", correlation_id)
    uploads = request.FILES.getlist("photo")
    if len(uploads) != 1:
        return _reply(400, "MALFORMED_REQUEST", correlation_id)
    source = uploads[0]
    if source.size > 20_000_000:
        return _reply(413, "PHOTO_TOO_LARGE", correlation_id)
    operation_id = request.POST.get("operation_id", "")
    try:
        operation_id = canonical(operation_id, "operation_id")
        if uuid.UUID(operation_id).version != 4:
            raise ValueError
    except (DeficiencyError, ValueError):
        return _reply(400, "MALFORMED_REQUEST", correlation_id, [("operation_id", "INVALID")])
    stored_file_id = str(uuid.uuid4())
    stored_file_written = False
    try:
        original_hash = original_upload_sha256(source)
        jpeg, width, height = process_upload(
            source,
            scanner_socket=settings.CYA_CLAMD_SOCKET,
            decoder_socket=settings.CYA_PHOTO_DECODE_SOCKET,
        )
        content_hash, size_bytes = write_file(
            settings.CYA_PHOTO_STORE_ROOT,
            user.organization_id,
            stored_file_id,
            jpeg,
        )
        stored_file_written = True
        result = photo_commands.add_photo(
            organization_id=str(user.organization_id),
            actor_id=str(user.pk),
            deficiency_id=str(deficiency.pk),
            operation_id=operation_id,
            original_sha256=original_hash,
            content_hash=content_hash,
            stored_file_id=stored_file_id,
            width=width,
            height=height,
            size_bytes=size_bytes,
            correlation_id=correlation_id,
            request_attempt_id=str(uuid.uuid4()),
            about_asset=about_asset,
        )
        if result.replayed:
            try:
                delete_file(settings.CYA_PHOTO_STORE_ROOT, user.organization_id, stored_file_id)
            except PhotoStoreError:
                # The command already committed. The periodic orphan sweep owns this leftover.
                logger.exception("replayed photo upload left an orphaned private file")
            stored_file_written = False
        else:
            # A confirmed command owns the file, even if its response has to be retried.
            stored_file_written = False
        if result.operation_reused:
            return _reply(409, "OPERATION_REUSED", correlation_id, [("operation_id", "REUSED")])
        return JsonResponse(
            {
                "status": "COMMITTED",
                "operation_id": operation_id,
                "correlation_id": result.correlation_id,
                "result": result.body,
            },
            status=result.status,
        )
    except PhotoTooLarge:
        return _reply(413, "PHOTO_TOO_LARGE", correlation_id)
    except PhotoTypeNotAccepted:
        return _reply(415, "PHOTO_TYPE_NOT_ACCEPTED", correlation_id)
    except PhotoScanUnavailable:
        return _reply(503, "SCAN_UNAVAILABLE", correlation_id)
    except PhotoProcessingUnavailable:
        return _reply(503, "PHOTO_PROCESSOR_UNAVAILABLE", correlation_id)
    except PhotoRefusedByScan:
        return _reply(422, "PHOTO_REFUSED_BY_SCAN", correlation_id)
    except PhotoTooManyPixels:
        return _reply(422, "PHOTO_TOO_MANY_PIXELS", correlation_id)
    except PhotoRejected:
        return _reply(422, "PHOTO_UNREADABLE", correlation_id)
    except PhotoStoreError:
        logger.exception("private photo store unavailable")
        return _reply(503, "PHOTO_STORAGE_UNAVAILABLE", correlation_id)
    except Exception as error:
        if isinstance(error, (OutcomeUnknown, AuditPersistenceFailure, DatabaseError)):
            # The agency commit may have succeeded; preserve the file for receipt reconciliation.
            stored_file_written = False
        if isinstance(
            error,
            (
                DeficiencyError,
                CommandDenied,
                OperationConflict,
                RetryLater,
                OutcomeUnknown,
                AuditPersistenceFailure,
                AuthorizationUnavailable,
                DatabaseError,
            ),
        ):
            return _failure(error, correlation_id)
        logger.exception("deficiency photo upload failed")
        return _reply(503, "PHOTO_UNAVAILABLE", correlation_id)
    finally:
        if stored_file_written:
            try:
                delete_file(settings.CYA_PHOTO_STORE_ROOT, user.organization_id, stored_file_id)
            except PhotoStoreError:
                logger.exception("failed to clean uncommitted photo file")


@never_cache
@require_http_methods(["GET"])
def photo_image(request, deficiency_id, photo_id, about_asset=False):
    correlation_id = _correlation_id()
    user = getattr(request, "cya_user", None)
    if user is None:
        return _reply(401, "AUTHENTICATION_REQUIRED", correlation_id)
    if getattr(request, "cya_view_as_context", None) is not None:
        return _reply(403, "NOT_PERMITTED", correlation_id)
    if set(request.GET) - {"download"} or len(request.GET.getlist("download")) > 1:
        return _reply(400, "MALFORMED_REQUEST", correlation_id)
    if request.GET.get("download") not in (None, "1"):
        return _reply(400, "MALFORMED_REQUEST", correlation_id)
    try:
        deficiency_id = canonical(deficiency_id, "deficiency_id")
        photo_id = canonical(photo_id, "photo_id")
    except DeficiencyError:
        return _reply(404, "NOT_FOUND", correlation_id)
    photo = (
        DeficiencyPhoto.objects.filter(
            organization_id=user.organization_id,
            deficiency_id=deficiency_id,
            pk=photo_id,
            deficiency__asset_id__isnull=not about_asset,
        )
        .select_related("stored_file")
        .first()
    )
    if photo is None:
        return _reply(404, "NOT_FOUND", correlation_id)
    event_types = set(
        DeficiencyPhotoEvent.objects.filter(
            organization_id=user.organization_id, photo_id=photo.pk
        ).values_list("event_type", flat=True)
    )
    if DeficiencyPhotoEvent.PURGE in event_types:
        return _reply(410, "PHOTO_PURGED", correlation_id)
    if DeficiencyPhotoEvent.REMOVE in event_types:
        return _reply(410, "PHOTO_REMOVED", correlation_id)
    try:
        try:
            content, content_hash = read_file(
                settings.CYA_PHOTO_STORE_ROOT, user.organization_id, photo.stored_file_id
            )
        except PhotoStoreError:
            content, content_hash = None, None
        if content_hash != photo.stored_file.content_hash:
            archived = (
                StoredFileEvent.objects.filter(
                    organization_id=user.organization_id,
                    stored_file_id=photo.stored_file_id,
                    event_type=StoredFileEvent.ARCHIVED,
                )
                .order_by("-sequence")
                .first()
            )
            if archived is None or not archived.archive_file_id:
                return _reply(503, "PHOTO_ARCHIVE_UNAVAILABLE", correlation_id)
            content = fetch_archive_file(archived.archive_file_id, photo.stored_file.content_hash)
    except (PhotoArchiveUnavailable, DatabaseError):
        logger.exception("photo archive is unavailable")
        return _reply(503, "PHOTO_ARCHIVE_UNAVAILABLE", correlation_id)
    response = HttpResponse(content, content_type="image/jpeg")
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'"
    if request.GET.get("download") == "1":
        response["Content-Disposition"] = f'attachment; filename="photo-{photo.sequence}.jpg"'
    else:
        response["Content-Disposition"] = "inline"
    return response


@never_cache
@require_http_methods(["POST"])
def photo_removals(request, deficiency_id, photo_id, about_asset=False):
    return _event_post(request, deficiency_id, photo_id, remove=True, about_asset=about_asset)


@never_cache
@require_http_methods(["POST"])
def photo_purges(request, deficiency_id, photo_id, about_asset=False):
    return _event_post(request, deficiency_id, photo_id, remove=False, about_asset=about_asset)


def _event_post(request, deficiency_id, photo_id, *, remove, about_asset):
    correlation_id = _correlation_id()
    user = getattr(request, "cya_user", None)
    if user is None:
        return _reply(401, "AUTHENTICATION_REQUIRED", correlation_id)
    if _parent(user, deficiency_id, about_asset) is None:
        return _reply(404, "NOT_FOUND", correlation_id)
    try:
        body = _json_body(request, JSON_FIELDS)
        args = {
            "organization_id": str(user.organization_id),
            "actor_id": str(user.pk),
            "deficiency_id": deficiency_id,
            "photo_id": photo_id,
            "operation_id": body["operation_id"],
            "reason": body["reason"],
            "correlation_id": correlation_id,
            "request_attempt_id": str(uuid.uuid4()),
            "about_asset": about_asset,
        }
        result = (
            photo_commands.remove_photo(**args) if remove else photo_commands.purge_photo(**args)
        )
        if result.operation_reused:
            return _reply(409, "OPERATION_REUSED", correlation_id, [("operation_id", "REUSED")])
        return JsonResponse(
            {
                "status": "COMMITTED",
                "operation_id": body["operation_id"],
                "correlation_id": result.correlation_id,
                "result": result.body,
            },
            status=result.status,
        )
    except Exception as error:
        return _failure(error, correlation_id)
