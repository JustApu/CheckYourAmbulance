"""Server copies and purge replay of property incident files (SPEC PHO-10, §17.10; issue #617).

The server keeps an incident file's copy while the incident is open and for 30 days after it is
resolved. A resolved incident never reopens, so a removed copy is never restored to the server;
reads then come from the archive, which keeps a copy from upload. The jobs and the replay of a
purge after a restore are shared with other records' files (``cya.deficiencies.record_files``).
"""

from django.db.models import Q

from cya.deficiencies.record_files import SERVER_RETENTION, RecordFiles
from cya.inventory.models import (
    PropertyIncident,
    PropertyIncidentFile,
    PropertyIncidentFileEvent,
)


class IncidentFiles(RecordFiles):
    kind = "PROPERTY_INCIDENT_FILE"
    label = "incident file"
    outbox_field = "incident_file_id"
    owner_key = "incident_id"
    not_retained_code = "FILE_INCIDENT_NOT_RETAINED"
    restore_cursor_id = "00000000-0000-0000-0000-000000000617"

    def files(self):
        return PropertyIncidentFile.objects.all()

    def events(self):
        return PropertyIncidentFileEvent.objects.all()

    def owner_id(self, file_row):
        return str(file_row.incident_id)

    def lock_owner(self, organization_id, file_row):
        return (
            PropertyIncident.objects.select_for_update()
            .filter(organization_id=organization_id, pk=file_row.incident_id)
            .first()
        )

    def retained(self, owner, now):
        return owner.status == "OPEN" or (
            owner.resolved_at is not None and owner.resolved_at > now - SERVER_RETENTION
        )

    def retained_files(self, organization_id, now):
        kept = PropertyIncident.objects.filter(
            Q(status="OPEN") | Q(status="RESOLVED", resolved_at__gt=now - SERVER_RETENTION),
            organization_id=organization_id,
        )
        return self.files().filter(
            organization_id=organization_id, incident_id__in=kept.values("pk")
        )

    def expired_files(self, organization_id, now):
        past = PropertyIncident.objects.filter(
            organization_id=organization_id,
            status="RESOLVED",
            resolved_at__lte=now - SERVER_RETENTION,
        )
        return self.files().filter(
            organization_id=organization_id, incident_id__in=past.values("pk")
        )


FILES = IncidentFiles()
remove_expired_incident_copies = FILES.remove_expired_copies
restore_incident_copies = FILES.restore_copies
