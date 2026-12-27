"""Files of a record other than a deficiency: server copies, restore and purge replay.

SPEC §17.10 FS-4, FS-6 and FS-8, for property incident files (PHO-10, issue #617) and maintenance
files (PHO-11, issue #809). What differs between them is a ``RecordFiles``: which rows are the
files, which record owns one, and how long that record keeps a copy on the server.

**Retention.** The server keeps a file's copy while its record says so. After that a copy is
removed, only once its archive copy is confirmed; reads then come from the archive, which keeps a
copy from upload. Each removal is a worker command whose operation id is fixed by the file, its
content and its record, so a repeat finds it already done.

**After a restore** (FS-8), the server copies still kept are fetched from the archive again. A
purged copy, or one removed by retention, is never fetched. Each restored copy is recorded by a
worker command under the owner's row lock, which orders it with a purge.

**Purge replay** (PHO-7, FS-8). A purge is recorded in the routing database
(``RoutingPhotoPurge``), so a restore of the agency database cannot undo it. Before users return,
the shared pipeline (``photo_purge.apply_photo_purges_before_restore_release``) replays each
marker; a record's file is replayed here, as the named service ``worker.photo_purge_restore``:

- an outbox row already present is checked against the marker and confirmed delivered;
- otherwise, when the restored database holds the file, the removal its snapshot predates is
  recorded if missing, then the purge, the stored file's PURGED event, the outbox row naming the
  original requester and the source operation, and its delivery;
- when it holds no such file (the backup predates the upload), nothing is recorded and the
  caller deletes any restored local copy.

The three jobs run with the deficiency photo jobs, which call every registered owner's
(``stored_file_owners``), so the host's timers need no new unit.
"""

import json
import logging
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from cya.accounts.models import Organization
from cya.authorization.persistence import current_custom_role_ids, digest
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
from cya.routing.modules import CORE
from cya.stored_files.models import PhotoPurgeOutbox, StoredFile, StoredFileEvent
from cya.vehicle_checks.facade import PhotoPurgeDelivery
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)

SERVER_RETENTION = timedelta(days=30)
RETENTION_SERVICE = "worker.photo_retention"
RETENTION_PAGE = 100
RESTORE_SERVICE = "worker.photo_restore"
RESTORE_PAGE = 100
# Copies already in place do not count toward a page; this bounds how many are read per run.
RESTORE_SCAN = 1000
REPLAY_SERVICE = "worker.photo_purge_restore"
IMPLIED_REMOVAL_REASON = "Marked removed during restore purge replay"
FAILURES = (
    AuditPersistenceFailure,
    DatabaseError,
    OperationConflict,
    OutcomeUnknown,
    PhotoArchiveUnavailable,
    PhotoStoreError,
    RetryLater,
)


class RecordFiles:
    """One kind of record's files. A subclass names its rows and says how long a copy is kept."""

    kind = ""  # its commands' prefix and its purge owner kind
    is_audit_target = True  # whether audit events name the file as their target, by its kind
    label = ""  # for logs
    outbox_field = ""  # the PhotoPurgeOutbox column that names one of these files
    owner_key = ""  # the owner's name in the retention command's digest
    not_retained_code = ""  # what a restore answers once the record keeps no server copy
    restore_cursor_id = ""  # a fixed id, for this kind's own place in the restore rotation

    def files(self):
        """The file rows: ``organization``, ``stored_file`` and ``recorded_at``."""
        raise NotImplementedError

    def events(self):
        """The files' REMOVE and PURGE events, by ``file``."""
        raise NotImplementedError

    def owner_id(self, file_row):
        raise NotImplementedError

    def lock_owner(self, organization_id, file_row):
        """The owning record, with its row locked, or None when it is gone."""
        raise NotImplementedError

    def retained(self, owner, now):
        """Whether the server keeps a copy of the files of ``owner``."""
        raise NotImplementedError

    def retained_files(self, organization_id, now):
        """The files whose record is ``retained``."""
        raise NotImplementedError

    def expired_files(self, organization_id, now):
        """The files whose record is not."""
        raise NotImplementedError

    def lock_stored_file(self, organization_id, stored_file_id):
        """The archive job's locker (``stored_file_owners``): False when the file is not ours."""
        file_row = (
            self.files()
            .filter(organization_id=organization_id, stored_file_id=stored_file_id)
            .first()
        )
        if file_row is None:
            return False
        self.lock_owner(organization_id, file_row)
        return True

    def target(self, file_id):
        """The audit target of a command on one file, as a Plan takes it."""
        return {"target_type": self.kind, "target_id": file_id} if self.is_audit_target else {}

    def purge_owner(self, organization_id, file_id):
        """``(lock, expected content hash)`` for a purge, or None when the file's row is gone.

        The lock is taken only when the caller calls it, under its own transaction.
        """
        file_row = (
            self.files()
            .select_related("stored_file")
            .filter(organization_id=organization_id, pk=file_id)
            .first()
        )
        if file_row is None:
            return None
        return (
            lambda: self.lock_owner(organization_id, file_row),
            file_row.stored_file.content_hash,
        )

    def remove_expired_copies(self, organization_id, **options):
        return remove_expired_copies(self, organization_id, **options)

    def restore_copies(self, organization_id, **options):
        return restore_copies(self, organization_id, **options)

    def replay_restore_purge(self, *marker):
        return replay_restore_purge(self, *marker)


def store_file(receipt, actor, *, stored_file_id, kind, content_hash, size_bytes, width, height):
    """The row of a file its command adds; its bytes are already in the agency's store."""
    return StoredFile.objects.create(
        id=stored_file_id,
        organization_id=receipt.organization_id,
        content_hash=content_hash,
        kind=kind,
        size_bytes=size_bytes,
        width=width,
        height=height,
        command=receipt,
        recorded_at=receipt.recorded_at,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
    )


def _custom_roles(actor):
    return [] if actor.user is None else sorted(current_custom_role_ids(actor.user))


def _next_sequence(events):
    return (events.order_by("-sequence").values_list("sequence", flat=True).first() or 0) + 1


def write_event(files, file_row, receipt, actor, event_type, reason, operation_id):
    """One event of a file, as its newest. The caller holds the owner's row lock."""
    return files.events().create(
        organization_id=receipt.organization_id,
        file=file_row,
        command=receipt,
        operation_id=operation_id,
        sequence=_next_sequence(
            files.events().filter(organization_id=receipt.organization_id, file=file_row)
        ),
        event_type=event_type,
        reason=reason,
        actor_user=actor.user,
        service_identity=actor.service_identity or "",
        job_key=actor.job_key or "",
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=_custom_roles(actor),
        recorded_at=receipt.recorded_at,
    )


def write_purge(
    files,
    file_row,
    receipt,
    actor,
    reason,
    operation_id,
    *,
    request_actor_id,
    source_operation_id=None,
):
    """A removed file's purge: its event, the stored file's PURGED event and the outbox row, which
    the shared pipeline deletes the archive and server copies from (PHO-7)."""
    organization_id, roles = receipt.organization_id, list(actor.roles)
    stored_file = StoredFile.objects.select_for_update().get(
        organization_id=organization_id, pk=file_row.stored_file_id
    )
    write_event(files, file_row, receipt, actor, "PURGE", reason, operation_id)
    StoredFileEvent.objects.create(
        organization_id=organization_id,
        stored_file=stored_file,
        command=receipt,
        operation_id=operation_id,
        sequence=_next_sequence(_stored_events(organization_id, stored_file.pk)),
        event_type=StoredFileEvent.PURGED,
        recorded_at=receipt.recorded_at,
        actor_user=actor.user,
        actor_roles_at_time=roles,
    )
    return PhotoPurgeOutbox.objects.create(
        organization_id=organization_id,
        stored_file=stored_file,
        operation_id=operation_id,
        request_actor_id=request_actor_id,
        source_operation_id=source_operation_id,
        reason=reason,
        command=receipt,
        recorded_at=receipt.recorded_at,
        actor_user=actor.user,
        actor_roles_at_time=roles,
        service_identity=actor.service_identity or "",
        job_key=actor.job_key or "",
        **{files.outbox_field: file_row.pk},
    )


def _stored_events(organization_id, stored_file_id):
    return StoredFileEvent.objects.filter(
        organization_id=organization_id, stored_file_id=stored_file_id
    )


def _record_server_copy_removed(files, organization_id, file_row, now):
    stored_file_id = str(file_row.stored_file_id)
    content_hash = file_row.stored_file.content_hash
    owner_id = files.owner_id(file_row)
    command_type = f"{files.kind}_SERVER_COPY_REMOVE"
    job_key = json.dumps([stored_file_id, content_hash, owner_id], separators=(",", ":"))
    operation_id = str(
        worker_operation_id(organization_id, RETENTION_SERVICE, command_type, job_key)
    )

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoStoreError("organization is inactive")
        return Actor(service_identity=RETENTION_SERVICE, job_key=job_key)

    def prepare(_actor):
        # The owner's row lock orders this with the archive upload and with a later purge.
        owner = files.lock_owner(organization_id, file_row)
        if owner is None or files.retained(owner, now):
            raise PhotoStoreError("record is no longer eligible for server-copy retention")
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=stored_file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != content_hash:
            raise PhotoStoreError("file metadata changed during server-copy retention")
        events = _stored_events(organization_id, stored_file_id)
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

    # Core housekeeping (TEN-7): retention keeps its schedule whether or not the agency has the
    # record's module now, as the job that runs it does (JOB_MODULES).
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=command_type,
        request_digest=digest(
            {
                "stored_file_id": stored_file_id,
                "content_hash": content_hash,
                files.owner_key: owner_id,
                "retention_days": 30,
            }
        ),
        correlation_id=str(uuid4()),
        request_attempt_id=str(uuid4()),
        authorize=authorize,
        prepare=prepare,
    )


def remove_expired_copies(files, organization_id, *, now=None, limit=RETENTION_PAGE):
    """Remove up to ``limit`` server copies of files whose record no longer keeps one, once each
    archive copy is confirmed (FS-4)."""
    if not 1 <= limit <= 1000:
        raise ValueError(f"{files.label} retention page limit must be from 1 through 1000")
    now = now or timezone.now()
    states = StoredFileEvent.objects.filter(
        organization_id=organization_id, stored_file_id=OuterRef("stored_file_id")
    )
    candidates = list(
        files.expired_files(organization_id, now)
        .annotate(
            is_archived=Exists(states.filter(event_type=StoredFileEvent.ARCHIVED)),
            is_gone=Exists(
                states.filter(
                    Q(event_type=StoredFileEvent.SERVER_COPY_REMOVED)
                    | Q(event_type=StoredFileEvent.PURGED)
                )
            ),
        )
        .filter(is_archived=True, is_gone=False)
        .select_related("stored_file")
        .order_by("recorded_at", "stored_file_id")[:limit]
    )
    report = PhotoRetentionReport()
    for file_row in candidates:
        try:
            result = _record_server_copy_removed(files, organization_id, file_row, now)
        except FAILURES:
            logger.exception("%s server-copy retention failed", files.label)
            report.errors += 1
            continue
        if result.body.get("code") == "FILE_SERVER_COPY_ALREADY_REMOVED":
            report.already += 1
        else:
            report.removed += 1
    return report


def _record_server_copy_restored(
    files, organization_id, file_row, expected_copy_event_id, content, now
):
    command_type = f"{files.kind}_SERVER_COPY_RESTORE"
    stored_file_id = str(file_row.stored_file_id)
    content_hash = file_row.stored_file.content_hash
    job_key = json.dumps(
        [stored_file_id, content_hash, expected_copy_event_id], separators=(",", ":")
    )
    operation_id = str(worker_operation_id(organization_id, RESTORE_SERVICE, command_type, job_key))

    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoStoreError("organization is inactive")
        return Actor(service_identity=RESTORE_SERVICE, job_key=job_key)

    def prepare(_actor):
        # The owner's row lock orders this with a purge of the file (PHO-7).
        owner = files.lock_owner(organization_id, file_row)
        if owner is None or not files.retained(owner, now):
            return _restore_refused(files.not_retained_code, stored_file_id, now)
        stored_file = (
            StoredFile.objects.select_for_update()
            .filter(organization_id=organization_id, pk=stored_file_id)
            .first()
        )
        if stored_file is None or stored_file.content_hash != content_hash:
            raise PhotoStoreError("file metadata changed during server-copy restore")
        events = _stored_events(organization_id, stored_file_id)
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
            # The owner's lock is held across the file repair and receipt. A copy whose hash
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
        command_type=command_type,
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


def _restore_refused(code, stored_file_id, now):
    return Plan(
        response_body={"code": code},
        apply=lambda _receipt, _actor: None,
        response_status=200,
        target_type="STORED_FILE",
        target_id=stored_file_id,
        recorded_at=now,
    )


def _restore_one(files, organization_id, file_row, now):
    stored_file_id = str(file_row.stored_file_id)
    stored = file_row.stored_file
    events = _stored_events(organization_id, stored_file_id)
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
        files,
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
    if code == files.not_retained_code:
        return "skipped"
    return "restored"


def restore_copies(files, organization_id, *, now=None, limit=RESTORE_PAGE):
    """Fetch from the archive the missing server copies of files whose record still keeps one
    (FS-8), up to ``limit`` fetches."""
    if not 1 <= limit <= 1000:
        raise ValueError(f"{files.label} restore page limit must be from 1 through 1000")
    now = now or timezone.now()
    purged = StoredFileEvent.objects.filter(
        organization_id=organization_id,
        stored_file_id=OuterRef("stored_file_id"),
        event_type=StoredFileEvent.PURGED,
    )
    eligible = (
        files.retained_files(organization_id, now)
        .annotate(is_purged=Exists(purged))
        .filter(is_purged=False)
        .select_related("stored_file")
        .order_by("recorded_at", "stored_file_id")
    )
    # A rotating cursor, as for deficiency photos, so repeated bounded runs reach every file.
    cursor_id, cursor = restore_cursor(organization_id, files.restore_cursor_id)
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
            outcome = _restore_one(files, organization_id, file_row, now)
        except FAILURES:
            logger.exception("%s server-copy restore failed", files.label)
            report.errors += 1
            continue
        setattr(report, outcome, getattr(report, outcome) + 1)
    return report


def _authorize_replay(job_key):
    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoStoreError("organization is inactive")
        return Actor(service_identity=REPLAY_SERVICE, job_key=job_key)

    return authorize


def _locked(files, organization_id, file_id):
    """The file under its owner's row lock, or a PhotoStoreError when either is gone."""
    rows = files.files().filter(organization_id=organization_id, pk=file_id)
    file_row = rows.first()
    if file_row is None or files.lock_owner(organization_id, file_row) is None:
        raise PhotoStoreError(f"restore purge {files.label} changed")
    return rows.select_for_update().get()


def _file_events(files, organization_id, file_id):
    return files.events().filter(organization_id=organization_id, file_id=file_id)


def _confirm_existing(files, organization_id, outbox, payload, source_operation_id, recorded_at):
    file_id = getattr(outbox, files.outbox_field)
    if (
        file_id is None
        or str(file_id) != payload["photo_id"]
        or str(outbox.stored_file_id) != payload["stored_file_id"]
        or str(outbox.request_actor_id) != payload["request_actor_id"]
        or outbox.reason != payload["reason"]
        or (
            outbox.source_operation_id is None
            and outbox.actor_roles_at_time != payload["actor_roles_at_time"]
        )
        or (
            outbox.source_operation_id is not None
            and str(outbox.source_operation_id) != source_operation_id
        )
        or outbox.recorded_at != recorded_at
    ):
        raise ValueError("agency purge replay conflicts with its local outbox")
    if not (
        _file_events(files, organization_id, file_id)
        .filter(
            event_type="PURGE",
            operation_id=outbox.operation_id,
            command_id=outbox.command_id,
            recorded_at=outbox.recorded_at,
            actor_user_id=outbox.actor_user_id,
        )
        .exists()
    ):
        raise ValueError("agency purge outbox has no matching purge event")
    if not PhotoPurgeDelivery.objects.filter(outbox=outbox).exists():
        PhotoPurgeDelivery.objects.create(
            organization_id=organization_id,
            outbox=outbox,
            command=outbox.command,
            recorded_at=outbox.recorded_at,
            actor_user=outbox.actor_user,
            actor_roles_at_time=outbox.actor_roles_at_time,
        )


def _record_implied_removal(files, organization_id, file_id, source_operation_id, recorded_at):
    command_type = f"{files.kind}_REMOVE"
    job_key = json.dumps(
        ["restore_purge_implied_removal", source_operation_id, file_id], separators=(",", ":")
    )
    operation_id = str(
        worker_operation_id(str(organization_id), REPLAY_SERVICE, command_type, job_key)
    )

    def prepare(_actor):
        locked = _locked(files, organization_id, file_id)
        events = _file_events(files, organization_id, file_id)
        if events.filter(event_type="PURGE").exists():
            raise PhotoStoreError("purge event exists without its replay outbox")
        if events.filter(event_type="REMOVE").exists():
            return Plan(
                response_body={"code": "FILE_RESTORE_REMOVAL_ALREADY_RECORDED", "file_id": file_id},
                apply=lambda _receipt, _actor: None,
                response_status=200,
                **files.target(file_id),
            )

        def apply(receipt, current):
            write_event(
                files, locked, receipt, current, "REMOVE", IMPLIED_REMOVAL_REASON, operation_id
            )

        # The database reads the file id from the response.
        return Plan(
            response_body={"code": "FILE_RESTORE_REMOVAL_RECORDED", "file_id": file_id},
            apply=apply,
            response_status=200,
            **files.target(file_id),
            new_snapshot={
                "schema_version": 1,
                "values": {"removed": True, "removal_state": "RESTORE_REPLAY"},
            },
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7): restore replay must finish, and the agency's fence come down,
    # whatever modules the agency has now; the user-facing command stays its module's.
    prepare.cya_module = CORE
    run_command(
        organization_id=str(organization_id),
        operation_id=operation_id,
        command_type=command_type,
        request_digest=digest(
            {
                "source_operation_id": source_operation_id,
                "file_id": file_id,
                "reason": IMPLIED_REMOVAL_REASON,
            }
        ),
        correlation_id=str(uuid4()),
        request_attempt_id=str(uuid4()),
        authorize=_authorize_replay(job_key),
        prepare=prepare,
    )


def _record_purge(files, organization_id, payload, source_operation_id, recorded_at):
    file_id = payload["photo_id"]
    command_type = f"{files.kind}_PURGE"
    job_key = json.dumps(
        [source_operation_id, file_id, payload["stored_file_id"]], separators=(",", ":")
    )
    operation_id = str(
        worker_operation_id(str(organization_id), REPLAY_SERVICE, command_type, job_key)
    )

    def prepare(_actor):
        locked = _locked(files, organization_id, file_id)
        if _file_events(files, organization_id, file_id).filter(event_type="PURGE").exists():
            raise PhotoStoreError("purge event exists without its replay outbox")

        def apply(receipt, current):
            outbox = write_purge(
                files,
                locked,
                receipt,
                current,
                payload["reason"],
                operation_id,
                request_actor_id=payload["request_actor_id"],
                source_operation_id=source_operation_id,
            )
            PhotoPurgeDelivery.objects.create(
                organization_id=organization_id,
                outbox=outbox,
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=None,
                actor_roles_at_time=[],
            )

        return Plan(
            response_body={"code": "FILE_PURGE_RESTORED", "file_id": file_id},
            apply=apply,
            response_status=200,
            target_type="STORED_FILE",
            target_id=str(locked.stored_file_id),
            new_snapshot={
                "schema_version": 1,
                "values": {
                    files.outbox_field: file_id,
                    "source_operation_id": source_operation_id,
                    "purge_state": "RECORDED",
                },
            },
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7): restore replay must finish, and the agency's fence come down,
    # whatever modules the agency has now; the user-facing command stays its module's.
    prepare.cya_module = CORE
    run_command(
        organization_id=str(organization_id),
        operation_id=operation_id,
        command_type=command_type,
        request_digest=digest(
            {
                "source_operation_id": source_operation_id,
                "file_id": file_id,
                "stored_file_id": payload["stored_file_id"],
                "reason": payload["reason"],
            }
        ),
        correlation_id=str(uuid4()),
        request_attempt_id=str(uuid4()),
        authorize=_authorize_replay(job_key),
        prepare=prepare,
    )


def replay_restore_purge(files, organization_id, payload, source_operation_id, recorded_at):
    """Apply one routing purge marker for a record's file to the fenced agency database.

    ``payload`` is a validated restore-purges spool record whose ``photo_id`` is the file's
    id. Returns the file's outbox row, or None when the restored database has no such file.
    """
    outbox = (
        PhotoPurgeOutbox.objects.filter(
            organization_id=organization_id, source_operation_id=source_operation_id
        ).first()
        or PhotoPurgeOutbox.objects.filter(
            organization_id=organization_id, operation_id=source_operation_id
        ).first()
    )
    if outbox is not None:
        _confirm_existing(files, organization_id, outbox, payload, source_operation_id, recorded_at)
        return outbox
    file_id = payload["photo_id"]
    known = files.files().filter(
        organization_id=organization_id, pk=file_id, stored_file_id=payload["stored_file_id"]
    )
    if not known.exists():
        return None
    if not _file_events(files, organization_id, file_id).filter(event_type="REMOVE").exists():
        _record_implied_removal(files, organization_id, file_id, source_operation_id, recorded_at)
    _record_purge(files, organization_id, payload, source_operation_id, recorded_at)
    return PhotoPurgeOutbox.objects.get(
        organization_id=organization_id, source_operation_id=source_operation_id
    )
