"""Install organization-pair fences and append-only guards for photo records (#343)."""

from django.db import migrations


def refuse_reverse_with_photo_rows(apps, schema_editor):
    """Protect photo evidence before non-transactional DDL is reversed."""
    app_config = apps.get_app_config("cya_deficiencies")
    for model_name in (
        "StoredFile",
        "DeficiencyPhoto",
        "DeficiencyPhotoEvent",
        "StoredFileEvent",
        "PhotoPurgeOutbox",
        "PhotoPurgeDelivery",
    ):
        model = app_config.get_model(model_name)
        if model.objects.using(schema_editor.connection.alias).exists():
            raise RuntimeError(
                f"cannot reverse photo storage while {model._meta.db_table} holds rows"
            )


FORWARD = [
    "ALTER TABLE `deficiency_photo` ADD CONSTRAINT `cya_photo_fk_01` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `deficiency_photo` ADD CONSTRAINT `cya_photo_fk_02` FOREIGN KEY (`organization_id`,`stored_file_id`) REFERENCES `stored_file` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `deficiency_photo_event` ADD CONSTRAINT `cya_photoevent_fk_01` FOREIGN KEY (`organization_id`,`photo_id`) REFERENCES `deficiency_photo` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `stored_file_event` ADD CONSTRAINT `cya_storedfevent_fk_01` FOREIGN KEY (`organization_id`,`stored_file_id`) REFERENCES `stored_file` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `cya_photopurge_fk_01` FOREIGN KEY (`organization_id`,`photo_id`) REFERENCES `deficiency_photo` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `cya_photopurge_fk_02` FOREIGN KEY (`organization_id`,`stored_file_id`) REFERENCES `stored_file` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    "ALTER TABLE `photo_purge_delivery` ADD CONSTRAINT `cya_photopurgedel_fk_01` FOREIGN KEY (`organization_id`,`outbox_id`) REFERENCES `photo_purge_outbox` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    """CREATE TRIGGER `cya_stored_file_bi` BEFORE INSERT ON `stored_file` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND r.command_type='DEFICIENCY_PHOTO_ADD')
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stored file receipt attribution mismatch';
       END IF; END""",
    """CREATE TRIGGER `cya_deficiency_photo_bi` BEFORE INSERT ON `deficiency_photo` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
        AND r.command_type='DEFICIENCY_PHOTO_ADD')
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo receipt attribution mismatch';
       END IF; END""",
    """CREATE TRIGGER `cya_deficiency_photo_event_bi` BEFORE INSERT ON `deficiency_photo_event` FOR EACH ROW BEGIN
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
       END IF; END""",
    """CREATE TRIGGER `cya_photo_purge_outbox_bi` BEFORE INSERT ON `photo_purge_outbox` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id
        AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
        AND r.command_type='DEFICIENCY_PHOTO_PURGE'
        AND ((r.actor_user_id IS NOT NULL AND NEW.actor_user_id=r.actor_user_id
              AND r.service_identity IS NULL AND r.job_key IS NULL
              AND NEW.service_identity='' AND NEW.job_key=''
              AND NEW.request_actor_id=r.actor_user_id AND NEW.source_operation_id IS NULL)
             OR (r.actor_user_id IS NULL AND NEW.actor_user_id IS NULL
                 AND r.service_identity='worker.photo_purge_restore'
                 AND r.service_identity <=> NEW.service_identity
                 AND r.job_key <=> NEW.job_key
                 AND NEW.source_operation_id IS NOT NULL)))
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo purge receipt attribution mismatch';
       END IF; END""",
    """CREATE TRIGGER `cya_stored_file_event_bi` BEFORE INSERT ON `stored_file_event` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id AND
        (NEW.event_type<>'PURGED' OR r.command_type='DEFICIENCY_PHOTO_PURGE'))
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stored file event receipt attribution mismatch';
       END IF; END""",
    """CREATE TRIGGER `cya_photo_purge_delivery_bi` BEFORE INSERT ON `photo_purge_delivery` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND r.command_type='DEFICIENCY_PHOTO_PURGE')
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo purge delivery receipt attribution mismatch';
       END IF; END""",
    "CREATE TRIGGER `cya_stored_file_bu` BEFORE UPDATE ON `stored_file` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_stored_file_bd` BEFORE DELETE ON `stored_file` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_deficiency_photo_bu` BEFORE UPDATE ON `deficiency_photo` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_deficiency_photo_bd` BEFORE DELETE ON `deficiency_photo` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_deficiency_photo_event_bu` BEFORE UPDATE ON `deficiency_photo_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_deficiency_photo_event_bd` BEFORE DELETE ON `deficiency_photo_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_stored_file_event_bu` BEFORE UPDATE ON `stored_file_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_stored_file_event_bd` BEFORE DELETE ON `stored_file_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_photo_purge_outbox_bu` BEFORE UPDATE ON `photo_purge_outbox` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_photo_purge_outbox_bd` BEFORE DELETE ON `photo_purge_outbox` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_photo_purge_delivery_bu` BEFORE UPDATE ON `photo_purge_delivery` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_photo_purge_delivery_bd` BEFORE DELETE ON `photo_purge_delivery` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
]

REVERSE = [
    "DROP TRIGGER IF EXISTS `cya_photo_purge_delivery_bi`",
    "DROP TRIGGER IF EXISTS `cya_stored_file_event_bi`",
    "DROP TRIGGER IF EXISTS `cya_photo_purge_outbox_bi`",
    "DROP TRIGGER IF EXISTS `cya_deficiency_photo_event_bi`",
    "DROP TRIGGER IF EXISTS `cya_deficiency_photo_bi`",
    "DROP TRIGGER IF EXISTS `cya_stored_file_bi`",
    "DROP TRIGGER IF EXISTS `cya_photo_purge_delivery_bd`",
    "DROP TRIGGER IF EXISTS `cya_photo_purge_delivery_bu`",
    "DROP TRIGGER IF EXISTS `cya_photo_purge_outbox_bd`",
    "DROP TRIGGER IF EXISTS `cya_photo_purge_outbox_bu`",
    "DROP TRIGGER IF EXISTS `cya_stored_file_event_bd`",
    "DROP TRIGGER IF EXISTS `cya_stored_file_event_bu`",
    "DROP TRIGGER IF EXISTS `cya_deficiency_photo_event_bd`",
    "DROP TRIGGER IF EXISTS `cya_deficiency_photo_event_bu`",
    "DROP TRIGGER IF EXISTS `cya_deficiency_photo_bd`",
    "DROP TRIGGER IF EXISTS `cya_deficiency_photo_bu`",
    "DROP TRIGGER IF EXISTS `cya_stored_file_bd`",
    "DROP TRIGGER IF EXISTS `cya_stored_file_bu`",
    "ALTER TABLE `photo_purge_delivery` DROP FOREIGN KEY `cya_photopurgedel_fk_01`",
    "ALTER TABLE `photo_purge_outbox` DROP FOREIGN KEY `cya_photopurge_fk_02`",
    "ALTER TABLE `photo_purge_outbox` DROP FOREIGN KEY `cya_photopurge_fk_01`",
    "ALTER TABLE `stored_file_event` DROP FOREIGN KEY `cya_storedfevent_fk_01`",
    "ALTER TABLE `deficiency_photo_event` DROP FOREIGN KEY `cya_photoevent_fk_01`",
    "ALTER TABLE `deficiency_photo` DROP FOREIGN KEY `cya_photo_fk_02`",
    "ALTER TABLE `deficiency_photo` DROP FOREIGN KEY `cya_photo_fk_01`",
]


class Migration(migrations.Migration):
    dependencies = [("cya_deficiencies", "0005_photo_storage")]

    operations = [
        migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_photo_rows),
    ]
