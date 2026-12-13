"""Allow a restore purge replay to record the removal that its snapshot predates (#343)."""

from django.db import migrations

FORWARD_TRIGGER = """CREATE TRIGGER `cya_deficiency_photo_event_bi` BEFORE INSERT ON `deficiency_photo_event` FOR EACH ROW BEGIN
   IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
    AND r.organization_id=NEW.organization_id
    AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
    AND ((NEW.actor_user_id IS NOT NULL AND NEW.service_identity='' AND NEW.job_key=''
          AND r.actor_user_id=NEW.actor_user_id AND r.service_identity IS NULL AND r.job_key IS NULL
          AND ((NEW.event_type='REMOVE' AND r.command_type='DEFICIENCY_PHOTO_REMOVE') OR
               (NEW.event_type='PURGE' AND r.command_type='DEFICIENCY_PHOTO_PURGE')))
         OR (NEW.actor_user_id IS NULL
             AND NEW.service_identity='worker.photo_purge_restore' AND NEW.job_key IS NOT NULL
             AND r.actor_user_id IS NULL AND r.service_identity <=> NEW.service_identity
             AND r.job_key <=> NEW.job_key
             AND ((NEW.event_type='REMOVE' AND r.command_type='DEFICIENCY_PHOTO_REMOVE') OR
                  (NEW.event_type='PURGE' AND r.command_type='DEFICIENCY_PHOTO_PURGE')))))
   THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo event receipt attribution mismatch';
   END IF; END"""

REVERSE_TRIGGER = """CREATE TRIGGER `cya_deficiency_photo_event_bi` BEFORE INSERT ON `deficiency_photo_event` FOR EACH ROW BEGIN
   IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
    AND r.organization_id=NEW.organization_id
    AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
    AND ((NEW.actor_user_id IS NOT NULL AND NEW.service_identity='' AND NEW.job_key=''
          AND r.actor_user_id=NEW.actor_user_id AND r.service_identity IS NULL AND r.job_key IS NULL
          AND ((NEW.event_type='REMOVE' AND r.command_type='DEFICIENCY_PHOTO_REMOVE') OR
               (NEW.event_type='PURGE' AND r.command_type='DEFICIENCY_PHOTO_PURGE')))
         OR (NEW.actor_user_id IS NULL AND NEW.event_type='PURGE'
             AND NEW.service_identity='worker.photo_purge_restore' AND NEW.job_key IS NOT NULL
             AND r.actor_user_id IS NULL AND r.service_identity <=> NEW.service_identity
             AND r.job_key <=> NEW.job_key AND r.command_type='DEFICIENCY_PHOTO_PURGE')))
   THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo event receipt attribution mismatch';
   END IF; END"""


class Migration(migrations.Migration):
    dependencies = [("cya_deficiencies", "0008_photo_audit_targets")]

    operations = [
        migrations.RunSQL(
            sql=["DROP TRIGGER `cya_deficiency_photo_event_bi`", FORWARD_TRIGGER],
            reverse_sql=["DROP TRIGGER `cya_deficiency_photo_event_bi`", REVERSE_TRIGGER],
        ),
    ]
