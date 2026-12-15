"""Add storage locations to tenant-scoped audit targets (issue #578)."""

from django.db import migrations

AUDIT_TARGET_CHECK = (
    "`target_type` is null and `target_id` is null or `target_type` is not null and `target_id` is not null and "
    "cast(`target_type` as char charset binary) regexp '^[A-Z][A-Z0-9_]*$' and "
    "!(cast(`target_type` as char charset binary) regexp '[^A-Z0-9_]') and "
    "cast(`target_type` as char charset binary) in "
    "('USER','ORGANIZATION','COMMAND_RECEIPT','DEFICIENCY','DEFICIENCY_PHOTO','STORED_FILE','STORAGE_LOCATION') and "
    "cast(`target_id` as char charset binary) regexp "
    "'^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'"
)

CREATE_AUDIT_TARGET_GUARD = r"""CREATE TRIGGER cya_audit_attribution_bi BEFORE INSERT ON audit_event
FOR EACH ROW BEGIN
IF NEW.command_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id = NEW.command_id AND
 (NOT (r.actor_user_id <=> NEW.actor_user_id) OR
  NOT (BINARY r.service_identity <=> BINARY NEW.service_identity) OR
  NOT (BINARY r.job_key <=> BINARY NEW.job_key) OR
  NOT (r.correlation_id <=> NEW.correlation_id) OR
  NOT (
    BINARY r.command_type = BINARY NEW.action OR (
      BINARY NEW.action IN (
        'ROSTER_CONFLICT_DETECTED',
        'ROSTER_CONFLICT_NOTIFICATION_DELIVERED',
        'ROSTER_CONFLICT_NOTIFICATION_FAILED'
      ) AND BINARY r.command_type = 'RECORD_SESSION_ROSTER_CORRECTION'
    )
  ))) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit attribution mismatch';
END IF;
IF (NEW.target_type = 'USER' AND NOT EXISTS (
 SELECT 1 FROM `user` u WHERE u.id=NEW.target_id AND u.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'ORGANIZATION' AND NEW.target_id <> NEW.organization_id)
 OR (NEW.target_type = 'COMMAND_RECEIPT' AND NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.target_id AND r.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'DEFICIENCY' AND NOT EXISTS (
 SELECT 1 FROM deficiency d WHERE d.id=NEW.target_id AND d.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'DEFICIENCY_PHOTO' AND NOT EXISTS (
 SELECT 1 FROM deficiency_photo p WHERE p.id=NEW.target_id AND p.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'STORED_FILE' AND NOT EXISTS (
 SELECT 1 FROM stored_file s WHERE s.id=NEW.target_id AND s.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'STORAGE_LOCATION' AND NOT EXISTS (
 SELECT 1 FROM storage_location l WHERE l.id=NEW.target_id AND l.organization_id=NEW.organization_id)) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit target scope mismatch';
END IF; END"""

CREATE_PHOTO_AUDIT_TARGET_GUARD = r"""CREATE TRIGGER cya_audit_attribution_bi BEFORE INSERT ON audit_event
FOR EACH ROW BEGIN
IF NEW.command_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id = NEW.command_id AND
 (NOT (r.actor_user_id <=> NEW.actor_user_id) OR
  NOT (BINARY r.service_identity <=> BINARY NEW.service_identity) OR
  NOT (BINARY r.job_key <=> BINARY NEW.job_key) OR
  NOT (r.correlation_id <=> NEW.correlation_id) OR
  NOT (
    BINARY r.command_type = BINARY NEW.action OR (
      BINARY NEW.action IN (
        'ROSTER_CONFLICT_DETECTED',
        'ROSTER_CONFLICT_NOTIFICATION_DELIVERED',
        'ROSTER_CONFLICT_NOTIFICATION_FAILED'
      ) AND BINARY r.command_type = 'RECORD_SESSION_ROSTER_CORRECTION'
    )
  ))) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit attribution mismatch';
END IF;
IF (NEW.target_type = 'USER' AND NOT EXISTS (
 SELECT 1 FROM `user` u WHERE u.id=NEW.target_id AND u.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'ORGANIZATION' AND NEW.target_id <> NEW.organization_id)
 OR (NEW.target_type = 'COMMAND_RECEIPT' AND NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.target_id AND r.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'DEFICIENCY' AND NOT EXISTS (
 SELECT 1 FROM deficiency d WHERE d.id=NEW.target_id AND d.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'DEFICIENCY_PHOTO' AND NOT EXISTS (
 SELECT 1 FROM deficiency_photo p WHERE p.id=NEW.target_id AND p.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'STORED_FILE' AND NOT EXISTS (
 SELECT 1 FROM stored_file s WHERE s.id=NEW.target_id AND s.organization_id=NEW.organization_id)) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit target scope mismatch';
END IF; END"""


def refuse_reverse_with_storage_location_audit_targets(apps, schema_editor):
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if (
        audit_event.objects.using(schema_editor.connection.alias)
        .filter(target_type="STORAGE_LOCATION")
        .exists()
    ):
        raise RuntimeError(
            "cannot remove STORAGE_LOCATION audit target while audit events refer to it"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_inventory", "0002_database_rules"),
        ("cya_deficiencies", "0008_photo_audit_targets"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
                f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
                "DROP TRIGGER `cya_audit_attribution_bi`",
                CREATE_AUDIT_TARGET_GUARD,
            ],
            reverse_sql=[
                "DROP TRIGGER `cya_audit_attribution_bi`",
                CREATE_PHOTO_AUDIT_TARGET_GUARD,
                "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
                "ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ("
                "`target_type` is null and `target_id` is null or `target_type` is not null and `target_id` is not null and "
                "cast(`target_type` as char charset binary) regexp '^[A-Z][A-Z0-9_]*$' and "
                "!(cast(`target_type` as char charset binary) regexp '[^A-Z0-9_]') and "
                "cast(`target_type` as char charset binary) in "
                "('USER','ORGANIZATION','COMMAND_RECEIPT','DEFICIENCY','DEFICIENCY_PHOTO','STORED_FILE') and "
                "cast(`target_id` as char charset binary) regexp "
                "'^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$')",
            ],
        ),
        migrations.RunPython(
            migrations.RunPython.noop, refuse_reverse_with_storage_location_audit_targets
        ),
    ]
