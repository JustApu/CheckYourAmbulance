"""The stored-file records every module shares (SPEC 17.10; issue #720).

`StoredFile`, `StoredFileEvent` and `PhotoPurgeOutbox` have an app of their own because the shared
stored-file code and both owning modules use them. This app is installed with either module and
names neither: the purge outbox holds its owner's id as a plain field, and the foreign key to
each owner belongs to cya.module_links. Do not import a
module's models or facade here. cya.deficiencies.models re-exports every name.
"""

from functools import reduce
from operator import or_

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id
from cya.core.evidence import MAX_TEXT, Evidence
from cya.core.fields import non_blank, organization_fk

STORED_FILE_EVENT_TYPES = ("ARCHIVED", "SERVER_COPY_REMOVED", "SERVER_COPY_RESTORED", "PURGED")


class StoredFile(Evidence):
    """One private file belonging to exactly one record (SPEC §17.10, FS-2): a processed JPEG
    photo, or a PDF document kept unaltered for a property incident (PHO-10), which has no
    pixel size."""

    JPEG = "JPEG"
    PDF = "PDF"

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    content_hash = models.CharField(max_length=64)
    kind = models.CharField(max_length=10, default="JPEG")
    size_bytes = models.PositiveBigIntegerField()
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = "stored_file"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="storedfile_org_id"),
            models.CheckConstraint(
                condition=models.Q(content_hash__regex=r"^[0-9a-f]{64}$"),
                name="storedfile_sha256",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=("JPEG", "PDF")), name="storedfile_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(size_bytes__gt=0, size_bytes__lte=20_000_000),
                name="storedfile_size",
            ),
            models.CheckConstraint(
                condition=models.Q(kind="JPEG", width__gte=1, width__lte=2048)
                | models.Q(kind="PDF", width__isnull=True),
                name="storedfile_width",
            ),
            models.CheckConstraint(
                condition=models.Q(kind="JPEG", height__gte=1, height__lte=2048)
                | models.Q(kind="PDF", height__isnull=True),
                name="storedfile_height",
            ),
        ]


class StoredFileEvent(models.Model):
    """Append-only copy/archive/purge history; it never contains image bytes or a disk path."""

    ARCHIVED = "ARCHIVED"
    SERVER_COPY_REMOVED = "SERVER_COPY_REMOVED"
    SERVER_COPY_RESTORED = "SERVER_COPY_RESTORED"
    PURGED = "PURGED"
    EVENT_TYPES = STORED_FILE_EVENT_TYPES

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    stored_file = models.ForeignKey(StoredFile, on_delete=models.PROTECT, related_name="+")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    operation_id = IdentityIDField()
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=30)
    recorded_at = models.DateTimeField()
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    actor_roles_at_time = models.JSONField(default=list)
    archive_file_id = models.CharField(max_length=255, null=True)  # noqa: DJ001

    class Meta:
        db_table = "stored_file_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="storedfevent_org_id"),
            models.UniqueConstraint(
                fields=["organization", "operation_id"], name="storedfevent_org_operation"
            ),
            models.UniqueConstraint(fields=["stored_file", "sequence"], name="storedfevent_seq"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="storedfevent_sequence"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=STORED_FILE_EVENT_TYPES), name="storedfevent_type"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(event_type="ARCHIVED", archive_file_id__isnull=False)
                    | models.Q(
                        event_type__in=("SERVER_COPY_REMOVED", "SERVER_COPY_RESTORED", "PURGED"),
                        archive_file_id__isnull=True,
                    )
                ),
                name="storedfevent_archive_id",
            ),
        ]

    def __str__(self):
        return f"StoredFileEvent {self.event_type} {self.pk}"


def _one_owner(*columns):
    """Exactly one of ``columns`` is set."""
    return reduce(
        or_,
        (
            models.Q(**{f"{column}__isnull": column != owner for column in columns})
            for owner in columns
        ),
    )


class PhotoPurgeOutbox(Evidence):
    """Agency-only purge intent; the routing marker is delivered from a durable server spool.

    Its owner is exactly one of a deficiency photo, a property incident file and a maintenance
    file (PHO-7, PHO-10, PHO-11).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    # cya.module_links adds the foreign key of each owner.
    photo_id = IdentityIDField(null=True, unique=True)
    incident_file_id = IdentityIDField(null=True, unique=True)
    maintenance_file_id = IdentityIDField(null=True, unique=True)
    stored_file = models.OneToOneField(StoredFile, on_delete=models.PROTECT, related_name="+")
    operation_id = IdentityIDField()
    # Original human requester survives replay into a snapshot that predates the purge.
    request_actor_id = IdentityIDField()
    source_operation_id = IdentityIDField(null=True, blank=True, default=None)
    reason = models.CharField(max_length=MAX_TEXT)
    # Only worker.photo_purge_restore has no human user; request_actor_id preserves the requester.
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    service_identity = models.CharField(max_length=200, blank=True, default="")
    job_key = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "photo_purge_outbox"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="photopurgeout_org_id"),
            models.UniqueConstraint(
                fields=["organization", "operation_id"], name="photopurgeout_org_operation"
            ),
            models.UniqueConstraint(
                fields=["organization", "source_operation_id"],
                name="photopurgeout_org_source_operation",
            ),
            models.CheckConstraint(condition=non_blank("reason"), name="photopurgeout_reason"),
            models.CheckConstraint(
                condition=_one_owner("photo_id", "incident_file_id", "maintenance_file_id"),
                name="photopurgeout_one_owner",
            ),
        ]
