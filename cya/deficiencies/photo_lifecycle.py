"""Per-agency photo archive and server-copy lifecycle jobs (SPEC §17.10)."""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Exists, OuterRef, Q, Subquery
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
from cya.deficiencies.models import (
    DeficiencyLock,
    DeficiencyPhoto,
    DeficiencyProjection,
    PhotoPurgeDelivery,
    PhotoPurgeOutbox,
    StoredFile,
    StoredFileEvent,
)
from cya.deficiencies.photo_archive import (
    PhotoArchiveUnavailable,
    archive_file,
    fetch_archive_file,
)
from cya.deficiencies.photo_store import PhotoStoreError, delete_file, read_file, write_file
from cya.deficiencies.transitions import (
    ACTIVE_STATUSES,
    CLOSED_ADMINISTRATOR,
    CLOSED_UNVERIFIABLE,
    CLOSED_VERIFIED,
)
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
ARCHIVE_SERVICE = "worker.photo_archive"
ARCHIVE_COMMAND = "DEFICIENCY_PHOTO_ARCHIVE"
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


def _record_archived(organization_id, file_id, content_hash, archive_id):
    job_key = _key(file_id, content_hash)
    operation_id = str(
        worker_operation_id(organization_id, ARCHIVE_SERVICE, ARCHIVE_COMMAND, job_key)
    )
    correlation_id = str(uuid4())
    recorded_at = timezone.now()

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoArchiveUnavailable("organization is inactive")
        return Actor(service_identity=ARCHIVE_SERVICE, job_key=job_key)

    def prepare(_actor):
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != content_hash:
            raise PhotoStoreError("photo metadata changed during archive upload")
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
        )
        if content_hash != stored_file.content_hash:
            raise PhotoStoreError("server photo hash does not match its metadata")
        archive_id = archive_file(
            organization_id, stored_file_id, content, stored_file.content_hash
        )
        result = _record_archived(
            organization_id, stored_file_id, stored_file.content_hash, archive_id
        )
        return "already" if result.body.get("code") == "PHOTO_ALREADY_ARCHIVED" else "archived"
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
            DeficiencyProjection.objects.select_for_update()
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
    projection = (
        DeficiencyProjection.objects.filter(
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
    closed = DeficiencyProjection.objects.filter(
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


def _remove_purged_server_copy(organization_id, outbox):
    photo = DeficiencyPhoto.objects.filter(
        organization_id=organization_id, pk=outbox.photo_id
    ).first()
    if photo is None:
        return "skipped"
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
        lock = (
            DeficiencyLock.objects.select_for_update()
            .filter(organization_id=organization_id, deficiency_id=photo.deficiency_id)
            .first()
        )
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
        if stored_file is None or stored_file.content_hash != photo.stored_file.content_hash:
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
            delete_file(settings.CYA_PHOTO_STORE_ROOT, organization_id, str(stored_file.pk))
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
    *,
    restored_content,
):
    job_key = json.dumps([stored_file_id, content_hash, reopen_event_id], separators=(",", ":"))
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
        if (
            latest_copy_state is not None
            and latest_copy_state.event_type == StoredFileEvent.SERVER_COPY_RESTORED
        ):
            return Plan(
                response_body={"code": "PHOTO_SERVER_COPY_ALREADY_RESTORED"},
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
            # The deficiency lock is held across this filesystem update and receipt. A purge
            # cannot record itself between the PURGED check above and this write.
            try:
                _current_content, current_hash = read_file(
                    settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id
                )
            except PhotoStoreError:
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

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=RESTORE_COMMAND,
        request_digest=digest(
            {
                "stored_file_id": stored_file_id,
                "content_hash": content_hash,
                "reopen_event_id": reopen_event_id,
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
    projection = DeficiencyProjection.objects.filter(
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
    try:
        content = fetch_archive_file(archived.archive_file_id, photo.stored_file.content_hash)
        result = _record_server_copy_restored(
            organization_id,
            str(stored_file_id),
            str(photo.deficiency_id),
            photo.stored_file.content_hash,
            str(projection.last_applied_event_id),
            restored_content=content,
        )
        if result.body.get("code") == "PHOTO_SERVER_COPY_PURGED":
            delete_file(settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id)
            return "skipped"
        return (
            "already"
            if result.body.get("code") == "PHOTO_SERVER_COPY_ALREADY_RESTORED"
            else "restored"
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
        logger.exception("photo server-copy restore job failed")
        return "error"


def restore_open_server_copies(organization_id, *, limit=RESTORE_PAGE):
    """Restore a bounded page of archived local copies for active deficiencies."""
    if not 1 <= limit <= 1000:
        raise ValueError("photo restore page limit must be from 1 through 1000")
    active = DeficiencyProjection.objects.filter(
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
        StoredFile.objects.filter(organization_id=organization_id, pk__in=photo_files)
        .annotate(
            is_archived=Exists(archived),
            is_purged=Exists(purged),
            last_copy_state=Subquery(latest_copy_state),
        )
        .filter(
            is_archived=True,
            is_purged=False,
            last_copy_state=StoredFileEvent.SERVER_COPY_REMOVED,
        )
        .order_by("recorded_at", "pk")
        .values_list("pk", flat=True)[:limit]
    )
    report = PhotoRestoreReport()
    for file_id in candidates:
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
