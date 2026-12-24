"""Database rules of the shared stored-file tables, carried over from cya_deficiencies (issue #720).

Copied from a database built by the old chain, as issue #501 did (docs/modules.md). Two triggers
start in a form that names no module's table: a PURGED event and a purge outbox row are accepted
for a deficiency photo only. cya_module_links replaces them with the full text, so an install
without it refuses an incident file's purge. MariaDB would otherwise refuse every insert, because
it opens each table a condition names even when that part is not needed.
"""

from django.db import migrations

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "photo_purge_outbox",
        "cya_photopurge_fk_02",
        "ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `cya_photopurge_fk_02` FOREIGN KEY (`organization_id`,`stored_file_id`) REFERENCES `stored_file` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stored_file_event",
        "cya_storedfevent_fk_01",
        "ALTER TABLE `stored_file_event` ADD CONSTRAINT `cya_storedfevent_fk_01` FOREIGN KEY (`organization_id`,`stored_file_id`) REFERENCES `stored_file` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_actor_user_id_uuid",
        "`actor_user_id` is null or cast(`actor_user_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_command_id_uuid",
        "cast(`command_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_organization_id_uuid",
        "cast(`organization_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_photo_id_uuid",
        "cast(`photo_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_request_actor_id_uuid",
        "cast(`request_actor_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_source_operation_id_uuid",
        "`source_operation_id` is null or cast(`source_operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_outbox",
        "cya_photo_purge_outbox_stored_file_id_uuid",
        "cast(`stored_file_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file",
        "cya_stored_file_actor_user_id_uuid",
        "`actor_user_id` is null or cast(`actor_user_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file",
        "cya_stored_file_command_id_uuid",
        "cast(`command_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file",
        "cya_stored_file_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file",
        "cya_stored_file_organization_id_uuid",
        "cast(`organization_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file",
        "cya_stored_file_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "stored_file_event",
        "cya_stored_file_event_actor_user_id_uuid",
        "`actor_user_id` is null or cast(`actor_user_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file_event",
        "cya_stored_file_event_command_id_uuid",
        "cast(`command_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file_event",
        "cya_stored_file_event_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file_event",
        "cya_stored_file_event_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file_event",
        "cya_stored_file_event_organization_id_uuid",
        "cast(`organization_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stored_file_event",
        "cya_stored_file_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "stored_file_event",
        "cya_stored_file_event_stored_file_id_uuid",
        "cast(`stored_file_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# Django adds `>= 0` to a positive integer column. The old chain dropped it when a PDF's size became
# null (the storedfile_width and storedfile_height checks hold the range).
SIZE_COLUMNS = ("width", "height")

# trigger: statement, in the order MariaDB runs the triggers of one table and event
TRIGGERS = {
    "cya_photo_purge_outbox_bd": "CREATE TRIGGER `cya_photo_purge_outbox_bd` BEFORE DELETE ON `photo_purge_outbox` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_photo_purge_outbox_bi": """CREATE TRIGGER `cya_photo_purge_outbox_bi` BEFORE INSERT ON `photo_purge_outbox` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id
        AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
        AND NEW.photo_id IS NOT NULL AND r.command_type='DEFICIENCY_PHOTO_PURGE'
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
    "cya_photo_purge_outbox_bu": "CREATE TRIGGER `cya_photo_purge_outbox_bu` BEFORE UPDATE ON `photo_purge_outbox` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stored_file_bd": "CREATE TRIGGER `cya_stored_file_bd` BEFORE DELETE ON `stored_file` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stored_file_bi": """CREATE TRIGGER `cya_stored_file_bi` BEFORE INSERT ON `stored_file` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND ((r.command_type='DEFICIENCY_PHOTO_ADD' AND NEW.kind='JPEG') OR r.command_type='PROPERTY_INCIDENT_FILE_ADD'))
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stored file receipt attribution mismatch';
       END IF; END""",
    "cya_stored_file_bu": "CREATE TRIGGER `cya_stored_file_bu` BEFORE UPDATE ON `stored_file` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stored_file_event_bd": "CREATE TRIGGER `cya_stored_file_event_bd` BEFORE DELETE ON `stored_file_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stored_file_event_bi": """CREATE TRIGGER `cya_stored_file_event_bi` BEFORE INSERT ON `stored_file_event` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id AND
        (NEW.event_type<>'PURGED' OR r.command_type='DEFICIENCY_PHOTO_PURGE'))
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stored file event receipt attribution mismatch';
       END IF; END""",
    "cya_stored_file_event_bu": "CREATE TRIGGER `cya_stored_file_event_bu` BEFORE UPDATE ON `stored_file_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_stored_files's tables holds a row, as after issue #501."""
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_stored_files").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_stored_files while {model._meta.db_table} holds rows (issue #720); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0002_database_rules"),
        ("cya_stored_files", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in FOREIGN_KEYS],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"
                for table, name, _sql in reversed(FOREIGN_KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `stored_file` MODIFY `{name}` integer UNSIGNED NULL"
                for name in SIZE_COLUMNS
            ],
            reverse_sql=[
                f"ALTER TABLE `stored_file` MODIFY `{name}` integer UNSIGNED NULL "
                f"CHECK (`{name}` >= 0)"
                for name in SIZE_COLUMNS
            ],
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK ({condition})"
                for table, name, condition in CHECKS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`"
                for table, name, _condition in reversed(CHECKS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
