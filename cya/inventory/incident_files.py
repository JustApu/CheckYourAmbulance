"""Files on a property incident (SPEC PHO-10, §17.10; issue #617 part B).

**Kinds.** A photo is processed as a deficiency photo is (PHO-1, PHO-3, PHO-4): recognized by
content, scanned, re-encoded as a JPEG of at most 2048 px with no metadata. A document is a PDF,
recognized by content (``%PDF-``), at most 20 MB, scanned, and kept unaltered. Each file is one
``stored_file`` in the agency's file store (§17.10 FS-2), written by the view before its command
runs and removed by the view if the command refuses or replays.

**Seeing and adding.** PHO-10 shows an incident's files to those who may view the asset's
property record (``may_see``): ``property`` at the incident subject's home location, or the
recipient of the incident's assignment when it is linked to them. Anyone else who sees the
incident (its reporter after losing that access) sees no files. Adding needs an open incident
and the same audience. An incident holds at most ten files that are not removed, photos and
documents together.

**Removing** needs a reason, and the uploader or ``property`` at the subject's home location.
A removed file is no longer listed or served, and no longer counts toward the limit; its record
and its file stay with the incident's history. An Administrator purge of a removed file is
issue #617's next part.

**Retention.** The server keeps its copy while the incident is open and for 30 days after it is
resolved; the archive keeps a copy from upload (``incident_file_lifecycle``).

Each command runs under the agency row lock, then the incident's row lock; the database repeats
the rules (migration 0059).
"""

from django.db.models import Exists, OuterRef

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandRefused, Plan
from cya.deficiencies.models import StoredFile
from cya.inventory import property as assets
from cya.inventory.incidents import _incident, _run, _subject_home, is_own
from cya.inventory.models import (
    MAX_INCIDENT_REASON,
    PROPERTY_INCIDENT_MAX_FILES,
    PropertyIncident,
    PropertyIncidentFile,
    PropertyIncidentFileEvent,
)

ADD = "PROPERTY_INCIDENT_FILE_ADD"
REMOVE = "PROPERTY_INCIDENT_FILE_REMOVE"
COMMAND_TYPES = (ADD, REMOVE)
TARGET = "PROPERTY_INCIDENT_FILE"
KINDS = (StoredFile.JPEG, StoredFile.PDF)
MAX_FILE_BYTES = 20_000_000
MAX_EDGE = 2048


def _sha256(value, code):
    if not isinstance(value, str) or len(value) != 64 or value.strip("0123456789abcdef"):
        raise CommandRefused(code)
    return value


def _reason(value):
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise CommandRefused("REASON_REQUIRED")
    if len(text) > MAX_INCIDENT_REASON:
        raise CommandRefused("REASON_TOO_LONG")
    return text


def _dimensions(kind, width, height):
    if kind == StoredFile.PDF:
        if width is not None or height is not None:
            raise CommandRefused("INVALID_FILE")
        return
    for value in (width, height):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_EDGE:
            raise CommandRefused("INVALID_FILE")


def _removed():
    return PropertyIncidentFileEvent.objects.filter(file_id=OuterRef("pk"), event_type="REMOVE")


def current_files(row):
    """The incident's files that are not removed, in the order they were added."""
    return (
        PropertyIncidentFile.objects.filter(organization_id=row.organization_id, incident=row)
        .annotate(removed=Exists(_removed()))
        .filter(removed=False)
        .select_related("stored_file", "actor_user")
        .order_by("sequence")
    )


def removed_files(row):
    """The incident's removals, newest first, each with its file."""
    return (
        PropertyIncidentFileEvent.objects.filter(
            organization_id=row.organization_id, file__incident=row, event_type="REMOVE"
        )
        .select_related("file__stored_file", "file__actor_user", "actor_user")
        .order_by("-recorded_at", "-file__sequence")
    )


def is_removed(file_row):
    return PropertyIncidentFileEvent.objects.filter(file=file_row, event_type="REMOVE").exists()


def may_see(user, access, row):
    """Whether ``user`` may see the incident's files (PHO-10: those who may view the asset's
    property record): ``property`` at its subject's home location, or its assignment is theirs."""
    if access is not None and access.allows("property", _subject_home(row)):
        return True
    return is_own(user, row.assignment)


def may_remove(user, access, file_row, row):
    """The uploader, or ``property`` at the subject's home location (PHO-10)."""
    if file_row.actor_user_id == user.pk:
        return True
    return access is not None and access.allows("property", _subject_home(row))


def _require_see(actor, row):
    if is_own(actor.user, row.assignment):
        return
    assets._require(actor, "property", _subject_home(row))


def _require_remove(actor, file_row, row):
    if file_row.actor_user_id == actor.user.pk:
        return
    assets._require(actor, "property", _subject_home(row))


def _file(org_id, file_id, *, lock=False):
    rows = PropertyIncidentFile.objects.filter(organization_id=org_id, pk=file_id)
    row = (rows.select_for_update() if lock else rows).first()
    if row is None:
        raise CommandRefused("FILE_NOT_FOUND")
    return row


def add_file(
    *,
    incident_id,
    stored_file_id,
    kind,
    original_sha256,
    content_hash,
    size_bytes,
    width=None,
    height=None,
    **context,
):
    """Record a file already written to the agency's file store as ``stored_file_id`` (PHO-10).

    ``kind`` is JPEG (a processed photo, with its width and height) or PDF (a document, with
    neither). The view removes the file from the store if this refuses or replays.
    """
    canonical_id(incident_id)
    canonical_id(stored_file_id)
    org_id = context["organization_id"]
    file_id = new_id()
    request = {"incident_id": incident_id, "original_sha256": original_sha256}

    def build(actor):
        _sha256(original_sha256, "INVALID_FILE")
        _sha256(content_hash, "INVALID_FILE")
        if kind not in KINDS:
            raise CommandRefused("INVALID_FILE")
        if (
            isinstance(size_bytes, bool)
            or not isinstance(size_bytes, int)
            or not 1 <= size_bytes <= MAX_FILE_BYTES
        ):
            raise CommandRefused("INVALID_FILE")
        _dimensions(kind, width, height)
        row = _incident(org_id, incident_id)
        _require_see(actor, row)

        def apply(receipt, current):
            assets._lock(org_id)
            row = _incident(org_id, incident_id, lock=True)
            # The lock is taken after authorization; authorize again on the locked rows.
            _require_see(current, row)
            if row.status != "OPEN":
                raise CommandRefused("INCIDENT_RESOLVED")
            if current_files(row).count() >= PROPERTY_INCIDENT_MAX_FILES:
                raise CommandRefused("FILE_LIMIT_REACHED")
            sequence = (
                PropertyIncidentFile.objects.filter(incident=row)
                .order_by("-sequence")
                .values_list("sequence", flat=True)
                .first()
                or 0
            ) + 1
            roles = list(current.roles)
            StoredFile.objects.create(
                id=stored_file_id,
                organization_id=org_id,
                content_hash=content_hash,
                kind=kind,
                size_bytes=size_bytes,
                width=width,
                height=height,
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=current.user,
                actor_roles_at_time=roles,
            )
            PropertyIncidentFile.objects.create(
                id=file_id,
                organization_id=org_id,
                incident=row,
                stored_file_id=stored_file_id,
                command=receipt,
                operation_id=context["operation_id"],
                sequence=sequence,
                actor_user=current.user,
                actor_roles_at_time=roles,
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )

        # The database reads these: the file names its incident and itself.
        return Plan(
            response_body={
                "incident_id": incident_id,
                "file_id": file_id,
                "stored_file_id": stored_file_id,
                "kind": kind,
            },
            apply=apply,
            target_type=TARGET,
            target_id=file_id,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "incident_id": incident_id,
                    "stored_file_id": stored_file_id,
                    "kind": kind,
                },
            },
        )

    return _run(context, ADD, request, build)


def remove_file(*, file_id, reason, **context):
    """Remove an incident's file with a reason (PHO-10); its record and file stay in history."""
    canonical_id(file_id)
    org_id = context["organization_id"]
    request = {"file_id": file_id, "reason": reason}

    def build(actor):
        text = _reason(reason)
        file_row = _file(org_id, file_id)
        row = _incident(org_id, file_row.incident_id)
        _require_remove(actor, file_row, row)

        def apply(receipt, current):
            assets._lock(org_id)
            row = _incident(org_id, file_row.incident_id, lock=True)
            locked = _file(org_id, file_id, lock=True)
            _require_remove(current, locked, row)
            if is_removed(locked):
                raise CommandRefused("FILE_REMOVED")
            PropertyIncidentFileEvent.objects.create(
                organization_id=org_id,
                file=locked,
                command=receipt,
                operation_id=context["operation_id"],
                sequence=1,
                event_type="REMOVE",
                reason=text,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"incident_id": str(file_row.incident_id), "file_id": file_id},
            apply=apply,
            target_type=TARGET,
            target_id=file_id,
            new_snapshot={"schema_version": 1, "values": {"removed": True}},
        )

    return _run(context, REMOVE, request, build)


def lock_file_owner(organization_id, stored_file_id):
    """The archive job's owner lock for an incident's stored file (``stored_file_owners``):
    lock the incident, or return False when the file is not an incident's."""
    incident_id = (
        PropertyIncidentFile.objects.filter(
            organization_id=organization_id, stored_file_id=stored_file_id
        )
        .values_list("incident_id", flat=True)
        .first()
    )
    if incident_id is None:
        return False
    PropertyIncident.objects.select_for_update().filter(
        organization_id=organization_id, pk=incident_id
    ).first()
    return True
