"""Per-agency photo archive and server-copy lifecycle jobs (SPEC §17.10)."""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.fields.json import KT
from django.utils import timezone

from cya.accounts.models import Organization
from cya.authorization.persistence import digest
from cya.core.audit_commands import (
    Actor,
    OperationConflict,
    OutcomeUnknown,
    Plan,
    RetryLater,
    run_command,
)
from cya.core.audit_transactions import AuditPersistenceFailure
from cya.core.models import CommandReceipt
from cya.deficiencies.photo_archive import (
    PhotoArchiveUnavailable,
    archive_file,
    archive_object_id,
    fetch_archive_file,
)
from cya.deficiencies.photo_purge_spool import (
    PhotoPurgeSpoolError,
    pending_records,
    read_record,
    replace_record,
)
from cya.deficiencies.photo_store import PhotoStoreError, delete_file, read_file, write_file
from cya.deficiencies.stored_file_owners import files_of, lock_registered_owner
from cya.routing.modules import CORE
from cya.stored_files.models import PhotoPurgeOutbox, StoredFile, StoredFileEvent
from cya.vehicle_checks.facade import (
    ACTIVE_STATUSES,
    CLOSED_ADMINISTRATOR,
    CLOSED_UNVERIFIABLE,
    CLOSED_VERIFIED,
    DeficiencyLock,
    DeficiencyPhoto,
    DeficiencyProjection,
    PhotoPurgeDelivery,
)
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
ARCHIVE_SERVICE = "worker.photo_archive"
ARCHIVE_COMMAND = "DEFICIENCY_PHOTO_ARCHIVE"
ARCHIVE_INTENT_COMMAND = "DEFICIENCY_PHOTO_ARCHIVE_UPLOAD_INTENT"
ARCHIVE_CLEANUP_COMMAND = "DEFICIENCY_PHOTO_ARCHIVE_LATE_PURGE_CLEANUP"
ARCHIVE_PAGE = 100
ARCHIVE_ALERT_AFTER = timedelta(minutes=15)
SERVER_RETENTION = timedelta(days=30)
RETENTION_SERVICE = "worker.photo_retention"
RETENTION_COMMAND = "DEFICIENCY_PHOTO_SERVER_COPY_REMOVE"
RETENTION_PAGE = 100
RESTORE_SERVICE = "worker.photo_restore"
RESTORE_COMMAND = "DEFICIENCY_PHOTO_SERVER_COPY_RESTORE"
RESTORE_PAGE = 100
PURGE_CLEANUP_SERVICE = "worker.photo_purge_cleanup"
PURGE_CLEANUP_COMMAND = "DEFICIENCY_PHOTO_PURGE_SERVER_COPY_REMOVE"


@dataclass
class PhotoArchiveReport:
    archived: int = 0
    already: int = 0
    skipped: int = 0
    errors: int = 0
    pending: int = 0
    oldest_pending_at: datetime | None = None
    overdue: bool = False
    late_archive_cleanups: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class PhotoRetentionReport:
    removed: int = 0
    already: int = 0
    skipped: int = 0
    errors: int = 0


@dataclass
class PhotoRestoreReport:
    restored: int = 0
    already: int = 0
    skipped: int = 0
    errors: int = 0


@dataclass
class PhotoPurgeCleanupReport:
    removed: int = 0
    already: int = 0
    skipped: int = 0
    errors: int = 0


def _key(file_id, content_hash):
    return json.dumps([str(file_id), content_hash], separators=(",", ":"))


def _lock_file_owner(organization_id, file_id, when):
    """Lock the record that owns a stored file: its deficiency's lock row for a deficiency
    photo, or the owner another app registered (a property incident, PHO-10)."""
    photo = None
    if DeficiencyPhoto is not None:  # None in a test install without Ambulance checks (#720)
        photo = (
            DeficiencyPhoto.objects.filter(organization_id=organization_id, stored_file_id=file_id)
            .values("deficiency_id")
            .first()
        )
    if photo is None:
        if lock_registered_owner(organization_id, file_id):
            return
        raise PhotoStoreError(f"photo metadata is missing {when} archive upload")
    lock = (
        DeficiencyLock.objects.select_for_update()
        .filter(organization_id=organization_id, deficiency_id=photo["deficiency_id"])
        .first()
    )
    if lock is None:
        raise PhotoStoreError("deficiency lock is missing")


def _record_archived(organization_id, file_id, content_hash, content, kind="JPEG"):
    archive_id = archive_object_id(organization_id, file_id, kind=kind)
    job_key = _key(file_id, content_hash)
    operation_id = str(
        worker_operation_id(organization_id, ARCHIVE_SERVICE, ARCHIVE_COMMAND, job_key)
    )
    correlation_id = str(uuid4())
    recorded_at = timezone.now()

    # External I/O must stay outside run_command's durable transaction. A separately committed
    # upload-intent receipt is written before this call; if this process crashes during/after the
    # external write, the recurring job can still report a late object after purge.
    upload_error = None
    try:
        archive_file(organization_id, file_id, content, content_hash, kind=kind)
    except PhotoArchiveUnavailable as exc:
        upload_error = exc

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoArchiveUnavailable("organization is inactive")
        return Actor(service_identity=ARCHIVE_SERVICE, job_key=job_key)

    def prepare(_actor):
        _lock_file_owner(organization_id, file_id, "during")
        if StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=file_id,
            event_type=StoredFileEvent.PURGED,
        ).exists():
            purge_id = (
                PhotoPurgeOutbox.objects.filter(
                    organization_id=organization_id,
                    stored_file_id=file_id,
                )
                .values_list("pk", flat=True)
                .first()
            )
            return Plan(
                response_body={
                    "code": "PHOTO_ARCHIVE_SKIPPED_PURGED",
                    "stored_file_id": file_id,
                    "purge_id": str(purge_id) if purge_id else None,
                },
                apply=lambda _receipt, _actor: None,
                response_status=200,
                target_type="STORED_FILE",
                target_id=file_id,
                recorded_at=recorded_at,
            )
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != content_hash:
            raise PhotoStoreError("photo metadata changed during archive upload")
        if upload_error is not None:
            raise upload_error
        prior = StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=file_id,
            event_type=StoredFileEvent.ARCHIVED,
        ).first()
        if prior is not None:
            return Plan(
                response_body={"code": "PHOTO_ALREADY_ARCHIVED", "stored_file_id": file_id},
                apply=lambda _receipt, _actor: None,
                response_status=200,
                target_type="STORED_FILE",
                target_id=file_id,
                recorded_at=recorded_at,
            )

        sequence = (
            StoredFileEvent.objects.filter(organization_id=organization_id, stored_file_id=file_id)
            .order_by("-sequence")
            .values_list("sequence", flat=True)
            .first()
            or 0
        ) + 1

        def apply(receipt, actor):
            StoredFileEvent.objects.create(
                organization_id=organization_id,
                stored_file=stored_file,
                command=receipt,
                operation_id=operation_id,
                sequence=sequence,
                event_type=StoredFileEvent.ARCHIVED,
                recorded_at=recorded_at,
                actor_user=actor.user,
                actor_roles_at_time=list(actor.roles),
                archive_file_id=archive_id,
            )

        return Plan(
            response_body={"code": "PHOTO_ARCHIVED", "stored_file_id": file_id},
            apply=apply,
            response_status=200,
            target_type="STORED_FILE",
            target_id=file_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"stored_file_id": file_id, "content_hash": content_hash},
            },
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7): it archives an incident file of an Inventory-only agency too
    # (PHO-10), so the agency's modules do not gate it, as its job's do not (JOB_MODULES).
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=ARCHIVE_COMMAND,
        request_digest=digest(
            {"stored_file_id": file_id, "content_hash": content_hash, "archive_file_id": archive_id}
        ),
        correlation_id=correlation_id,
        request_attempt_id=str(uuid4()),
        authorize=authorize,
        prepare=prepare,
    )


def _record_archive_upload_intent(organization_id, file_id, content_hash):
    """Commit a durable marker before an archive write can outlive its worker process."""
    job_key = _key(file_id, content_hash)
    operation_id = str(
        worker_operation_id(organization_id, ARCHIVE_SERVICE, ARCHIVE_INTENT_COMMAND, job_key)
    )
    correlation_id = str(uuid4())
    recorded_at = timezone.now()

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoArchiveUnavailable("organization is inactive")
        return Actor(service_identity=ARCHIVE_SERVICE, job_key=job_key)

    def prepare(_actor):
        _lock_file_owner(organization_id, file_id, "before")
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != content_hash:
            raise PhotoStoreError("photo metadata changed before archive upload")
        if StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=file_id,
            event_type__in=(StoredFileEvent.PURGED, StoredFileEvent.ARCHIVED),
        ).exists():
            return Plan(
                response_body={
                    "code": "PHOTO_ARCHIVE_INTENT_SKIPPED",
                    "stored_file_id": file_id,
                },
                apply=lambda _receipt, _actor: None,
                target_type="STORED_FILE",
                target_id=file_id,
                recorded_at=recorded_at,
            )
        return Plan(
            response_body={"code": "PHOTO_ARCHIVE_UPLOAD_INTENDED", "stored_file_id": file_id},
            apply=lambda _receipt, _actor: None,
            target_type="STORED_FILE",
            target_id=file_id,
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7): it archives an incident file of an Inventory-only agency too
    # (PHO-10), so the agency's modules do not gate it, as its job's do not (JOB_MODULES).
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=ARCHIVE_INTENT_COMMAND,
        request_digest=digest({"stored_file_id": file_id, "content_hash": content_hash}),
        correlation_id=correlation_id,
        request_attempt_id=str(uuid4()),
        authorize=authorize,
        prepare=prepare,
    )


def _record_late_archive_upload_marker(organization_id, file_id, purge_id):
    """Record a routing audit marker so the operator report reopens a previously deleted purge."""
    from cya.routing.audit import RoutingActor, record_change
    from cya.routing.context import ROUTING_ALIAS
    from cya.routing.models import RoutingPhotoPurge

    job_key = json.dumps([str(purge_id), str(file_id)], separators=(",", ":"))
    operation_id = str(
        worker_operation_id(
            organization_id, ARCHIVE_SERVICE, "DEFICIENCY_PHOTO_ARCHIVE_LATE_UPLOAD", job_key
        )
    )
    with transaction.atomic(using=ROUTING_ALIAS):
        purge = (
            RoutingPhotoPurge.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=purge_id, agency_id=organization_id, file_identifier=file_id)
            .first()
        )
        if purge is None:
            raise PhotoArchiveUnavailable("routing purge marker is not available")
        result = record_change(
            operation_id=operation_id,
            actor=RoutingActor.anonymous("photo archive worker"),
            action="DEFICIENCY_PHOTO_ARCHIVE_LATE_UPLOAD",
            target=("stored_file", file_id),
            prior=None,
            new={"purge_id": str(purge_id), "file_identifier": str(file_id)},
            agency=organization_id,
        )
    return result.event


def _record_late_archive_cleanup_confirmed(organization_id, file_id):
    """Audit that an operator's later routing event verified the late archive cleanup."""
    job_key = json.dumps([str(file_id)], separators=(",", ":"))
    operation_id = str(
        worker_operation_id(organization_id, ARCHIVE_SERVICE, ARCHIVE_CLEANUP_COMMAND, job_key)
    )
    correlation_id = str(uuid4())
    recorded_at = timezone.now()

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoArchiveUnavailable("organization is inactive")
        return Actor(service_identity=ARCHIVE_SERVICE, job_key=job_key)

    def prepare(_actor):
        photo = (
            DeficiencyPhoto.objects.filter(organization_id=organization_id, stored_file_id=file_id)
            .values("deficiency_id")
            .first()
        )
        if photo is None:
            raise PhotoStoreError("photo metadata is missing during late archive cleanup")
        lock = (
            DeficiencyLock.objects.select_for_update()
            .filter(organization_id=organization_id, deficiency_id=photo["deficiency_id"])
            .first()
        )
        if (
            lock is None
            or not StoredFileEvent.objects.filter(
                organization_id=organization_id,
                stored_file_id=file_id,
                event_type=StoredFileEvent.PURGED,
            ).exists()
        ):
            raise PhotoStoreError("late archive cleanup confirmation has no purge marker")
        return Plan(
            response_body={
                "code": "PHOTO_LATE_ARCHIVE_CLEANUP_CONFIRMED",
                "stored_file_id": str(file_id),
            },
            apply=lambda _receipt, _actor: None,
            response_status=200,
            target_type="STORED_FILE",
            target_id=str(file_id),
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7): it confirms a late copy's cleanup for an incident file of an
    # Inventory-only agency too (PHO-10), as its job is core (JOB_MODULES).
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=ARCHIVE_CLEANUP_COMMAND,
        request_digest=digest({"stored_file_id": str(file_id), "archive_object_absent": True}),
        correlation_id=correlation_id,
        request_attempt_id=str(uuid4()),
        authorize=authorize,
        prepare=prepare,
    )


def _archive_one(organization_id, stored_file_id):
    stored_file = StoredFile.objects.filter(
        organization_id=organization_id, pk=stored_file_id
    ).first()
    if stored_file is None:
        return "skipped"
    try:
        content, content_hash = read_file(
            settings.CYA_PHOTO_STORE_ROOT,
            organization_id,
            stored_file_id,
            kind=stored_file.kind,
        )
        if content_hash != stored_file.content_hash:
            raise PhotoStoreError("server photo hash does not match its metadata")
        intent = _record_archive_upload_intent(
            organization_id, stored_file_id, stored_file.content_hash
        )
        if intent.body.get("code") != "PHOTO_ARCHIVE_UPLOAD_INTENDED":
            return "skipped"
        result = _record_archived(
            organization_id, stored_file_id, stored_file.content_hash, content, stored_file.kind
        )
        code = result.body.get("code")
        if code == "PHOTO_ARCHIVE_SKIPPED_PURGED":
            return "skipped"
        return "already" if code == "PHOTO_ALREADY_ARCHIVED" else "archived"
    except (
        AuditPersistenceFailure,
        DatabaseError,
        OperationConflict,
        OutcomeUnknown,
        PhotoArchiveUnavailable,
        PhotoStoreError,
        RetryLater,
    ):
        logger.exception("photo archive job failed")
        return "error"


def archive_pending_photos(organization_id, *, limit=ARCHIVE_PAGE):
    """Archive a bounded page of unarchived images in the selected agency database."""
    if not 1 <= limit <= 1000:
        raise ValueError("archive page limit must be from 1 through 1000")
    archived = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("pk"),
        event_type=StoredFileEvent.ARCHIVED,
    )
    purged = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("pk"),
        event_type=StoredFileEvent.PURGED,
    )
    candidates = list(
        StoredFile.objects.filter(organization_id=organization_id)
        .annotate(is_archived=Exists(archived))
        .annotate(is_purged=Exists(purged))
        .filter(is_archived=False, is_purged=False)
        .order_by("recorded_at", "pk")
        .values_list("pk", flat=True)[:limit]
    )
    report = PhotoArchiveReport()
    for file_id in candidates:
        outcome = _archive_one(organization_id, str(file_id))
        if outcome == "archived":
            report.archived += 1
        elif outcome == "already":
            report.already += 1
        elif outcome == "skipped":
            report.skipped += 1
        else:
            report.errors += 1
    from cya.routing.context import ROUTING_ALIAS
    from cya.routing.models import RoutingAuditEvent, RoutingPhotoPurge

    intent_file = KT("response_body__stored_file_id")
    intent_is_purged = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("intent_file"),
        event_type=StoredFileEvent.PURGED,
    )
    intent_is_archived = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("intent_file"),
        event_type=StoredFileEvent.ARCHIVED,
    )
    intent_is_confirmed = CommandReceipt.objects.filter(
        organization_id=organization_id,
        command_type=ARCHIVE_CLEANUP_COMMAND,
        response_body__code="PHOTO_LATE_ARCHIVE_CLEANUP_CONFIRMED",
        response_body__stored_file_id=OuterRef("intent_file"),
    )
    upload_intents = (
        CommandReceipt.objects.filter(
            organization_id=organization_id,
            command_type=ARCHIVE_INTENT_COMMAND,
            response_body__code="PHOTO_ARCHIVE_UPLOAD_INTENDED",
        )
        .annotate(intent_file=intent_file)
        .annotate(
            is_purged=Exists(intent_is_purged),
            is_archived=Exists(intent_is_archived),
            is_confirmed=Exists(intent_is_confirmed),
        )
        .filter(is_purged=True, is_archived=False, is_confirmed=False, intent_file__isnull=False)
        .values_list("intent_file", flat=True)
    )
    for intent_file_id in upload_intents.iterator(chunk_size=100):
        stored_file_id = str(intent_file_id) if intent_file_id else None
        if not stored_file_id:
            report.errors += 1
            continue
        purge_id = (
            RoutingPhotoPurge.objects.using(ROUTING_ALIAS)
            .filter(
                agency_id=organization_id,
                file_identifier=stored_file_id,
            )
            .values_list("pk", flat=True)
            .first()
        )
        if purge_id is None:
            report.errors += 1
            report.late_archive_cleanups.append(("pending-routing-marker", str(stored_file_id)))
            continue
        try:
            late_event = _record_late_archive_upload_marker(
                organization_id, stored_file_id, str(purge_id)
            )
            retry_recorded = (
                RoutingAuditEvent.objects.using(ROUTING_ALIAS)
                .filter(
                    agency_id=organization_id,
                    action__in=(
                        "DEFICIENCY_PHOTO_ARCHIVE_DELETE",
                        "DEFICIENCY_PHOTO_ARCHIVE_DELETE_RETRY",
                        "PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE",
                        "PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE_RETRY",
                        "MAINTENANCE_FILE_ARCHIVE_DELETE",
                        "MAINTENANCE_FILE_ARCHIVE_DELETE_RETRY",
                    ),
                    target_type="stored_file",
                    target_id=stored_file_id,
                    recorded_at__gt=late_event.recorded_at,
                )
                .exists()
            )
            if retry_recorded:
                _record_late_archive_cleanup_confirmed(organization_id, stored_file_id)
                continue
        except (
            AuditPersistenceFailure,
            DatabaseError,
            OperationConflict,
            OutcomeUnknown,
            PhotoArchiveUnavailable,
            PhotoStoreError,
            RetryLater,
            RuntimeError,
            TypeError,
            ValueError,
        ):
            logger.exception("late photo archive cleanup status could not be recorded")
            report.errors += 1
        report.late_archive_cleanups.append((str(purge_id), str(stored_file_id)))
    oldest_pending_at = (
        StoredFile.objects.filter(organization_id=organization_id)
        .annotate(is_archived=Exists(archived))
        .annotate(is_purged=Exists(purged))
        .filter(is_archived=False, is_purged=False)
        .order_by("recorded_at", "pk")
        .values_list("recorded_at", flat=True)
        .first()
    )
    report.oldest_pending_at = oldest_pending_at
    if oldest_pending_at is not None:
        report.pending = (
            StoredFile.objects.filter(organization_id=organization_id)
            .annotate(is_archived=Exists(archived))
            .annotate(is_purged=Exists(purged))
            .filter(is_archived=False, is_purged=False)
            .count()
        )
        report.overdue = oldest_pending_at <= timezone.now() - ARCHIVE_ALERT_AFTER
    return report


def _record_server_copy_removed(
    organization_id, stored_file_id, deficiency_id, content_hash, close_event_id, *, now=None
):
    job_key = json.dumps([stored_file_id, content_hash, close_event_id], separators=(",", ":"))
    operation_id = str(
        worker_operation_id(organization_id, RETENTION_SERVICE, RETENTION_COMMAND, job_key)
    )
    correlation_id = str(uuid4())
    recorded_at = now or timezone.now()

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoStoreError("organization is inactive")
        return Actor(service_identity=RETENTION_SERVICE, job_key=job_key)

    def prepare(_actor):
        lock = (
            DeficiencyLock.objects.select_for_update()
            .filter(organization_id=organization_id, deficiency_id=deficiency_id)
            .first()
        )
        if lock is None:
            raise PhotoStoreError("deficiency lock is missing")
        projection = (
            DeficiencyProjection.all_subjects.select_for_update()
            .filter(
                organization_id=organization_id,
                deficiency_id=deficiency_id,
                status__in=(CLOSED_VERIFIED, CLOSED_ADMINISTRATOR, CLOSED_UNVERIFIABLE),
                last_applied_event__recorded_at__lte=recorded_at - SERVER_RETENTION,
                last_applied_event_id=close_event_id,
            )
            .first()
        )
        if projection is None:
            raise PhotoStoreError("deficiency is no longer eligible for server-copy retention")
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=stored_file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != content_hash:
            raise PhotoStoreError("photo metadata changed during server-copy retention")
        if not StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored_file_id,
            event_type=StoredFileEvent.ARCHIVED,
        ).exists():
            raise PhotoStoreError("photo archive copy is not confirmed")
        purged = StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored_file_id,
            event_type=StoredFileEvent.PURGED,
        ).exists()
        prior_copy_state = (
            StoredFileEvent.objects.filter(
                organization_id=organization_id,
                stored_file_id=stored_file_id,
                event_type__in=(
                    StoredFileEvent.SERVER_COPY_REMOVED,
                    StoredFileEvent.SERVER_COPY_RESTORED,
                ),
            )
            .order_by("-sequence")
            .first()
        )
        if purged or (
            prior_copy_state is not None
            and prior_copy_state.event_type == StoredFileEvent.SERVER_COPY_REMOVED
        ):
            return Plan(
                response_body={"code": "PHOTO_SERVER_COPY_ALREADY_REMOVED"},
                apply=lambda _receipt, _actor: None,
                response_status=200,
                target_type="STORED_FILE",
                target_id=stored_file_id,
                recorded_at=recorded_at,
            )
        sequence = (
            StoredFileEvent.objects.filter(
                organization_id=organization_id, stored_file_id=stored_file_id
            )
            .order_by("-sequence")
            .values_list("sequence", flat=True)
            .first()
            or 0
        ) + 1

        def apply(receipt, actor):
            # The deficiency lock prevents a concurrent reopen from racing the file removal. If
            # the DB commit fails after unlink, the archive is already verified and serves it.
            delete_file(settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id)
            StoredFileEvent.objects.create(
                organization_id=organization_id,
                stored_file=stored_file,
                command=receipt,
                operation_id=operation_id,
                sequence=sequence,
                event_type=StoredFileEvent.SERVER_COPY_REMOVED,
                recorded_at=recorded_at,
                actor_user=actor.user,
                actor_roles_at_time=list(actor.roles),
            )

        return Plan(
            response_body={"code": "PHOTO_SERVER_COPY_REMOVED"},
            apply=apply,
            response_status=200,
            target_type="STORED_FILE",
            target_id=stored_file_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"stored_file_id": stored_file_id, "server_copy": "REMOVED"},
            },
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7, amendment 17.0.0): it removes a closed problem's archived server copy on schedule
    # whatever modules the agency has, as its job does (JOB_MODULES).
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=RETENTION_COMMAND,
        request_digest=digest(
            {
                "stored_file_id": stored_file_id,
                "content_hash": content_hash,
                "close_event_id": close_event_id,
                "retention_days": 30,
            }
        ),
        correlation_id=correlation_id,
        request_attempt_id=str(uuid4()),
        authorize=authorize,
        prepare=prepare,
    )


def _remove_expired_one(organization_id, stored_file_id, *, now=None):
    now = now or timezone.now()
    photo = (
        DeficiencyPhoto.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored_file_id,
        )
        .select_related("stored_file")
        .first()
    )
    if photo is None:
        return "skipped"
    # TEN-7 keeps photo housekeeping core, so a retained asset photo is eligible even when
    # Equipment maintenance is off, just as a vehicle photo is after Vehicle checks ends.
    projection = (
        DeficiencyProjection.all_subjects.filter(
            organization_id=organization_id,
            deficiency_id=photo.deficiency_id,
            status__in=(CLOSED_VERIFIED, CLOSED_ADMINISTRATOR, CLOSED_UNVERIFIABLE),
        )
        .values("last_applied_event_id", "last_applied_event__recorded_at")
        .first()
    )
    if projection is None or projection["last_applied_event__recorded_at"] > now - SERVER_RETENTION:
        return "skipped"
    try:
        result = _record_server_copy_removed(
            organization_id,
            str(stored_file_id),
            str(photo.deficiency_id),
            photo.stored_file.content_hash,
            str(projection["last_applied_event_id"]),
            now=now,
        )
        return (
            "already"
            if result.body.get("code") == "PHOTO_SERVER_COPY_ALREADY_REMOVED"
            else "removed"
        )
    except (
        AuditPersistenceFailure,
        DatabaseError,
        OperationConflict,
        OutcomeUnknown,
        PhotoArchiveUnavailable,
        PhotoStoreError,
        RetryLater,
    ):
        logger.exception("photo server-copy retention job failed")
        return "error"


def remove_expired_server_copies(organization_id, *, now=None, limit=RETENTION_PAGE):
    """Remove bounded local copies only after 30 days closed and verified archive storage."""
    if not 1 <= limit <= 1000:
        raise ValueError("photo retention page limit must be from 1 through 1000")
    now = now or timezone.now()
    # This is a core lifecycle scan under TEN-7. Include every subject regardless of subscription.
    closed = DeficiencyProjection.all_subjects.filter(
        organization_id=organization_id,
        status__in=(CLOSED_VERIFIED, CLOSED_ADMINISTRATOR, CLOSED_UNVERIFIABLE),
        last_applied_event__recorded_at__lte=now - SERVER_RETENTION,
    ).values("deficiency_id")
    photo_files = DeficiencyPhoto.objects.filter(
        organization_id=organization_id,
        deficiency_id__in=closed,
    ).values("stored_file_id")
    archived = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("pk"),
        event_type=StoredFileEvent.ARCHIVED,
    )
    purged = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("pk"),
        event_type=StoredFileEvent.PURGED,
    )
    latest_copy_state = (
        StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=OuterRef("pk"),
            event_type__in=(
                StoredFileEvent.SERVER_COPY_REMOVED,
                StoredFileEvent.SERVER_COPY_RESTORED,
            ),
        )
        .order_by("-sequence")
        .values("event_type")[:1]
    )
    candidates = list(
        StoredFile.objects.filter(
            organization_id=organization_id,
            pk__in=photo_files,
        )
        .annotate(
            is_archived=Exists(archived),
            is_purged=Exists(purged),
            last_copy_state=Subquery(latest_copy_state),
        )
        .filter(is_archived=True, is_purged=False)
        .filter(
            Q(last_copy_state__isnull=True)
            | ~Q(last_copy_state=StoredFileEvent.SERVER_COPY_REMOVED)
        )
        .order_by("recorded_at", "pk")
        .values_list("pk", flat=True)[:limit]
    )
    report = PhotoRetentionReport()
    for file_id in candidates:
        outcome = _remove_expired_one(organization_id, str(file_id), now=now)
        if outcome == "removed":
            report.removed += 1
        elif outcome == "already":
            report.already += 1
        elif outcome == "skipped":
            report.skipped += 1
        else:
            report.errors += 1
    return report


def _purge_owner(organization_id, outbox):
    """``(lock, expected content hash)`` for the outbox's owner, or None when its row is gone.

    ``lock`` takes the owner's row lock: the deficiency's, or that of the record that owns the
    file (PHO-10, PHO-11), which orders this with that owner's other file writers.
    """
    from cya.deficiencies.photo_purge import DEFICIENCY_PHOTO, _outbox_owner

    owner_kind, owner_id = _outbox_owner(outbox)
    if owner_kind != DEFICIENCY_PHOTO:
        return files_of(owner_kind).purge_owner(organization_id, owner_id)
    photo = DeficiencyPhoto.objects.filter(
        organization_id=organization_id, pk=outbox.photo_id
    ).first()
    if photo is None:
        return None

    def lock_deficiency():
        return (
            DeficiencyLock.objects.select_for_update()
            .filter(organization_id=organization_id, deficiency_id=photo.deficiency_id)
            .first()
        )

    return lock_deficiency, photo.stored_file.content_hash


def _remove_purged_server_copy(organization_id, outbox):
    owner = _purge_owner(organization_id, outbox)
    if owner is None:
        return "skipped"
    lock_owner, expected_hash = owner
    job_key = json.dumps(
        [str(outbox.operation_id), str(outbox.stored_file_id)], separators=(",", ":")
    )
    operation_id = str(
        worker_operation_id(organization_id, PURGE_CLEANUP_SERVICE, PURGE_CLEANUP_COMMAND, job_key)
    )
    previous = StoredFileEvent.objects.filter(
        organization_id=organization_id, operation_id=operation_id
    ).first()
    if previous is not None:
        if (
            previous.event_type != StoredFileEvent.SERVER_COPY_REMOVED
            or previous.stored_file_id != outbox.stored_file_id
        ):
            raise PhotoStoreError("purge cleanup operation id has conflicting history")
        return "already"
    correlation_id = str(uuid4())
    recorded_at = timezone.now()

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoStoreError("organization is inactive")
        return Actor(service_identity=PURGE_CLEANUP_SERVICE, job_key=job_key)

    def prepare(_actor):
        lock = lock_owner()
        if (
            lock is None
            or not PhotoPurgeDelivery.objects.filter(
                organization_id=organization_id, outbox_id=outbox.pk
            ).exists()
        ):
            raise PhotoStoreError("purge has not been confirmed in routing")
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=outbox.stored_file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != expected_hash:
            raise PhotoStoreError("purged photo metadata is inconsistent")
        if not StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored_file.pk,
            event_type=StoredFileEvent.PURGED,
        ).exists():
            raise PhotoStoreError("agency purge event is missing")
        sequence = (
            StoredFileEvent.objects.filter(
                organization_id=organization_id, stored_file_id=stored_file.pk
            )
            .order_by("-sequence")
            .values_list("sequence", flat=True)
            .first()
            or 0
        ) + 1

        def apply(receipt, actor):
            delete_file(
                settings.CYA_PHOTO_STORE_ROOT,
                organization_id,
                str(stored_file.pk),
                kind=stored_file.kind,
            )
            StoredFileEvent.objects.create(
                organization_id=organization_id,
                stored_file=stored_file,
                command=receipt,
                operation_id=operation_id,
                sequence=sequence,
                event_type=StoredFileEvent.SERVER_COPY_REMOVED,
                recorded_at=recorded_at,
                actor_user=actor.user,
                actor_roles_at_time=list(actor.roles),
            )

        return Plan(
            response_body={"code": "PHOTO_PURGE_SERVER_COPY_REMOVED"},
            apply=apply,
            response_status=200,
            target_type="STORED_FILE",
            target_id=str(stored_file.pk),
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "stored_file_id": str(stored_file.pk),
                    "server_copy": "REMOVED",
                    "purged": True,
                },
            },
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7): it removes a purged incident file's copy for an Inventory-only
    # agency too (PHO-10), as its job is core (JOB_MODULES).
    prepare.cya_module = CORE
    try:
        run_command(
            organization_id=organization_id,
            operation_id=operation_id,
            command_type=PURGE_CLEANUP_COMMAND,
            request_digest=digest(
                {"outbox_id": str(outbox.pk), "stored_file_id": str(outbox.stored_file_id)}
            ),
            correlation_id=correlation_id,
            request_attempt_id=str(uuid4()),
            authorize=authorize,
            prepare=prepare,
        )
        return "removed"
    except (
        AuditPersistenceFailure,
        DatabaseError,
        OperationConflict,
        OutcomeUnknown,
        PhotoStoreError,
        RetryLater,
    ):
        logger.exception("photo purge server-copy cleanup failed")
        return "error"


def cleanup_purged_server_copies(organization_id, *, limit=100):
    """Delete local images only after routing purge delivery is acknowledged in the agency DB."""
    if not 1 <= limit <= 1000:
        raise ValueError("photo purge cleanup page limit must be from 1 through 1000")
    cleaned_files = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        event_type=StoredFileEvent.SERVER_COPY_REMOVED,
        command__command_type=PURGE_CLEANUP_COMMAND,
    ).values("stored_file_id")
    outbox_ids = list(
        PhotoPurgeDelivery.objects.filter(organization_id=organization_id)
        .exclude(outbox__stored_file_id__in=cleaned_files)
        .order_by("recorded_at", "pk")
        .values_list("outbox_id", flat=True)[:limit]
    )
    report = PhotoPurgeCleanupReport()
    for outbox in PhotoPurgeOutbox.objects.filter(
        organization_id=organization_id, pk__in=outbox_ids
    ).order_by("recorded_at", "pk"):
        outcome = _remove_purged_server_copy(organization_id, outbox)
        if outcome == "removed":
            report.removed += 1
        elif outcome == "already":
            report.already += 1
        elif outcome == "skipped":
            report.skipped += 1
        else:
            report.errors += 1
    return report


def _record_server_copy_restored(
    organization_id,
    stored_file_id,
    deficiency_id,
    content_hash,
    reopen_event_id,
    expected_copy_event_id,
    *,
    restored_content,
):
    job_key = json.dumps(
        [stored_file_id, content_hash, reopen_event_id, expected_copy_event_id],
        separators=(",", ":"),
    )
    operation_id = str(
        worker_operation_id(organization_id, RESTORE_SERVICE, RESTORE_COMMAND, job_key)
    )
    correlation_id = str(uuid4())
    recorded_at = timezone.now()

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoStoreError("organization is inactive")
        return Actor(service_identity=RESTORE_SERVICE, job_key=job_key)

    def prepare(_actor):
        lock = (
            DeficiencyLock.objects.select_for_update()
            .filter(organization_id=organization_id, deficiency_id=deficiency_id)
            .first()
        )
        if lock is None:
            raise PhotoStoreError("deficiency lock is missing")
        projection = (
            DeficiencyProjection.all_subjects.select_for_update()
            .filter(
                organization_id=organization_id,
                deficiency_id=deficiency_id,
                status__in=ACTIVE_STATUSES,
                last_applied_event_id=reopen_event_id,
            )
            .first()
        )
        if projection is None:
            return Plan(
                response_body={"code": "PHOTO_DEFICIENCY_NOT_ACTIVE"},
                apply=lambda _receipt, _actor: None,
                response_status=200,
                target_type="STORED_FILE",
                target_id=stored_file_id,
                recorded_at=recorded_at,
            )
        if StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored_file_id,
            event_type=StoredFileEvent.PURGED,
        ).exists():
            return Plan(
                response_body={"code": "PHOTO_SERVER_COPY_PURGED"},
                apply=lambda _receipt, _actor: None,
                response_status=200,
                target_type="STORED_FILE",
                target_id=stored_file_id,
                recorded_at=recorded_at,
            )
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=stored_file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != content_hash:
            raise PhotoStoreError("photo metadata changed during server-copy restoration")
        if not StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored_file_id,
            event_type=StoredFileEvent.ARCHIVED,
        ).exists():
            raise PhotoStoreError("photo archive copy is not confirmed")
        sequence = (
            StoredFileEvent.objects.filter(
                organization_id=organization_id, stored_file_id=stored_file_id
            )
            .order_by("-sequence")
            .values_list("sequence", flat=True)
            .first()
            or 0
        ) + 1

        def apply(receipt, actor):
            # The deficiency lock is held across the file repair and receipt.
            try:
                _current_content, current_hash = read_file(
                    settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id
                )
            except PhotoStoreError as exc:
                if str(exc) not in {
                    "stored photo is unavailable",
                    "agency photo directory does not exist",
                }:
                    raise
                current_hash = None
            if current_hash != content_hash:
                delete_file(settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id)
                restored_hash, _size = write_file(
                    settings.CYA_PHOTO_STORE_ROOT,
                    organization_id,
                    stored_file_id,
                    restored_content,
                )
                if restored_hash != content_hash:
                    delete_file(settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id)
                    raise PhotoStoreError("restored photo hash does not match metadata")
            StoredFileEvent.objects.create(
                organization_id=organization_id,
                stored_file=stored_file,
                command=receipt,
                operation_id=operation_id,
                sequence=sequence,
                event_type=StoredFileEvent.SERVER_COPY_RESTORED,
                recorded_at=recorded_at,
                actor_user=actor.user,
                actor_roles_at_time=list(actor.roles),
            )

        return Plan(
            response_body={"code": "PHOTO_SERVER_COPY_RESTORED"},
            apply=apply,
            response_status=200,
            target_type="STORED_FILE",
            target_id=stored_file_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"stored_file_id": stored_file_id, "server_copy": "RESTORED"},
            },
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7, amendment 17.0.0): it restores a server copy after a database restore
    # whatever modules the agency has, as its job does (JOB_MODULES).
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=RESTORE_COMMAND,
        request_digest=digest(
            {
                "stored_file_id": stored_file_id,
                "content_hash": content_hash,
                "reopen_event_id": reopen_event_id,
                "expected_copy_event_id": expected_copy_event_id,
            }
        ),
        correlation_id=correlation_id,
        request_attempt_id=str(uuid4()),
        authorize=authorize,
        prepare=prepare,
    )


def _restore_one(organization_id, stored_file_id):
    photo = (
        DeficiencyPhoto.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored_file_id,
        )
        .select_related("stored_file")
        .first()
    )
    if photo is None:
        return "skipped"
    # TEN-7 keeps photo housekeeping core, so restore considers retained photos for every subject.
    projection = DeficiencyProjection.all_subjects.filter(
        organization_id=organization_id,
        deficiency_id=photo.deficiency_id,
        status__in=ACTIVE_STATUSES,
    ).first()
    if projection is None:
        return "skipped"
    archived = (
        StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored_file_id,
            event_type=StoredFileEvent.ARCHIVED,
        )
        .order_by("-sequence")
        .first()
    )
    if archived is None or not archived.archive_file_id:
        return "skipped"
    latest_copy_state = (
        StoredFileEvent.objects.filter(
            organization_id=organization_id,
            stored_file_id=stored_file_id,
            event_type__in=(
                StoredFileEvent.SERVER_COPY_REMOVED,
                StoredFileEvent.SERVER_COPY_RESTORED,
            ),
        )
        .order_by("-sequence")
        .first()
    )
    expected_copy_event_id = (
        str(latest_copy_state.pk) if latest_copy_state else "NO_PRIOR_SERVER_COPY_EVENT"
    )
    try:
        try:
            _content, current_hash = read_file(
                settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id
            )
        except PhotoStoreError as exc:
            if str(exc) not in {
                "stored photo is unavailable",
                "agency photo directory does not exist",
            }:
                raise
            current_hash = None
        if current_hash == photo.stored_file.content_hash and (
            latest_copy_state is None
            or latest_copy_state.event_type != StoredFileEvent.SERVER_COPY_REMOVED
        ):
            return "already"
        content = fetch_archive_file(archived.archive_file_id, photo.stored_file.content_hash)
        result = _record_server_copy_restored(
            organization_id,
            str(stored_file_id),
            str(photo.deficiency_id),
            photo.stored_file.content_hash,
            str(projection.last_applied_event_id),
            expected_copy_event_id,
            restored_content=content,
        )
        code = result.body.get("code")
        if code in {"PHOTO_SERVER_COPY_PURGED", "PHOTO_DEFICIENCY_NOT_ACTIVE"}:
            if code == "PHOTO_SERVER_COPY_PURGED":
                delete_file(settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id)
            return "skipped"
        return "restored"
    except (
        AuditPersistenceFailure,
        DatabaseError,
        OperationConflict,
        OutcomeUnknown,
        PhotoArchiveUnavailable,
        PhotoStoreError,
        RetryLater,
    ):
        logger.exception("photo server-copy restore job failed")
        return "error"


RESTORE_CURSOR_ID = "00000000-0000-0000-0000-000000000001"


def restore_cursor(organization_id, cursor_id=RESTORE_CURSOR_ID):
    """Read a restore job's rotating page cursor: its id and (recorded_at, stored_file_id), or
    None before the first page. Each restore job keeps its own cursor id."""
    entries = pending_records(
        settings.CYA_PHOTO_RESTORE_STATE_ROOT,
        "restore-cursor",
        str(organization_id),
        limit=10000,
    )
    cursor = next((entry for entry in entries if entry[1] == cursor_id), None)
    if cursor is None:
        return cursor_id, None
    payload = read_record(
        settings.CYA_PHOTO_RESTORE_STATE_ROOT, "restore-cursor", str(organization_id), cursor_id
    )
    if set(payload) != {"recorded_at", "stored_file_id"}:
        raise PhotoPurgeSpoolError("restore cursor has invalid fields")
    try:
        recorded_at = datetime.fromisoformat(payload["recorded_at"])
        stored_file_id = str(UUID(payload["stored_file_id"]))
    except (TypeError, ValueError, AttributeError) as exc:
        raise PhotoPurgeSpoolError("restore cursor is malformed") from exc
    if timezone.is_naive(recorded_at) or stored_file_id != payload["stored_file_id"]:
        raise PhotoPurgeSpoolError("restore cursor is malformed")
    return cursor_id, (recorded_at, stored_file_id)


def restore_open_server_copies(organization_id, *, limit=RESTORE_PAGE):
    """Restore a rotating bounded page of archived files for active deficiencies."""
    if not 1 <= limit <= 1000:
        raise ValueError("photo restore page limit must be from 1 through 1000")
    # This is a core lifecycle scan under TEN-7. Include every subject regardless of subscription.
    active = DeficiencyProjection.all_subjects.filter(
        organization_id=organization_id,
        status__in=ACTIVE_STATUSES,
    ).values("deficiency_id")
    photo_files = DeficiencyPhoto.objects.filter(
        organization_id=organization_id,
        deficiency_id__in=active,
    ).values("stored_file_id")
    archived = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("pk"),
        event_type=StoredFileEvent.ARCHIVED,
    )
    purged = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("pk"),
        event_type=StoredFileEvent.PURGED,
    )
    eligible = (
        StoredFile.objects.filter(organization_id=organization_id, pk__in=photo_files)
        .annotate(is_archived=Exists(archived), is_purged=Exists(purged))
        .filter(is_archived=True, is_purged=False)
        .order_by("recorded_at", "pk")
    )
    cursor_id, cursor = restore_cursor(organization_id)
    if cursor is None:
        candidates = list(eligible.values_list("pk", "recorded_at")[:limit])
    else:
        cursor_at, cursor_file_id = cursor
        after_cursor = Q(recorded_at__gt=cursor_at) | Q(
            recorded_at=cursor_at, pk__gt=cursor_file_id
        )
        before_cursor = Q(recorded_at__lt=cursor_at) | Q(
            recorded_at=cursor_at, pk__lte=cursor_file_id
        )
        candidates = list(eligible.filter(after_cursor).values_list("pk", "recorded_at")[:limit])
        if len(candidates) < limit:
            candidates.extend(
                eligible.filter(before_cursor).values_list("pk", "recorded_at")[
                    : limit - len(candidates)
                ]
            )
    report = PhotoRestoreReport()
    for file_id, recorded_at in candidates:
        replace_record(
            settings.CYA_PHOTO_RESTORE_STATE_ROOT,
            "restore-cursor",
            str(organization_id),
            cursor_id,
            {"recorded_at": recorded_at.isoformat(), "stored_file_id": str(file_id)},
        )
        outcome = _restore_one(organization_id, str(file_id))
        if outcome == "restored":
            report.restored += 1
        elif outcome == "already":
            report.already += 1
        elif outcome == "skipped":
            report.skipped += 1
        else:
            report.errors += 1
    return report
