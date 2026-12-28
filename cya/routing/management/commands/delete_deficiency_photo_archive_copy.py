"""Operator action: delete one purged file from the off-host archive and audit it.

A purge marker names its owner: a deficiency photo, a property incident's photo or document
(issue #617), or a maintenance record's (issue #809). The routing audit action, and the snapshot, follow the owner, so an incident
file's deletion is never recorded as a deficiency photo's."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import RoutingPhotoPurge, RoutingPhotoPurgeArchiveDeletion
from cya.routing.photo_archive_deletion import (
    PhotoArchiveDeleteUnavailable,
    delete_archive_object,
)

DELETE_ACTIONS = {
    "DEFICIENCY_PHOTO": "DEFICIENCY_PHOTO_ARCHIVE_DELETE",
    "PROPERTY_INCIDENT_FILE": "PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE",
    "MAINTENANCE_FILE": "MAINTENANCE_FILE_ARCHIVE_DELETE",
}
OWNER_KEYS = {
    "PROPERTY_INCIDENT_FILE": "incident_file_id",
    "MAINTENANCE_FILE": "maintenance_file_id",
}


def _deletion_snapshot(purge, archive_result):
    snapshot = {
        "agency_id": purge.agency_id,
        "file_identifier": purge.file_identifier,
        "archive_object": archive_result,
    }
    if purge.owner_kind != "DEFICIENCY_PHOTO":
        snapshot.update(
            {
                "owner_kind": purge.owner_kind,
                OWNER_KEYS[purge.owner_kind]: str(purge.photo_id),
                "file_kind": purge.file_kind,
            }
        )
    return snapshot


class Command(BaseCommand):
    help = (
        "Delete one purged archive object (a deficiency photo, or a property incident's or a"
        " maintenance record's photo or document) using the operator-only credential."
    )

    def add_arguments(self, parser):
        parser.add_argument("--purge-id", required=True)
        parser.add_argument("--operation-id", required=True)
        parser.add_argument("--operator-label", required=True)

    def handle(self, *args, **options):
        try:
            purge_id = str(UUID(options["purge_id"]))
            operation_id = str(UUID(options["operation_id"]))
            if (
                purge_id != options["purge_id"]
                or operation_id != options["operation_id"]
                or UUID(operation_id).version != 4
            ):
                raise ValueError
        except (ValueError, TypeError, AttributeError) as exc:
            raise CommandError(
                "purge and operation ids must be canonical UUIDs (operation v4)"
            ) from exc
        operator_label = options["operator_label"].strip()
        if not operator_label or len(operator_label) > 200:
            raise CommandError("operator label must be 1 to 200 characters")

        try:
            with transaction.atomic(using=ROUTING_ALIAS):
                purge = (
                    RoutingPhotoPurge.objects.using(ROUTING_ALIAS)
                    .select_for_update()
                    .get(pk=purge_id)
                )
                existing = (
                    RoutingPhotoPurgeArchiveDeletion.objects.using(ROUTING_ALIAS)
                    .filter(purge_id=purge_id)
                    .first()
                )
                action = DELETE_ACTIONS.get(purge.owner_kind)
                if action is None:
                    raise CommandError("routing photo purge marker has an unknown owner")
                archive_result = delete_archive_object(
                    purge.agency_id, purge.file_identifier, kind=purge.file_kind
                )

                if existing is not None:
                    record_change(
                        operation_id=operation_id,
                        actor=RoutingActor.operator(operator_label),
                        action=f"{action}_RETRY",
                        target=("stored_file", purge.file_identifier),
                        prior={"archive_deletion_receipt": str(existing.pk)},
                        new={
                            **_deletion_snapshot(purge, archive_result),
                            "reason": "late immutable archive upload after purge",
                        },
                        agency=purge.agency_id,
                    )
                    self.stdout.write(f"archive_deleted={archive_result} audit_recorded=1 retry=1")
                    return

                def apply(event):
                    RoutingPhotoPurgeArchiveDeletion(
                        purge=purge,
                        recorded_at=event.recorded_at,
                        audit_event=event,
                    ).save(using=ROUTING_ALIAS)

                record_change(
                    operation_id=operation_id,
                    actor=RoutingActor.operator(operator_label),
                    action=action,
                    target=("stored_file", purge.file_identifier),
                    prior=None,
                    new=_deletion_snapshot(purge, archive_result),
                    agency=purge.agency_id,
                    apply=apply,
                    apply_event=True,
                )
        except RoutingPhotoPurge.DoesNotExist as exc:
            raise CommandError("routing photo purge marker was not found") from exc
        except PhotoArchiveDeleteUnavailable as exc:
            raise CommandError("archive deletion failed; no deletion receipt was recorded") from exc
        self.stdout.write("archive_deleted=1 audit_recorded=1")
