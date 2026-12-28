"""Crash-safe, single-database stages for purge delivery (SPEC PHO-7, PHO-10, §17.10 FS-6).

A purge's owner is a deficiency photo, a property incident file (issue #617 part B2) or a
maintenance file (PHO-11, issue #809). Spool records and routing markers name it with ``owner_kind`` and the stored file's ``file_kind``
(JPEG or PDF); ``photo_id`` keeps the owner row's id. A spool record written before incident
files carries neither field and is read as a deficiency photo's JPEG.
"""

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone

from cya.core.audit_transactions import AuditPersistenceFailure
from cya.deficiencies.photo_purge_spool import (
    pending_purges,
    pending_records,
    read_record,
    remove_record,
    write_record,
)
from cya.deficiencies.stored_file_owners import files_of
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import Agency, RoutingPhotoPurge
from cya.routing.modules import CORE
from cya.stored_files.models import PhotoPurgeOutbox
from cya.vehicle_checks.facade import PhotoPurgeDelivery
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
PURGE_ALERT_AFTER = timedelta(minutes=10)

DEFICIENCY_PHOTO = "DEFICIENCY_PHOTO"
INCIDENT_FILE = "PROPERTY_INCIDENT_FILE"
MAINTENANCE_FILE = "MAINTENANCE_FILE"
PURGE_ACTIONS = {
    DEFICIENCY_PHOTO: "DEFICIENCY_PHOTO_PURGE",
    INCIDENT_FILE: "PROPERTY_INCIDENT_FILE_PURGE",
    MAINTENANCE_FILE: "MAINTENANCE_FILE_PURGE",
}
# The outbox column, and the key in a routing snapshot, that names each owner's file.
OWNER_COLUMNS = {
    DEFICIENCY_PHOTO: "photo_id",
    INCIDENT_FILE: "incident_file_id",
    MAINTENANCE_FILE: "maintenance_file_id",
}
FILE_KINDS = ("JPEG", "PDF")
OWNER_FIELDS = frozenset({"owner_kind", "file_kind"})


def _has_fields(payload, expected):
    """A record's fields are ``expected``, with or without the owner fields."""
    return set(payload) in (set(expected), set(expected) | OWNER_FIELDS)


def _owner(payload):
    """``(owner_kind, file_kind)`` of a spool record; a record without them is a photo's JPEG."""
    owner_kind = payload.get("owner_kind", DEFICIENCY_PHOTO)
    file_kind = payload.get("file_kind", "JPEG")
    if (
        owner_kind not in PURGE_ACTIONS
        or file_kind not in FILE_KINDS
        or (owner_kind == DEFICIENCY_PHOTO and file_kind != "JPEG")
    ):
        raise ValueError("purge spool record has an invalid owner")
    return owner_kind, file_kind


def _outbox_owner(row):
    """``(owner_kind, owner id)`` of an outbox row."""
    for owner_kind, column in OWNER_COLUMNS.items():
        owner_id = getattr(row, column)
        if owner_id is not None:
            return owner_kind, str(owner_id)
    raise ValueError("purge outbox row has no owner")


def _marker_snapshot(owner_kind, file_kind, owner_id, values):
    """The routing audit snapshot: a photo's is unchanged; another record's file is named with
    its kind."""
    if owner_kind == DEFICIENCY_PHOTO:
        return {"photo_id": owner_id, **values}
    return {OWNER_COLUMNS[owner_kind]: owner_id, "file_kind": file_kind, **values}


@dataclass
class PhotoPurgeExportReport:
    exported: int = 0
    pending: int = 0
    oldest_pending_at: datetime | None = None
    overdue: bool = False


@dataclass
class PhotoPurgeRecordReport:
    recorded: int = 0
    errors: int = 0


@dataclass
class PhotoPurgeAcknowledgeReport:
    acknowledged: int = 0
    skipped: int = 0


def export_agency_purges(organization_id, *, limit=100):
    """Copy agency outbox intents into the fsynced spool; touches only the selected agency DB."""
    if not 1 <= limit <= 1000:
        raise ValueError("purge export page limit must be from 1 through 1000")
    rows = (
        PhotoPurgeOutbox.objects.filter(organization_id=organization_id)
        .exclude(
            pk__in=PhotoPurgeDelivery.objects.filter(organization_id=organization_id).values(
                "outbox_id"
            )
        )
        .select_related("stored_file")
        .order_by("recorded_at", "pk")
    )
    report = PhotoPurgeExportReport()
    for row in rows.iterator(chunk_size=100):
        if report.exported >= limit:
            break
        owner_kind, owner_id = _outbox_owner(row)
        write_record(
            settings.CYA_PHOTO_PURGE_SPOOL_ROOT,
            "purges",
            organization_id,
            str(row.operation_id),
            {
                "organization_id": str(row.organization_id),
                "outbox_id": str(row.pk),
                "stored_file_id": str(row.stored_file_id),
                "photo_id": owner_id,
                "owner_kind": owner_kind,
                "file_kind": row.stored_file.kind,
                "operation_id": str(row.operation_id),
                "reason": row.reason,
                "actor_user_id": str(row.actor_user_id),
                "actor_roles_at_time": row.actor_roles_at_time,
                "recorded_at": row.recorded_at.astimezone(UTC).isoformat(),
            },
        )
        report.exported += 1
    pending = PhotoPurgeOutbox.objects.filter(organization_id=organization_id).exclude(
        pk__in=PhotoPurgeDelivery.objects.filter(organization_id=organization_id).values(
            "outbox_id"
        )
    )
    report.pending = pending.count()
    report.oldest_pending_at = (
        pending.order_by("recorded_at").values_list("recorded_at", flat=True).first()
    )
    report.overdue = bool(
        report.oldest_pending_at and report.oldest_pending_at <= timezone.now() - PURGE_ALERT_AFTER
    )
    return report


def record_spooled_purges(*, limit=100):
    """Record purge markers in routing DB, continuing past a bad record for later agencies."""
    report = PhotoPurgeRecordReport()
    for agency_id, operation_id, _path in pending_purges(
        settings.CYA_PHOTO_PURGE_SPOOL_ROOT, limit=limit
    ):
        try:
            payload = read_record(
                settings.CYA_PHOTO_PURGE_SPOOL_ROOT, "purges", agency_id, operation_id
            )
            expected = {
                "organization_id",
                "outbox_id",
                "stored_file_id",
                "photo_id",
                "operation_id",
                "reason",
                "actor_user_id",
                "actor_roles_at_time",
                "recorded_at",
            }
            if (
                not _has_fields(payload, expected)
                or payload["organization_id"] != agency_id
                or payload["operation_id"] != operation_id
            ):
                raise ValueError("purge spool record has invalid fields")
            owner_kind, file_kind = _owner(payload)
            action = PURGE_ACTIONS[owner_kind]
            snapshot = _marker_snapshot(
                owner_kind,
                file_kind,
                payload["photo_id"],
                {
                    "operation_id": operation_id,
                    "reason": payload["reason"],
                    "actor_user_id": payload["actor_user_id"],
                    "actor_roles_at_time": payload["actor_roles_at_time"],
                    "requested_at": payload["recorded_at"],
                },
            )
            timestamp = datetime.fromisoformat(payload["recorded_at"])
            if timezone.is_naive(timestamp):
                raise ValueError("purge spool timestamp must include a timezone")
            timestamp = timestamp.astimezone(UTC)
            job_key = json.dumps([operation_id, payload["stored_file_id"]], separators=(",", ":"))
            audit_operation = str(
                worker_operation_id(agency_id, "worker.photo_purge_record", action, job_key)
            )
            with transaction.atomic(using=ROUTING_ALIAS):
                agency = Agency.objects.using(ROUTING_ALIAS).get(pk=agency_id)
                existing = (
                    RoutingPhotoPurge.objects.using(ROUTING_ALIAS)
                    .filter(agency_id=agency_id, operation_id=operation_id)
                    .first()
                )
                values = {
                    "file_identifier": payload["stored_file_id"],
                    "photo_id": payload["photo_id"],
                    "owner_kind": owner_kind,
                    "file_kind": file_kind,
                    "reason": payload["reason"],
                }
                if existing is not None:
                    if any(getattr(existing, key) != value for key, value in values.items()):
                        raise ValueError("routing purge marker conflicts with spool record")
                    event = existing.audit_event
                    if (
                        event.operation_id != audit_operation
                        or event.actor_kind != "AGENCY_USER"
                        or event.actor_id != payload["actor_user_id"]
                        or event.target_type != "stored_file"
                        or event.target_id != payload["stored_file_id"]
                        or event.action != action
                        or event.agency_id != agency_id
                        or event.recorded_at != existing.recorded_at
                        or event.outcome != "SUCCEEDED"
                        or event.new_snapshot != snapshot
                    ):
                        raise ValueError("routing purge marker audit event is inconsistent")
                else:

                    def apply(
                        event,
                        *,
                        agency=agency,
                        payload=payload,
                        operation_id=operation_id,
                        owner_kind=owner_kind,
                        file_kind=file_kind,
                    ):
                        marker = RoutingPhotoPurge(
                            agency=agency,
                            file_identifier=payload["stored_file_id"],
                            photo_id=payload["photo_id"],
                            owner_kind=owner_kind,
                            file_kind=file_kind,
                            operation_id=operation_id,
                            reason=payload["reason"],
                            recorded_at=event.recorded_at,
                            audit_event=event,
                        )
                        marker.save(using=ROUTING_ALIAS)

                    result = record_change(
                        operation_id=audit_operation,
                        actor=RoutingActor.agency_user(
                            payload["actor_user_id"], "photo purge requester"
                        ),
                        action=action,
                        target=("stored_file", payload["stored_file_id"]),
                        prior=None,
                        new=snapshot,
                        agency=agency_id,
                        apply=apply,
                        recorded_at=timezone.now(),
                        apply_event=True,
                    )
                    marker = (
                        RoutingPhotoPurge.objects.using(ROUTING_ALIAS)
                        .filter(agency_id=agency_id, operation_id=operation_id)
                        .first()
                    )
                    if marker is None or marker.audit_event_id != result.event.pk:
                        raise ValueError("routing audit was recorded without its purge marker")
            ack = {**payload, "routing_operation_id": audit_operation}
            write_record(settings.CYA_PHOTO_PURGE_SPOOL_ROOT, "acks", agency_id, operation_id, ack)
            remove_record(settings.CYA_PHOTO_PURGE_SPOOL_ROOT, "purges", agency_id, operation_id)
            report.recorded += 1
        except (
            AuditPersistenceFailure,
            DatabaseError,
            ObjectDoesNotExist,
            TypeError,
            ValueError,
            OSError,
        ):
            logger.exception(
                "photo purge record failed for agency %s operation %s", agency_id, operation_id
            )
            report.errors += 1
    return report


def acknowledge_agency_purges(organization_id, *, limit=100):
    """Record routing delivery, skipping acknowledgments whose agency outbox was lost."""
    report = PhotoPurgeAcknowledgeReport()
    for agency_id, operation_id, _path in _pending_acks(organization_id, limit):
        payload = read_record(settings.CYA_PHOTO_PURGE_SPOOL_ROOT, "acks", agency_id, operation_id)
        expected = {
            "organization_id",
            "outbox_id",
            "stored_file_id",
            "photo_id",
            "operation_id",
            "reason",
            "actor_user_id",
            "actor_roles_at_time",
            "recorded_at",
            "routing_operation_id",
        }
        if not _has_fields(payload, expected):
            raise ValueError("purge acknowledgment has invalid fields")
        owner_kind, file_kind = _owner(payload)
        try:
            ack_recorded_at = datetime.fromisoformat(payload["recorded_at"])
        except (TypeError, ValueError) as exc:
            raise ValueError("purge acknowledgment has invalid recorded_at") from exc
        if timezone.is_naive(ack_recorded_at):
            raise ValueError("purge acknowledgment timestamp must include a timezone")
        try:
            outbox = PhotoPurgeOutbox.objects.select_related("stored_file").get(
                organization_id=organization_id,
                operation_id=operation_id,
                pk=payload["outbox_id"],
            )
        except PhotoPurgeOutbox.DoesNotExist:
            logger.error(
                "photo purge acknowledgment has no restored agency outbox; awaiting restore replay"
            )
            report.skipped += 1
            continue
        if (
            payload.get("organization_id") != str(organization_id)
            or payload.get("operation_id") != str(outbox.operation_id)
            or payload.get("stored_file_id") != str(outbox.stored_file_id)
            or (owner_kind, payload.get("photo_id")) != _outbox_owner(outbox)
            or file_kind != outbox.stored_file.kind
            or payload.get("reason") != outbox.reason
            or payload.get("actor_user_id") != str(outbox.actor_user_id)
            or payload.get("actor_roles_at_time") != outbox.actor_roles_at_time
            or ack_recorded_at != outbox.recorded_at
        ):
            raise ValueError("purge acknowledgment does not match the agency outbox")
        PhotoPurgeDelivery.objects.get_or_create(
            organization_id=organization_id,
            outbox=outbox,
            defaults={
                "command_id": outbox.command_id,
                "recorded_at": outbox.recorded_at,
                "actor_user_id": outbox.actor_user_id,
                "actor_roles_at_time": outbox.actor_roles_at_time,
            },
        )
        remove_record(settings.CYA_PHOTO_PURGE_SPOOL_ROOT, "acks", agency_id, operation_id)
        report.acknowledged += 1
    return report


def _pending_acks(organization_id, limit):
    return pending_records(
        settings.CYA_PHOTO_PURGE_SPOOL_ROOT, "acks", str(organization_id), limit=limit
    )


def export_routing_photo_purges_for_restore(agency_id, *, limit=10000):
    """Export every routing marker to durable spool, ``limit`` markers per page.

    This command never connects to an agency DB. It pages until a short page, so the export is
    never cut off at ``limit``; it returns the total exported."""
    if not 1 <= limit <= 10000:
        raise ValueError("restore purge export limit must be from 1 through 10000")
    if pending_records(settings.CYA_PHOTO_PURGE_SPOOL_ROOT, "purges", str(agency_id), limit=1):
        raise ValueError("agency purge spool must be empty before restore export")
    base = (
        RoutingPhotoPurge.objects.using(ROUTING_ALIAS)
        .filter(agency_id=agency_id)
        .select_related("audit_event")
        .order_by("recorded_at", "pk")
    )
    count = 0
    after = None
    while True:
        page = base
        if after is not None:
            page = page.filter(
                Q(recorded_at__gt=after[0]) | Q(recorded_at=after[0], pk__gt=after[1])
            )
        markers = list(page[:limit])
        for marker in markers:
            event = marker.audit_event
            snapshot = event.new_snapshot
            if not isinstance(snapshot, dict):
                raise ValueError("routing purge audit snapshot is malformed")
            if marker.owner_kind not in PURGE_ACTIONS:
                raise ValueError("routing purge marker has an invalid owner")
            original = _marker_snapshot(
                marker.owner_kind,
                marker.file_kind,
                str(marker.photo_id),
                {
                    "operation_id": str(marker.operation_id),
                    "reason": marker.reason,
                    "actor_user_id": str(event.actor_id),
                },
            )
            requested_at = snapshot.get("requested_at")
            roles = snapshot.get("actor_roles_at_time")
            if (
                event.action != PURGE_ACTIONS[marker.owner_kind]
                or event.agency_id != str(agency_id)
                or event.actor_kind != "AGENCY_USER"
                or event.target_type != "stored_file"
                or event.target_id != str(marker.file_identifier)
                or any(snapshot.get(key) != value for key, value in original.items())
                or not isinstance(requested_at, str)
                or not isinstance(roles, list)
                or any(not isinstance(role, str) for role in roles)
            ):
                raise ValueError("routing purge marker is inconsistent with its audit event")
            write_record(
                settings.CYA_PHOTO_PURGE_SPOOL_ROOT,
                "restore-purges",
                agency_id,
                str(marker.operation_id),
                {
                    "organization_id": str(agency_id),
                    "source_operation_id": str(marker.operation_id),
                    "stored_file_id": str(marker.file_identifier),
                    "photo_id": str(marker.photo_id),
                    "owner_kind": marker.owner_kind,
                    "file_kind": marker.file_kind,
                    "reason": marker.reason,
                    "request_actor_id": str(event.actor_id),
                    "actor_roles_at_time": roles,
                    "recorded_at": requested_at,
                },
            )
            count += 1
        if len(markers) < limit:
            return count
        after = (markers[-1].recorded_at, markers[-1].pk)


def _clear_superseded_photo_purge_records(agency_id, operation_id):
    for kind in ("acks", "purges"):
        remove_record(
            settings.CYA_PHOTO_PURGE_SPOOL_ROOT,
            kind,
            agency_id,
            operation_id,
            missing_ok=True,
        )


def apply_photo_purges_before_restore_release(organization_id, *, limit=10000):
    """Apply every routing-exported purge marker in the fenced agency DB before users return.

    Each page of ``limit`` records checks the operator fence again, and every record is consumed
    or the call raises, so the loop ends; a record still in the spool afterwards is an error, and
    the agency stays fenced."""
    if not 1 <= limit <= 10000:
        raise ValueError("restore purge apply limit must be from 1 through 10000")
    applied = 0
    while True:
        page = _apply_restore_purge_page(organization_id, limit)
        applied += page
        if page < limit:
            break
    if pending_records(
        settings.CYA_PHOTO_PURGE_SPOOL_ROOT, "restore-purges", str(organization_id), limit=1
    ):
        raise ValueError("restore purge spool still holds records; keep the agency fenced")
    return applied


def _apply_restore_purge_page(organization_id, limit):
    """Apply one page of routing-exported purge markers under the operator fence."""
    from uuid import UUID, uuid4

    from cya.accounts.models import Organization
    from cya.authorization.persistence import digest
    from cya.core.audit_commands import Actor, Plan, run_command
    from cya.deficiencies.photo_lifecycle import _remove_purged_server_copy
    from cya.deficiencies.photo_store import PhotoStoreError, delete_file
    from cya.routing.schema import FENCE_MANUAL, fence_holder
    from cya.stored_files.models import StoredFile, StoredFileEvent
    from cya.vehicle_checks.facade import DeficiencyLock, DeficiencyPhoto, DeficiencyPhotoEvent

    maintenance, holder = fence_holder(organization_id)
    if not maintenance or holder != FENCE_MANUAL:
        raise ValueError("agency must remain under the operator restore fence")
    applied = 0
    entries = pending_records(
        settings.CYA_PHOTO_PURGE_SPOOL_ROOT,
        "restore-purges",
        str(organization_id),
        limit=limit,
    )
    for agency_id, source_operation_id, _path in entries:
        payload = read_record(
            settings.CYA_PHOTO_PURGE_SPOOL_ROOT,
            "restore-purges",
            agency_id,
            source_operation_id,
        )
        expected = {
            "organization_id",
            "source_operation_id",
            "stored_file_id",
            "photo_id",
            "reason",
            "request_actor_id",
            "actor_roles_at_time",
            "recorded_at",
        }
        if (
            not _has_fields(payload, expected)
            or payload["organization_id"] != str(organization_id)
            or payload["source_operation_id"] != source_operation_id
            or not isinstance(payload["actor_roles_at_time"], list)
            or any(not isinstance(role, str) for role in payload["actor_roles_at_time"])
            or not isinstance(payload["reason"], str)
        ):
            raise ValueError("restore purge spool record has invalid fields")
        for key in ("source_operation_id", "stored_file_id", "photo_id", "request_actor_id"):
            try:
                if str(UUID(payload[key])) != payload[key]:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError(f"restore purge spool {key} is invalid") from exc
        try:
            recorded_at = datetime.fromisoformat(payload["recorded_at"])
        except (TypeError, ValueError) as exc:
            raise ValueError("restore purge spool timestamp is invalid") from exc
        if timezone.is_naive(recorded_at):
            raise ValueError("restore purge spool timestamp must include a timezone")
        owner_kind, file_kind = _owner(payload)
        if owner_kind != DEFICIENCY_PHOTO:
            outbox = files_of(owner_kind).replay_restore_purge(
                organization_id, payload, source_operation_id, recorded_at
            )
            if outbox is None:
                # The backup predates the upload: no row to annotate, but a restored local copy
                # is still removed before the spool record is closed.
                delete_file(
                    settings.CYA_PHOTO_STORE_ROOT,
                    organization_id,
                    payload["stored_file_id"],
                    kind=file_kind,
                )
            elif _remove_purged_server_copy(organization_id, outbox) not in {
                "removed",
                "already",
            }:
                raise PhotoStoreError("restore purge local file cleanup failed")
            _clear_superseded_photo_purge_records(agency_id, source_operation_id)
            remove_record(
                settings.CYA_PHOTO_PURGE_SPOOL_ROOT,
                "restore-purges",
                agency_id,
                source_operation_id,
            )
            applied += 1
            continue
        job_key = json.dumps(
            [source_operation_id, payload["photo_id"], payload["stored_file_id"]],
            separators=(",", ":"),
        )
        replay_operation_id = str(
            worker_operation_id(
                str(organization_id),
                "worker.photo_purge_restore",
                "DEFICIENCY_PHOTO_PURGE",
                job_key,
            )
        )
        outbox = PhotoPurgeOutbox.objects.filter(
            organization_id=organization_id,
            source_operation_id=source_operation_id,
        ).first()
        if outbox is None:
            outbox = PhotoPurgeOutbox.objects.filter(
                organization_id=organization_id,
                operation_id=source_operation_id,
            ).first()
        if outbox is not None:
            if (
                str(outbox.photo_id) != payload["photo_id"]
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
            if not DeficiencyPhotoEvent.objects.filter(
                organization_id=organization_id,
                photo_id=outbox.photo_id,
                event_type=DeficiencyPhotoEvent.PURGE,
                operation_id=outbox.operation_id,
                command_id=outbox.command_id,
                recorded_at=outbox.recorded_at,
                actor_user_id=outbox.actor_user_id,
                actor_roles_at_time=outbox.actor_roles_at_time,
            ).exists():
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
        else:
            photo = DeficiencyPhoto.objects.filter(
                organization_id=organization_id,
                pk=payload["photo_id"],
                stored_file_id=payload["stored_file_id"],
            ).first()
            if photo is None:
                # A backup can predate both the upload and its later purge. The routing marker
                # remains authoritative; there is no agency row to annotate, but a restored local
                # copy must still be removed before this spool record is closed.
                delete_file(
                    settings.CYA_PHOTO_STORE_ROOT,
                    organization_id,
                    payload["stored_file_id"],
                )
                _clear_superseded_photo_purge_records(agency_id, source_operation_id)
                remove_record(
                    settings.CYA_PHOTO_PURGE_SPOOL_ROOT,
                    "restore-purges",
                    agency_id,
                    source_operation_id,
                )
                applied += 1
                continue
            has_removal = DeficiencyPhotoEvent.objects.filter(
                organization_id=organization_id,
                photo_id=photo.pk,
                event_type=DeficiencyPhotoEvent.REMOVE,
            ).exists()
            if not has_removal:
                removal_job_key = json.dumps(
                    ["restore_purge_implied_removal", source_operation_id, str(photo.pk)],
                    separators=(",", ":"),
                )
                removal_operation_id = str(
                    worker_operation_id(
                        str(organization_id),
                        "worker.photo_purge_restore",
                        "DEFICIENCY_PHOTO_REMOVE",
                        removal_job_key,
                    )
                )

                def authorize_removal(org, *, job_key=removal_job_key):
                    org = Organization.objects.select_for_update().get(pk=org.pk)
                    if org.active is not True:
                        raise PhotoStoreError("organization is inactive")
                    return Actor(service_identity="worker.photo_purge_restore", job_key=job_key)

                def prepare_removal(
                    actor,
                    *,
                    photo_id=str(photo.pk),
                    deficiency_id=str(photo.deficiency_id),
                    job_key=removal_job_key,
                    operation_id=removal_operation_id,
                    recorded_at=recorded_at,
                ):
                    lock = (
                        DeficiencyLock.objects.select_for_update()
                        .filter(
                            organization_id=organization_id,
                            deficiency_id=deficiency_id,
                        )
                        .first()
                    )
                    locked_photo = (
                        DeficiencyPhoto.objects.select_for_update()
                        .filter(
                            organization_id=organization_id,
                            pk=photo_id,
                            deficiency_id=deficiency_id,
                        )
                        .first()
                    )
                    if lock is None or locked_photo is None:
                        raise PhotoStoreError("restore purge photo metadata changed")
                    events = DeficiencyPhotoEvent.objects.filter(
                        organization_id=organization_id, photo_id=photo_id
                    )
                    if events.filter(event_type=DeficiencyPhotoEvent.PURGE).exists():
                        raise PhotoStoreError("purge event exists without its replay outbox")
                    if events.filter(event_type=DeficiencyPhotoEvent.REMOVE).exists():
                        return Plan(
                            response_body={"code": "PHOTO_RESTORE_REMOVAL_ALREADY_RECORDED"},
                            apply=lambda _receipt, _actor: None,
                            response_status=200,
                            target_type="DEFICIENCY_PHOTO",
                            target_id=photo_id,
                        )
                    sequence = (
                        events.order_by("-sequence").values_list("sequence", flat=True).first() or 0
                    ) + 1

                    def apply(receipt, current):
                        DeficiencyPhotoEvent.objects.create(
                            organization_id=organization_id,
                            photo=locked_photo,
                            operation_id=operation_id,
                            sequence=sequence,
                            event_type=DeficiencyPhotoEvent.REMOVE,
                            reason="Marked removed during restore purge replay",
                            command=receipt,
                            recorded_at=recorded_at,
                            actor_user=current.user,
                            actor_roles_at_time=list(current.roles),
                            service_identity=current.service_identity,
                            job_key=current.job_key,
                        )

                    return Plan(
                        response_body={"code": "PHOTO_RESTORE_REMOVAL_RECORDED"},
                        apply=apply,
                        response_status=200,
                        target_type="DEFICIENCY_PHOTO",
                        target_id=photo_id,
                        new_snapshot={
                            "schema_version": 1,
                            "values": {
                                "photo_id": photo_id,
                                "removal_state": "RESTORE_REPLAY",
                            },
                        },
                        recorded_at=recorded_at,
                    )

                # Core housekeeping (TEN-7): restore replay finishes a purge requested
                # before, whatever modules the agency has now; the user's command stays gated.
                prepare_removal.cya_module = CORE
                run_command(
                    organization_id=str(organization_id),
                    operation_id=removal_operation_id,
                    command_type="DEFICIENCY_PHOTO_REMOVE",
                    request_digest=digest(
                        {
                            "source_operation_id": source_operation_id,
                            "photo_id": str(photo.pk),
                            "reason": "Marked removed during restore purge replay",
                        }
                    ),
                    correlation_id=str(uuid4()),
                    request_attempt_id=str(uuid4()),
                    authorize=authorize_removal,
                    prepare=prepare_removal,
                )

            def authorize(org, *, job_key=job_key):
                org = Organization.objects.select_for_update().get(pk=org.pk)
                if org.active is not True:
                    raise PhotoStoreError("organization is inactive")
                return Actor(
                    service_identity="worker.photo_purge_restore",
                    job_key=job_key,
                )

            def prepare(
                actor,
                *,
                photo=photo,
                job_key=job_key,
                payload=payload,
                recorded_at=recorded_at,
                replay_operation_id=replay_operation_id,
                source_operation_id=source_operation_id,
            ):
                lock = (
                    DeficiencyLock.objects.select_for_update()
                    .filter(
                        organization_id=organization_id,
                        deficiency_id=photo.deficiency_id,
                    )
                    .first()
                )
                if lock is None:
                    raise PhotoStoreError("deficiency lock is missing")
                if DeficiencyPhotoEvent.objects.filter(
                    organization_id=organization_id,
                    photo_id=photo.pk,
                    event_type=DeficiencyPhotoEvent.PURGE,
                ).exists():
                    raise PhotoStoreError("purge event exists without its replay outbox")
                stored_file = StoredFile.objects.select_for_update().get(
                    organization_id=organization_id, pk=photo.stored_file_id
                )
                photo_sequence = (
                    DeficiencyPhotoEvent.objects.filter(
                        organization_id=organization_id, photo_id=photo.pk
                    )
                    .order_by("-sequence")
                    .values_list("sequence", flat=True)
                    .first()
                    or 0
                ) + 1
                file_sequence = (
                    StoredFileEvent.objects.filter(
                        organization_id=organization_id,
                        stored_file_id=stored_file.pk,
                    )
                    .order_by("-sequence")
                    .values_list("sequence", flat=True)
                    .first()
                    or 0
                ) + 1
                holder = {}

                def apply(receipt, current):
                    DeficiencyPhotoEvent.objects.create(
                        organization_id=organization_id,
                        photo=photo,
                        operation_id=replay_operation_id,
                        sequence=photo_sequence,
                        event_type=DeficiencyPhotoEvent.PURGE,
                        reason=payload["reason"],
                        command=receipt,
                        recorded_at=recorded_at,
                        actor_user=current.user,
                        actor_roles_at_time=list(current.roles),
                        service_identity=current.service_identity,
                        job_key=current.job_key,
                    )
                    StoredFileEvent.objects.create(
                        organization_id=organization_id,
                        stored_file=stored_file,
                        command=receipt,
                        operation_id=replay_operation_id,
                        sequence=file_sequence,
                        event_type=StoredFileEvent.PURGED,
                        recorded_at=recorded_at,
                        actor_user=current.user,
                        actor_roles_at_time=list(current.roles),
                    )
                    holder["outbox"] = PhotoPurgeOutbox.objects.create(
                        organization_id=organization_id,
                        photo_id=photo.pk,
                        stored_file=stored_file,
                        operation_id=replay_operation_id,
                        request_actor_id=payload["request_actor_id"],
                        source_operation_id=source_operation_id,
                        reason=payload["reason"],
                        command=receipt,
                        recorded_at=recorded_at,
                        actor_user=current.user,
                        actor_roles_at_time=list(current.roles),
                        service_identity=current.service_identity,
                        job_key=current.job_key,
                    )
                    PhotoPurgeDelivery.objects.create(
                        organization_id=organization_id,
                        outbox=holder["outbox"],
                        command=receipt,
                        recorded_at=recorded_at,
                        actor_user=current.user,
                        actor_roles_at_time=list(current.roles),
                    )

                return Plan(
                    response_body={"code": "PHOTO_PURGE_RESTORED", "photo_id": str(photo.pk)},
                    apply=apply,
                    response_status=200,
                    target_type="STORED_FILE",
                    target_id=str(stored_file.pk),
                    new_snapshot={
                        "schema_version": 1,
                        "values": {
                            "photo_id": str(photo.pk),
                            "source_operation_id": source_operation_id,
                            "purge_state": "RECORDED",
                        },
                    },
                    recorded_at=recorded_at,
                )

            # Core housekeeping (TEN-7): as the implied removal above.
            prepare.cya_module = CORE
            run_command(
                organization_id=str(organization_id),
                operation_id=replay_operation_id,
                command_type="DEFICIENCY_PHOTO_PURGE",
                request_digest=digest(
                    {
                        "source_operation_id": source_operation_id,
                        "photo_id": payload["photo_id"],
                        "stored_file_id": payload["stored_file_id"],
                        "reason": payload["reason"],
                    }
                ),
                correlation_id=str(uuid4()),
                request_attempt_id=str(uuid4()),
                authorize=authorize,
                prepare=prepare,
            )
            outbox = PhotoPurgeOutbox.objects.get(
                organization_id=organization_id,
                source_operation_id=source_operation_id,
            )
        result = _remove_purged_server_copy(organization_id, outbox)
        if result not in {"removed", "already"}:
            raise PhotoStoreError("restore purge local file cleanup failed")
        _clear_superseded_photo_purge_records(agency_id, source_operation_id)
        remove_record(
            settings.CYA_PHOTO_PURGE_SPOOL_ROOT,
            "restore-purges",
            agency_id,
            source_operation_id,
        )
        applied += 1
    return applied
