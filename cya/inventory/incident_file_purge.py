"""Restore replay of incident file purges (SPEC PHO-10, PHO-7, §17.10 FS-8; issue #617 part B2).

A purge is recorded in the routing database (``RoutingPhotoPurge``), so a restore of the agency
database cannot undo it. Before users return to a restored agency, the shared purge pipeline
(``cya.deficiencies.photo_purge.apply_photo_purges_before_restore_release``) replays each routing
marker; this module replays one whose owner is an incident file, as the named service
``worker.photo_purge_restore`` with no user, as deficiency photo replay does:

- an outbox row already present is checked against the marker and confirmed delivered;
- otherwise, when the restored database holds the file, the removal its snapshot predates is
  recorded if missing, then the purge, the stored file's PURGED event, the outbox row naming the
  original requester and the source operation, and its delivery;
- when it holds no such file (the backup predates the upload), nothing is recorded and the
  caller deletes any restored local copy.

Each command's operation id is fixed by the source operation and the file, so a repeat finds
it already done.
"""

import json
from uuid import uuid4

from cya.accounts.models import Organization
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, Plan, run_command
from cya.deficiencies.photo_store import PhotoStoreError
from cya.deficiencies.stored_file_models import PhotoPurgeOutbox, StoredFile, StoredFileEvent
from cya.inventory.incident_files import PURGE, REMOVE, TARGET
from cya.inventory.models import (
    PropertyIncident,
    PropertyIncidentFile,
    PropertyIncidentFileEvent,
)
from cya.routing.modules import CORE
from cya.vehicle_checks.facade import PhotoPurgeDelivery
from tools.command_identity import worker_operation_id

RESTORE_SERVICE = "worker.photo_purge_restore"
IMPLIED_REMOVAL_REASON = "Marked removed during restore purge replay"


def _authorize(job_key):
    def authorize(org):
        org = Organization.objects.select_for_update().get(pk=org.pk)
        if org.active is not True:
            raise PhotoStoreError("organization is inactive")
        return Actor(service_identity=RESTORE_SERVICE, job_key=job_key)

    return authorize


def _locked(organization_id, file_id):
    """The file under its incident's row lock, or a PhotoStoreError when either is gone."""
    file_row = PropertyIncidentFile.objects.filter(
        organization_id=organization_id, pk=file_id
    ).first()
    incident = (
        None
        if file_row is None
        else PropertyIncident.objects.select_for_update()
        .filter(organization_id=organization_id, pk=file_row.incident_id)
        .first()
    )
    if incident is None:
        raise PhotoStoreError("restore purge incident file changed")
    return PropertyIncidentFile.objects.select_for_update().get(pk=file_id)


def _events(organization_id, file_id):
    return PropertyIncidentFileEvent.objects.filter(
        organization_id=organization_id, file_id=file_id
    )


def _confirm_existing(organization_id, outbox, payload, source_operation_id, recorded_at):
    if (
        outbox.incident_file_id is None
        or str(outbox.incident_file_id) != payload["photo_id"]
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
        _events(organization_id, outbox.incident_file_id)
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


def _record_implied_removal(organization_id, file_id, source_operation_id, recorded_at):
    job_key = json.dumps(
        ["restore_purge_implied_removal", source_operation_id, file_id], separators=(",", ":")
    )
    operation_id = str(worker_operation_id(str(organization_id), RESTORE_SERVICE, REMOVE, job_key))

    def prepare(_actor):
        locked = _locked(organization_id, file_id)
        events = _events(organization_id, file_id)
        if events.filter(event_type="PURGE").exists():
            raise PhotoStoreError("purge event exists without its replay outbox")
        if events.filter(event_type="REMOVE").exists():
            return Plan(
                response_body={"code": "FILE_RESTORE_REMOVAL_ALREADY_RECORDED", "file_id": file_id},
                apply=lambda _receipt, _actor: None,
                response_status=200,
                target_type=TARGET,
                target_id=file_id,
            )

        def apply(receipt, current):
            PropertyIncidentFileEvent.objects.create(
                organization_id=organization_id,
                file=locked,
                command=receipt,
                operation_id=operation_id,
                sequence=1,
                event_type="REMOVE",
                reason=IMPLIED_REMOVAL_REASON,
                actor_user=None,
                service_identity=current.service_identity,
                job_key=current.job_key,
                actor_roles_at_time=[],
                actor_custom_roles_at_time=[],
                recorded_at=receipt.recorded_at,
            )

        # The database reads the file id from the response (cya_property_incident_fevt_bi).
        return Plan(
            response_body={"code": "FILE_RESTORE_REMOVAL_RECORDED", "file_id": file_id},
            apply=apply,
            response_status=200,
            target_type=TARGET,
            target_id=file_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"removed": True, "removal_state": "RESTORE_REPLAY"},
            },
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7): restore replay must finish, and the agency's fence come down,
    # whatever modules the agency has now; the user-facing command stays an Inventory one.
    prepare.cya_module = CORE
    run_command(
        organization_id=str(organization_id),
        operation_id=operation_id,
        command_type=REMOVE,
        request_digest=digest(
            {
                "source_operation_id": source_operation_id,
                "file_id": file_id,
                "reason": IMPLIED_REMOVAL_REASON,
            }
        ),
        correlation_id=str(uuid4()),
        request_attempt_id=str(uuid4()),
        authorize=_authorize(job_key),
        prepare=prepare,
    )


def _record_purge(organization_id, payload, source_operation_id, recorded_at):
    file_id = payload["photo_id"]
    job_key = json.dumps(
        [source_operation_id, file_id, payload["stored_file_id"]], separators=(",", ":")
    )
    operation_id = str(worker_operation_id(str(organization_id), RESTORE_SERVICE, PURGE, job_key))

    def prepare(_actor):
        locked = _locked(organization_id, file_id)
        if _events(organization_id, file_id).filter(event_type="PURGE").exists():
            raise PhotoStoreError("purge event exists without its replay outbox")
        stored_file = StoredFile.objects.select_for_update().get(
            organization_id=organization_id, pk=locked.stored_file_id
        )
        file_sequence = (
            StoredFileEvent.objects.filter(organization_id=organization_id, stored_file=stored_file)
            .order_by("-sequence")
            .values_list("sequence", flat=True)
            .first()
            or 0
        ) + 1

        def apply(receipt, current):
            PropertyIncidentFileEvent.objects.create(
                organization_id=organization_id,
                file=locked,
                command=receipt,
                operation_id=operation_id,
                sequence=2,
                event_type="PURGE",
                reason=payload["reason"],
                actor_user=None,
                service_identity=current.service_identity,
                job_key=current.job_key,
                actor_roles_at_time=[],
                actor_custom_roles_at_time=[],
                recorded_at=receipt.recorded_at,
            )
            StoredFileEvent.objects.create(
                organization_id=organization_id,
                stored_file=stored_file,
                command=receipt,
                operation_id=operation_id,
                sequence=file_sequence,
                event_type=StoredFileEvent.PURGED,
                recorded_at=receipt.recorded_at,
                actor_user=None,
                actor_roles_at_time=[],
            )
            outbox = PhotoPurgeOutbox.objects.create(
                organization_id=organization_id,
                incident_file=locked,
                stored_file=stored_file,
                operation_id=operation_id,
                request_actor_id=payload["request_actor_id"],
                source_operation_id=source_operation_id,
                reason=payload["reason"],
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=None,
                actor_roles_at_time=[],
                service_identity=current.service_identity,
                job_key=current.job_key,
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
            target_id=str(stored_file.pk),
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "incident_file_id": file_id,
                    "source_operation_id": source_operation_id,
                    "purge_state": "RECORDED",
                },
            },
            recorded_at=recorded_at,
        )

    # Core housekeeping (TEN-7): restore replay must finish, and the agency's fence come down,
    # whatever modules the agency has now; the user-facing command stays an Inventory one.
    prepare.cya_module = CORE
    run_command(
        organization_id=str(organization_id),
        operation_id=operation_id,
        command_type=PURGE,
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
        authorize=_authorize(job_key),
        prepare=prepare,
    )


def replay_restore_purge(organization_id, payload, source_operation_id, recorded_at):
    """Apply one routing purge marker for an incident file to the fenced agency database.

    ``payload`` is a validated restore-purges spool record whose ``photo_id`` is the incident
    file's id. Returns the file's outbox row, or None when the restored database has no such file.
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
        _confirm_existing(organization_id, outbox, payload, source_operation_id, recorded_at)
        return outbox
    file_id = payload["photo_id"]
    if not PropertyIncidentFile.objects.filter(
        organization_id=organization_id, pk=file_id, stored_file_id=payload["stored_file_id"]
    ).exists():
        return None
    if not _events(organization_id, file_id).filter(event_type="REMOVE").exists():
        _record_implied_removal(organization_id, file_id, source_operation_id, recorded_at)
    _record_purge(organization_id, payload, source_operation_id, recorded_at)
    return PhotoPurgeOutbox.objects.get(
        organization_id=organization_id, source_operation_id=source_operation_id
    )
