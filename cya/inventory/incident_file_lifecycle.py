"""Server-copy retention for property incident files (SPEC PHO-10, §17.10 FS-4; issue #617).

The server keeps an incident file's copy while the incident is open and for 30 days after it is
resolved. A resolved incident never reopens, so a removed copy is never restored to the server;
reads then come from the archive, which keeps a copy from upload.

This runs with the deficiency photo retention job (``prune_closed_deficiency_photo_copies``),
which calls every registered retention job (``cya.deficiencies.stored_file_owners``), so the
host's timer needs no new unit. A copy is removed only once its archive copy is confirmed; each
removal is a worker command whose operation id is fixed by the file, its content and the
incident's resolution, so a repeat finds it already done.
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
from cya.deficiencies.models import StoredFile, StoredFileEvent
from cya.deficiencies.photo_archive import PhotoArchiveUnavailable
from cya.deficiencies.photo_lifecycle import PhotoRetentionReport
from cya.deficiencies.photo_store import PhotoStoreError, delete_file
from cya.inventory.models import PropertyIncident, PropertyIncidentFile
from cya.routing.modules import CORE
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)

SERVER_RETENTION = timedelta(days=30)
RETENTION_SERVICE = "worker.photo_retention"
RETENTION_COMMAND = "PROPERTY_INCIDENT_FILE_SERVER_COPY_REMOVE"
RETENTION_PAGE = 100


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
