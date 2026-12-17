"""Routing purge markers also name property incident files (SPEC PHO-10, PHO-7; issue #617 B2).

- routing_photo_purge gains owner_kind (DEFICIENCY_PHOTO, the default for existing markers, or
  PROPERTY_INCIDENT_FILE) and file_kind (JPEG, the default, or PDF for an incident's document,
  whose archive object ends .pdf). photo_id keeps the owner row's id.
- cya_routing_photo_purge_bi from 0005 takes each owner's own audit action:
  DEFICIENCY_PHOTO_PURGE for a photo, PROPERTY_INCIDENT_FILE_PURGE for an incident file.
- cya_routing_photo_purge_archive_deletion_bi from 0005 likewise takes the operator deletion's
  action by owner: DEFICIENCY_PHOTO_ARCHIVE_DELETE or PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE.
- Reversing is refused while an incident file's marker exists (the guard is last, so it runs
  first).
"""

from django.db import migrations, models

OLD_TRIGGER = """CREATE TRIGGER `cya_routing_photo_purge_bi` BEFORE INSERT ON `routing_photo_purge`
                FOR EACH ROW BEGIN
                  IF NOT EXISTS (
                    SELECT 1 FROM `routing_audit_event` e
                    WHERE e.id=NEW.audit_event_id AND e.agency_id=NEW.agency_id
                      AND e.action='DEFICIENCY_PHOTO_PURGE'
                      AND e.target_type='stored_file' AND e.target_id=NEW.file_identifier
                      AND e.outcome='SUCCEEDED' AND e.actor_kind='AGENCY_USER'
                      AND e.actor_id IS NOT NULL
                      AND e.recorded_at=NEW.recorded_at
                  ) THEN
                    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo purge needs its routing audit event';
                  END IF;
                END"""
_OLD_ACTION = "AND e.action='DEFICIENCY_PHOTO_PURGE'"
if OLD_TRIGGER.count(_OLD_ACTION) != 1:
    raise RuntimeError("cya_routing_photo_purge_bi text changed")
NEW_TRIGGER = OLD_TRIGGER.replace(
    _OLD_ACTION,
    "AND ((NEW.owner_kind='DEFICIENCY_PHOTO' AND e.action='DEFICIENCY_PHOTO_PURGE')\n"
    "                        OR (NEW.owner_kind='PROPERTY_INCIDENT_FILE'"
    " AND e.action='PROPERTY_INCIDENT_FILE_PURGE'))",
)
DROP = "DROP TRIGGER IF EXISTS `cya_routing_photo_purge_bi`"

OLD_DELETION_TRIGGER = """CREATE TRIGGER `cya_routing_photo_purge_archive_deletion_bi`
                BEFORE INSERT ON `routing_photo_purge_archive_deletion` FOR EACH ROW BEGIN
                  IF NOT EXISTS (
                    SELECT 1 FROM `routing_photo_purge` p
                    JOIN `routing_audit_event` e ON e.id=NEW.audit_event_id
                    WHERE p.id=NEW.purge_id AND e.agency_id=p.agency_id
                      AND e.action='DEFICIENCY_PHOTO_ARCHIVE_DELETE'
                      AND e.target_type='stored_file' AND e.target_id=p.file_identifier
                      AND e.outcome='SUCCEEDED'
                      AND e.actor_kind='OPERATOR' AND e.recorded_at=NEW.recorded_at
                  ) THEN
                    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo archive deletion needs its routing audit event';
                  END IF;
                END"""
_OLD_DELETE_ACTION = "AND e.action='DEFICIENCY_PHOTO_ARCHIVE_DELETE'"
if OLD_DELETION_TRIGGER.count(_OLD_DELETE_ACTION) != 1:
    raise RuntimeError("cya_routing_photo_purge_archive_deletion_bi text changed")
NEW_DELETION_TRIGGER = OLD_DELETION_TRIGGER.replace(
    _OLD_DELETE_ACTION,
    "AND ((p.owner_kind='DEFICIENCY_PHOTO' AND e.action='DEFICIENCY_PHOTO_ARCHIVE_DELETE')\n"
    "                        OR (p.owner_kind='PROPERTY_INCIDENT_FILE'"
    " AND e.action='PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE'))",
)
DROP_DELETION = "DROP TRIGGER IF EXISTS `cya_routing_photo_purge_archive_deletion_bi`"


def refuse_reverse_with_incident_markers(apps, schema_editor):
    """The old marker has no owner; an incident file's marker would read as a photo's."""
    marker = apps.get_model("cya_routing", "RoutingPhotoPurge")
    if (
        marker.objects.using(schema_editor.connection.alias)
        .exclude(owner_kind="DEFICIENCY_PHOTO")
        .exists()
    ):
        raise RuntimeError(
            "cannot reverse routing purge owners while an incident file's purge marker exists"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0007_custom_role_view_as_marker")]

    operations = [
        migrations.AddField(
            model_name="routingphotopurge",
            name="file_kind",
            field=models.CharField(default="JPEG", max_length=10),
        ),
        migrations.AddField(
            model_name="routingphotopurge",
            name="owner_kind",
            field=models.CharField(default="DEFICIENCY_PHOTO", max_length=30),
        ),
        migrations.AddConstraint(
            model_name="routingphotopurge",
            constraint=models.CheckConstraint(
                condition=models.Q(owner_kind="DEFICIENCY_PHOTO", file_kind="JPEG")
                | models.Q(owner_kind="PROPERTY_INCIDENT_FILE", file_kind__in=("JPEG", "PDF")),
                name="routing_photopurge_owner_kind",
            ),
        ),
        migrations.RunSQL(sql=[DROP, NEW_TRIGGER], reverse_sql=[DROP, OLD_TRIGGER]),
        migrations.RunSQL(
            sql=[DROP_DELETION, NEW_DELETION_TRIGGER],
            reverse_sql=[DROP_DELETION, OLD_DELETION_TRIGGER],
        ),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_incident_markers),
    ]
