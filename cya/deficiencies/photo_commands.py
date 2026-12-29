"""Audited deficiency-photo commands (SPEC PHO-5/7)."""

import re
from uuid import UUID

from django.db.models import Exists, OuterRef
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.persistence import digest
from cya.authorization.policy import ResourceContext, permitted
from cya.core.audit_commands import CommandDenied, Plan, run_command
from cya.deficiencies import service, subjects
from cya.deficiencies.commands import _authorizer
from cya.deficiencies.models import (
    Deficiency,
    DeficiencyLock,
    DeficiencyPhoto,
    DeficiencyPhotoEvent,
    DeficiencyProjection,
    PhotoPurgeOutbox,
    StoredFile,
    StoredFileEvent,
)
from cya.deficiencies.service import DeficiencyError, canonical, text
from cya.deficiencies.transitions import ACTIVE_STATUSES

ADD_ACTION = "add_deficiency_photo"
ADD_COMMAND_TYPE = "DEFICIENCY_PHOTO_ADD"
MAX_ACTIVE_PHOTOS = 10
REMOVE_ACTION = "remove_deficiency_photo"
PURGE_ACTION = "purge_deficiency_photo"


def _operation_id(value):
    canonical(value, "operation_id")
    if UUID(value).version != 4:
        raise DeficiencyError("MALFORMED_REQUEST", "operation_id must be a version 4 UUID")


def add_photo(
    *,
    organization_id,
    actor_id,
    deficiency_id,
    operation_id,
    original_sha256,
    content_hash,
    stored_file_id,
    width,
    height,
    size_bytes,
    correlation_id,
    request_attempt_id,
    about_asset=False,
):
    """Commit the processed file's immutable metadata after its disk copy is durable.

    The caller writes the random file identifier to the private store first and removes it if
    this command refuses, fails, or resolves to an idempotent replay.
    """
    organization_id = canonical(organization_id, "organization_id")
    actor_id = canonical(actor_id, "actor_id")
    deficiency_id = canonical(deficiency_id, "deficiency_id")
    operation_id = canonical(operation_id, "operation_id")
    stored_file_id = canonical(stored_file_id, "stored_file_id")
    _operation_id(operation_id)
    if not isinstance(original_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", original_sha256):
        raise DeficiencyError("MALFORMED_REQUEST", "invalid photo digest")
    if not isinstance(content_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", content_hash):
        raise DeficiencyError("MALFORMED_REQUEST", "invalid stored-file digest")
    if not (
        isinstance(width, int)
        and not isinstance(width, bool)
        and isinstance(height, int)
        and not isinstance(height, bool)
        and 1 <= width <= 2048
        and 1 <= height <= 2048
        and isinstance(size_bytes, int)
        and not isinstance(size_bytes, bool)
        and 1 <= size_bytes <= 20_000_000
    ):
        raise DeficiencyError("MALFORMED_REQUEST", "invalid processed photo metadata")

    asset_id = service.asset_subject(organization_id, deficiency_id, about_asset)
    photo_id = new_id()
    request_digest = digest({"deficiency_id": deficiency_id, "original_sha256": original_sha256})

    def prepare(actor):
        lock = (
            DeficiencyLock.objects.select_for_update()
            .filter(organization_id=organization_id, deficiency_id=deficiency_id)
            .first()
        )
        # A vehicle's caller reads through the vehicle-only managers, so it finds no asset's problem.
        headers = Deficiency.all_subjects if about_asset else Deficiency.objects
        states = DeficiencyProjection.all_subjects if about_asset else DeficiencyProjection.objects
        deficiency = headers.filter(organization_id=organization_id, pk=deficiency_id).first()
        projection = (
            states.filter(organization_id=organization_id, deficiency_id=deficiency_id)
            .values("status")
            .first()
        )
        if lock is None or deficiency is None or projection is None:
            raise DeficiencyError("NOT_FOUND", "deficiency was not found", status=404)
        if projection["status"] not in ACTIVE_STATUSES:
            raise DeficiencyError(
                "DEFICIENCY_CLOSED",
                "photos cannot be added to a closed deficiency",
                status=409,
            )
        removed = DeficiencyPhotoEvent.objects.filter(
            organization_id=organization_id,
            photo_id=OuterRef("pk"),
            event_type=DeficiencyPhotoEvent.REMOVE,
        )
        active_count = (
            DeficiencyPhoto.objects.filter(
                organization_id=organization_id, deficiency_id=deficiency_id
            )
            .annotate(has_removal=Exists(removed))
            .filter(has_removal=False)
            .count()
        )
        if active_count >= MAX_ACTIVE_PHOTOS:
            raise DeficiencyError(
                "PHOTO_LIMIT_REACHED",
                "this deficiency already has 10 active photos",
                status=409,
            )
        sequence = (
            DeficiencyPhoto.objects.filter(
                organization_id=organization_id, deficiency_id=deficiency_id
            )
            .order_by("-sequence")
            .values_list("sequence", flat=True)
            .first()
            or 0
        ) + 1
        recorded_at = timezone.now()

        def apply(receipt, current):
            StoredFile.objects.create(
                id=stored_file_id,
                organization_id=organization_id,
                content_hash=content_hash,
                kind="JPEG",
                size_bytes=size_bytes,
                width=width,
                height=height,
                command=receipt,
                recorded_at=recorded_at,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
            )
            DeficiencyPhoto.objects.create(
                id=photo_id,
                organization_id=organization_id,
                deficiency=deficiency,
                stored_file_id=stored_file_id,
                operation_id=operation_id,
                sequence=sequence,
                command=receipt,
                recorded_at=recorded_at,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
            )

        return Plan(
            response_body={
                "code": "DEFICIENCY_PHOTO_ADDED",
                "photo_id": photo_id,
                "stored_file_id": stored_file_id,
                "sequence": sequence,
                "width": width,
                "height": height,
                "size_bytes": size_bytes,
                "recorded_at": recorded_at.isoformat(),
            },
            apply=apply,
            response_status=201,
            target_type="DEFICIENCY",
            target_id=deficiency_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"photo_id": photo_id, "stored_file_id": stored_file_id},
            },
            recorded_at=recorded_at,
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=ADD_COMMAND_TYPE,
        request_digest=request_digest,
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(
            organization_id,
            actor_id,
            ADD_ACTION,
            context=ResourceContext(),
            asset_id=asset_id,
        ),
        prepare=subjects.owned(prepare, asset_id),
    )


def _next_event_sequence(photo_id, organization_id):
    return (
        DeficiencyPhotoEvent.objects.filter(organization_id=organization_id, photo_id=photo_id)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
        or 0
    ) + 1


def remove_photo(
    *,
    organization_id,
    actor_id,
    deficiency_id,
    photo_id,
    operation_id,
    reason,
    correlation_id,
    request_attempt_id,
    about_asset=False,
):
    """Append an audited removal event; keep its record and image for history."""
    organization_id = canonical(organization_id, "organization_id")
    actor_id = canonical(actor_id, "actor_id")
    deficiency_id = canonical(deficiency_id, "deficiency_id")
    photo_id = canonical(photo_id, "photo_id")
    operation_id = canonical(operation_id, "operation_id")
    _operation_id(operation_id)
    reason = text(reason, "reason", 4000)
    asset_id = service.asset_subject(organization_id, deficiency_id, about_asset)
    request_digest = digest(
        {"deficiency_id": deficiency_id, "photo_id": photo_id, "reason": reason}
    )

    def prepare(actor):
        lock = (
            DeficiencyLock.objects.select_for_update()
            .filter(organization_id=organization_id, deficiency_id=deficiency_id)
            .first()
        )
        photo = DeficiencyPhoto.objects.filter(
            organization_id=organization_id,
            deficiency_id=deficiency_id,
            pk=photo_id,
        ).first()
        if lock is None or photo is None:
            raise DeficiencyError("NOT_FOUND", "photo was not found", status=404)
        author_id = str(photo.actor_user_id)
        if asset_id is not None:
            allowed = subjects.asset_access(actor.user).may(REMOVE_ACTION, author_id=author_id)
        else:
            allowed = permitted(
                REMOVE_ACTION,
                actor_id,
                actor.roles,
                context=ResourceContext(author_id=author_id),
            )
        if not allowed:
            raise CommandDenied(actor)
        events = list(
            DeficiencyPhotoEvent.objects.filter(
                organization_id=organization_id, photo_id=photo_id
            ).order_by("sequence")
        )
        if any(row.event_type == DeficiencyPhotoEvent.REMOVE for row in events):
            raise DeficiencyError("PHOTO_ALREADY_REMOVED", "photo was already removed", status=409)
        if any(row.event_type == DeficiencyPhotoEvent.PURGE for row in events):
            raise DeficiencyError("PHOTO_PURGED", "photo was purged", status=410)
        recorded_at = timezone.now()
        sequence = _next_event_sequence(photo_id, organization_id)

        def apply(receipt, current):
            DeficiencyPhotoEvent.objects.create(
                organization_id=organization_id,
                photo=photo,
                operation_id=operation_id,
                sequence=sequence,
                event_type=DeficiencyPhotoEvent.REMOVE,
                reason=reason,
                command=receipt,
                recorded_at=recorded_at,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
            )

        return Plan(
            response_body={"code": "PHOTO_REMOVED", "photo_id": photo_id, "sequence": sequence},
            apply=apply,
            response_status=201,
            target_type="DEFICIENCY_PHOTO",
            target_id=photo_id,
            new_snapshot={"schema_version": 1, "values": {"photo_id": photo_id}},
            recorded_at=recorded_at,
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type="DEFICIENCY_PHOTO_REMOVE",
        request_digest=request_digest,
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(organization_id, actor_id, asset_id=asset_id),
        prepare=subjects.owned(prepare, asset_id),
    )


def purge_photo(
    *,
    organization_id,
    actor_id,
    deficiency_id,
    photo_id,
    operation_id,
    reason,
    correlation_id,
    request_attempt_id,
    about_asset=False,
):
    """Mark a removed image unservable and queue the durable routing handoff."""
    organization_id = canonical(organization_id, "organization_id")
    actor_id = canonical(actor_id, "actor_id")
    deficiency_id = canonical(deficiency_id, "deficiency_id")
    photo_id = canonical(photo_id, "photo_id")
    operation_id = canonical(operation_id, "operation_id")
    _operation_id(operation_id)
    reason = text(reason, "reason", 4000)
    asset_id = service.asset_subject(organization_id, deficiency_id, about_asset)
    request_digest = digest(
        {"deficiency_id": deficiency_id, "photo_id": photo_id, "reason": reason}
    )

    def prepare(actor):
        lock = (
            DeficiencyLock.objects.select_for_update()
            .filter(organization_id=organization_id, deficiency_id=deficiency_id)
            .first()
        )
        photo = (
            DeficiencyPhoto.objects.select_related("stored_file")
            .filter(organization_id=organization_id, deficiency_id=deficiency_id, pk=photo_id)
            .first()
        )
        if lock is None or photo is None:
            raise DeficiencyError("NOT_FOUND", "photo was not found", status=404)
        events = list(
            DeficiencyPhotoEvent.objects.filter(
                organization_id=organization_id, photo_id=photo_id
            ).order_by("sequence")
        )
        if not any(row.event_type == DeficiencyPhotoEvent.REMOVE for row in events):
            raise DeficiencyError(
                "PHOTO_NOT_REMOVED", "remove the photo before purging it", status=409
            )
        if any(row.event_type == DeficiencyPhotoEvent.PURGE for row in events):
            raise DeficiencyError("PHOTO_ALREADY_PURGED", "photo was already purged", status=409)
        stored_file = StoredFile.objects.select_for_update().get(pk=photo.stored_file_id)
        recorded_at = timezone.now()
        sequence = _next_event_sequence(photo_id, organization_id)
        file_sequence = (
            StoredFileEvent.objects.filter(
                organization_id=organization_id, stored_file_id=stored_file.pk
            )
            .order_by("-sequence")
            .values_list("sequence", flat=True)
            .first()
            or 0
        ) + 1
        outbox_id = new_id()

        def apply(receipt, current):
            DeficiencyPhotoEvent.objects.create(
                organization_id=organization_id,
                photo=photo,
                operation_id=operation_id,
                sequence=sequence,
                event_type=DeficiencyPhotoEvent.PURGE,
                reason=reason,
                command=receipt,
                recorded_at=recorded_at,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
            )
            StoredFileEvent.objects.create(
                organization_id=organization_id,
                stored_file=stored_file,
                command=receipt,
                operation_id=operation_id,
                sequence=file_sequence,
                event_type=StoredFileEvent.PURGED,
                recorded_at=recorded_at,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
            )
            PhotoPurgeOutbox.objects.create(
                id=outbox_id,
                organization_id=organization_id,
                photo_id=photo.pk,
                stored_file=stored_file,
                operation_id=operation_id,
                request_actor_id=current.user.pk,
                reason=reason,
                command=receipt,
                recorded_at=recorded_at,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
            )

        return Plan(
            response_body={
                "code": "PURGE_PENDING",
                "photo_id": photo_id,
                "purge_state": "PENDING",
            },
            apply=apply,
            response_status=202,
            target_type="DEFICIENCY_PHOTO",
            target_id=photo_id,
            new_snapshot={"schema_version": 1, "values": {"photo_id": photo_id}},
            recorded_at=recorded_at,
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type="DEFICIENCY_PHOTO_PURGE",
        request_digest=request_digest,
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(organization_id, actor_id, PURGE_ACTION, asset_id=asset_id),
        prepare=subjects.owned(prepare, asset_id),
    )
