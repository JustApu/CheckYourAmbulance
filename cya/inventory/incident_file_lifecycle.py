"""Server-copy retention for property incident files (SPEC PHO-10, §17.10 FS-4; issue #617).

The server keeps an incident file's copy while the incident is open and for 30 days after it is
resolved. A resolved incident never reopens, so a removed copy is never restored to the server;
reads then come from the archive, which keeps a copy from upload.

This runs with the deficiency photo retention job (``prune_closed_deficiency_photo_copies``),
which calls every registered retention job (``cya.deficiencies.stored_file_owners``), so the
host's timer needs no new unit. A copy is removed only once its archive copy is confirmed; each
removal is a worker command whose operation id is fixed by the file, its content and the
incident's resolution, so a repeat finds it already done.

**After a restore** (FS-8), the server copies of files on open incidents, and on incidents
resolved within the last 30 days, are fetched from the archive again
(``restore_incident_copies``). It runs with the deficiency photo restore job
(``restore_open_deficiency_photo_copies``), which calls every registered restore job. A purged
or removed-by-retention copy is never fetched, and each restored copy is recorded by a worker
command under the incident's row lock, which orders it with a purge.
"""

import json
import logging
from datetime import timedelta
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
from cya.deficiencies.photo_archive import PhotoArchiveUnavailable, fetch_archive_file
from cya.deficiencies.photo_lifecycle import (
    PhotoRestoreReport,
    PhotoRetentionReport,
    restore_cursor,
)
from cya.deficiencies.photo_purge_spool import replace_record
from cya.deficiencies.photo_store import PhotoStoreError, delete_file, read_file, write_file
from cya.deficiencies.stored_file_models import StoredFile, StoredFileEvent
from cya.inventory.models import PropertyIncident, PropertyIncidentFile
from cya.routing.modules import CORE
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)

SERVER_RETENTION = timedelta(days=30)
RETENTION_SERVICE = "worker.photo_retention"
RETENTION_COMMAND = "PROPERTY_INCIDENT_FILE_SERVER_COPY_REMOVE"
RETENTION_PAGE = 100
RESTORE_SERVICE = "worker.photo_restore"
RESTORE_COMMAND = "PROPERTY_INCIDENT_FILE_SERVER_COPY_RESTORE"
RESTORE_PAGE = 100
# Copies already in place do not count toward a page; this bounds how many are read per run.
RESTORE_SCAN = 1000
# The incident restore job's own cursor beside the deficiency photo job's (issue #617).
RESTORE_CURSOR_ID = "00000000-0000-0000-0000-000000000617"


def _events(organization_id, stored_file_id):
    return StoredFileEvent.objects.filter(
        organization_id=organization_id, stored_file_id=stored_file_id
    )


def _record_server_copy_removed(organization_id, stored_file_id, incident_id, content_hash, now):
    job_key = json.dumps([stored_file_id, content_hash, incident_id], separators=(",", ":"))
    operation_id = str(
        worker_operation_id(organization_id, RETENTION_SERVICE, RETENTION_COMMAND, job_key)
    )

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoStoreError("organization is inactive")
        return Actor(service_identity=RETENTION_SERVICE, job_key=job_key)

    def prepare(_actor):
        # The incident's row lock orders this with the archive upload and with a later purge.
        incident = (
            PropertyIncident.objects.select_for_update()
            .filter(
                organization_id=organization_id,
                pk=incident_id,
                status="RESOLVED",
                resolved_at__lte=now - SERVER_RETENTION,
            )
            .first()
        )
        if incident is None:
            raise PhotoStoreError("incident is no longer eligible for server-copy retention")
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=stored_file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != content_hash:
            raise PhotoStoreError("file metadata changed during server-copy retention")
        events = _events(organization_id, stored_file_id)
        if not events.filter(event_type=StoredFileEvent.ARCHIVED).exists():
            raise PhotoStoreError("file archive copy is not confirmed")
        if events.filter(
            event_type__in=(StoredFileEvent.SERVER_COPY_REMOVED, StoredFileEvent.PURGED)
        ).exists():
            return Plan(
                response_body={"code": "FILE_SERVER_COPY_ALREADY_REMOVED"},
                apply=lambda _receipt, _actor: None,
                response_status=200,
                target_type="STORED_FILE",
                target_id=stored_file_id,
                recorded_at=now,
            )
        sequence = (
            events.order_by("-sequence").values_list("sequence", flat=True).first() or 0
        ) + 1

        def apply(receipt, actor):
            # If the commit fails after the unlink, the confirmed archive copy serves the file.
            delete_file(
                settings.CYA_PHOTO_STORE_ROOT,
                organization_id,
                stored_file_id,
                kind=stored_file.kind,
            )
            StoredFileEvent.objects.create(
                organization_id=organization_id,
                stored_file=stored_file,
                command=receipt,
                operation_id=operation_id,
                sequence=sequence,
                event_type=StoredFileEvent.SERVER_COPY_REMOVED,
                recorded_at=now,
                actor_user=actor.user,
                actor_roles_at_time=list(actor.roles),
            )

        return Plan(
            response_body={"code": "FILE_SERVER_COPY_REMOVED"},
            apply=apply,
            response_status=200,
            target_type="STORED_FILE",
            target_id=stored_file_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"stored_file_id": stored_file_id, "server_copy": "REMOVED"},
            },
            recorded_at=now,
        )

    # Core housekeeping (TEN-7): retention keeps its schedule whether or not the agency has
    # Inventory now, as the job that runs it does (JOB_MODULES).
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=RETENTION_COMMAND,
        request_digest=digest(
            {
                "stored_file_id": stored_file_id,
                "content_hash": content_hash,
                "incident_id": incident_id,
                "retention_days": 30,
            }
        ),
        correlation_id=str(uuid4()),
        request_attempt_id=str(uuid4()),
        authorize=authorize,
        prepare=prepare,
    )


def remove_expired_incident_copies(organization_id, *, now=None, limit=RETENTION_PAGE):
    """Remove up to ``limit`` server copies of files on incidents resolved 30 days or more ago,
    once each archive copy is confirmed."""
    if not 1 <= limit <= 1000:
        raise ValueError("incident file retention page limit must be from 1 through 1000")
    now = now or timezone.now()
    expired = PropertyIncident.objects.filter(
        organization_id=organization_id,
        status="RESOLVED",
        resolved_at__lte=now - SERVER_RETENTION,
    ).values("pk")
    owners = PropertyIncidentFile.objects.filter(
        organization_id=organization_id, stored_file_id=OuterRef("pk")
    )
    states = StoredFileEvent.objects.filter(
        organization_id=organization_id, stored_file_id=OuterRef("pk")
    )
    candidates = list(
        StoredFile.objects.filter(
            organization_id=organization_id,
            pk__in=PropertyIncidentFile.objects.filter(
                organization_id=organization_id, incident_id__in=expired
            ).values("stored_file_id"),
        )
        .annotate(
            incident_id=Subquery(owners.values("incident_id")[:1]),
            is_archived=Exists(states.filter(event_type=StoredFileEvent.ARCHIVED)),
            is_gone=Exists(
                states.filter(
                    Q(event_type=StoredFileEvent.SERVER_COPY_REMOVED)
                    | Q(event_type=StoredFileEvent.PURGED)
                )
            ),
        )
        .filter(is_archived=True, is_gone=False)
        .order_by("recorded_at", "pk")
        .values_list("pk", "incident_id", "content_hash")[:limit]
    )
    report = PhotoRetentionReport()
    for stored_file_id, incident_id, content_hash in candidates:
        try:
            result = _record_server_copy_removed(
                organization_id, str(stored_file_id), str(incident_id), content_hash, now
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
            logger.exception("incident file server-copy retention failed")
            report.errors += 1
            continue
        if result.body.get("code") == "FILE_SERVER_COPY_ALREADY_REMOVED":
            report.already += 1
        else:
            report.removed += 1
    return report


def _record_server_copy_restored(organization_id, file_row, expected_copy_event_id, content, now):
    stored_file_id = str(file_row.stored_file_id)
    content_hash = file_row.stored_file.content_hash
    job_key = json.dumps(
        [stored_file_id, content_hash, expected_copy_event_id], separators=(",", ":")
    )
    operation_id = str(
        worker_operation_id(organization_id, RESTORE_SERVICE, RESTORE_COMMAND, job_key)
    )

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoStoreError("organization is inactive")
        return Actor(service_identity=RESTORE_SERVICE, job_key=job_key)

    def prepare(_actor):
        # The incident's row lock orders this with a purge of the file (PHO-7).
        incident = (
            PropertyIncident.objects.select_for_update()
            .filter(organization_id=organization_id, pk=file_row.incident_id)
            .first()
        )
        if incident is None or not _within_window(incident, now):
            return _restore_refused("FILE_INCIDENT_NOT_RETAINED", stored_file_id, now)
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=stored_file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != content_hash:
            raise PhotoStoreError("file metadata changed during server-copy restore")
        events = _events(organization_id, stored_file_id)
        if events.filter(event_type=StoredFileEvent.PURGED).exists():
            return _restore_refused("FILE_SERVER_COPY_PURGED", stored_file_id, now)
        latest = (
            events.filter(
                event_type__in=(
                    StoredFileEvent.SERVER_COPY_REMOVED,
                    StoredFileEvent.SERVER_COPY_RESTORED,
                )
            )
            .order_by("-sequence")
            .first()
        )
        if (str(latest.pk) if latest else "NO_PRIOR_SERVER_COPY_EVENT") != expected_copy_event_id:
            raise PhotoStoreError("server-copy history changed during restore")
        sequence = (
            events.order_by("-sequence").values_list("sequence", flat=True).first() or 0
        ) + 1

        def apply(receipt, actor):
            # The incident lock is held across the file repair and receipt. A copy whose hash
            # differs is replaced, because the store never overwrites a file.
            kind = stored_file.kind
            try:
                _current, current_hash = read_file(
                    settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id, kind=kind
                )
            except PhotoStoreError as exc:
                if str(exc) not in {
                    "stored photo is unavailable",
                    "agency photo directory does not exist",
                }:
                    raise
                current_hash = None
            if current_hash != content_hash:
                delete_file(
                    settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id, kind=kind
                )
                restored_hash, _size = write_file(
                    settings.CYA_PHOTO_STORE_ROOT,
                    organization_id,
                    stored_file_id,
                    content,
                    kind=kind,
                )
                if restored_hash != content_hash:
                    delete_file(
                        settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id, kind=kind
                    )
                    raise PhotoStoreError("restored file hash does not match metadata")
            StoredFileEvent.objects.create(
                organization_id=organization_id,
                stored_file=stored_file,
                command=receipt,
                operation_id=operation_id,
                sequence=sequence,
                event_type=StoredFileEvent.SERVER_COPY_RESTORED,
                recorded_at=now,
                actor_user=actor.user,
                actor_roles_at_time=list(actor.roles),
            )

        return Plan(
            response_body={"code": "FILE_SERVER_COPY_RESTORED"},
            apply=apply,
            response_status=200,
            target_type="STORED_FILE",
            target_id=stored_file_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"stored_file_id": stored_file_id, "server_copy": "RESTORED"},
            },
            recorded_at=now,
        )

    # Core housekeeping (TEN-7): a restored agency gets its server copies back whatever modules
    # it has now, as the job that runs it is core (JOB_MODULES).
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=RESTORE_COMMAND,
        request_digest=digest(
            {
                "stored_file_id": stored_file_id,
                "content_hash": content_hash,
                "expected_copy_event_id": expected_copy_event_id,
            }
        ),
        correlation_id=str(uuid4()),
        request_attempt_id=str(uuid4()),
        authorize=authorize,
        prepare=prepare,
    )


def _within_window(incident, now):
    return incident.status == "OPEN" or (
        incident.resolved_at is not None and incident.resolved_at > now - SERVER_RETENTION
    )


def _restore_refused(code, stored_file_id, now):
    return Plan(
        response_body={"code": code},
        apply=lambda _receipt, _actor: None,
        response_status=200,
        target_type="STORED_FILE",
        target_id=stored_file_id,
        recorded_at=now,
    )


def _restore_one(organization_id, file_row, now):
    stored_file_id = str(file_row.stored_file_id)
    stored = file_row.stored_file
    events = _events(organization_id, stored_file_id)
    archived = events.filter(event_type=StoredFileEvent.ARCHIVED).order_by("-sequence").first()
    if archived is None or not archived.archive_file_id:
        return "skipped"
    latest = (
        events.filter(
            event_type__in=(
                StoredFileEvent.SERVER_COPY_REMOVED,
                StoredFileEvent.SERVER_COPY_RESTORED,
            )
        )
        .order_by("-sequence")
        .first()
    )
    if latest is not None and latest.event_type == StoredFileEvent.SERVER_COPY_REMOVED:
        return "skipped"
    try:
        _content, current_hash = read_file(
            settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id, kind=stored.kind
        )
    except PhotoStoreError as exc:
        if str(exc) not in {"stored photo is unavailable", "agency photo directory does not exist"}:
            raise
        current_hash = None
    if current_hash == stored.content_hash:
        return "already"
    content = fetch_archive_file(archived.archive_file_id, stored.content_hash)
    result = _record_server_copy_restored(
        organization_id,
        file_row,
        str(latest.pk) if latest else "NO_PRIOR_SERVER_COPY_EVENT",
        content,
        now,
    )
    code = result.body.get("code")
    if code == "FILE_SERVER_COPY_PURGED":
        delete_file(
            settings.CYA_PHOTO_STORE_ROOT, organization_id, stored_file_id, kind=stored.kind
        )
        return "skipped"
    if code == "FILE_INCIDENT_NOT_RETAINED":
        return "skipped"
    return "restored"


def restore_incident_copies(organization_id, *, now=None, limit=RESTORE_PAGE):
    """Fetch from the archive the missing server copies of files on open incidents and on
    incidents resolved within the last 30 days (FS-8), up to ``limit`` fetches."""
    if not 1 <= limit <= 1000:
        raise ValueError("incident file restore page limit must be from 1 through 1000")
    now = now or timezone.now()
    retained = PropertyIncident.objects.filter(
        Q(status="OPEN") | Q(status="RESOLVED", resolved_at__gt=now - SERVER_RETENTION),
        organization_id=organization_id,
    ).values("pk")
    purged = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("stored_file_id"),
        event_type=StoredFileEvent.PURGED,
    )
    eligible = (
        PropertyIncidentFile.objects.filter(
            organization_id=organization_id, incident_id__in=retained
        )
        .annotate(is_purged=Exists(purged))
        .filter(is_purged=False)
        .select_related("stored_file")
        .order_by("recorded_at", "stored_file_id")
    )
    # A rotating cursor, as for deficiency photos, so repeated bounded runs reach every file.
    cursor_id, cursor = restore_cursor(organization_id, RESTORE_CURSOR_ID)
    if cursor is None:
        rows = list(eligible[:RESTORE_SCAN])
    else:
        cursor_at, cursor_file_id = cursor
        after = Q(recorded_at__gt=cursor_at) | Q(
            recorded_at=cursor_at, stored_file_id__gt=cursor_file_id
        )
        rows = list(eligible.filter(after)[:RESTORE_SCAN])
        if len(rows) < RESTORE_SCAN:
            rows.extend(eligible.exclude(after)[: RESTORE_SCAN - len(rows)])
    report = PhotoRestoreReport()
    for file_row in rows:
        if report.restored + report.errors >= limit:
            break
        replace_record(
            settings.CYA_PHOTO_RESTORE_STATE_ROOT,
            "restore-cursor",
            str(organization_id),
            cursor_id,
            {
                "recorded_at": file_row.recorded_at.isoformat(),
                "stored_file_id": str(file_row.stored_file_id),
            },
        )
        try:
            outcome = _restore_one(organization_id, file_row, now)
        except (
            AuditPersistenceFailure,
            DatabaseError,
            OperationConflict,
            OutcomeUnknown,
            PhotoArchiveUnavailable,
            PhotoStoreError,
            RetryLater,
        ):
            logger.exception("incident file server-copy restore failed")
            report.errors += 1
            continue
        setattr(report, outcome, getattr(report, outcome) + 1)
    return report
