"""Tenant-pair references and immutable location history (MariaDB 11.8)."""

from django.db import migrations

SQL = [
    (
        "ALTER TABLE `storage_location` ADD CONSTRAINT `cya_storage_loc_uuid` CHECK "
        "(cast(`id` as char charset binary) regexp "
        "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')"
    ),
    (
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_uuid` CHECK "
        "(cast(`id` as char charset binary) regexp "
        "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')"
    ),
    (
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_parent_uuid` "
        "CHECK (`parent_id_at_time` IS NULL OR cast(`parent_id_at_time` as char charset binary) "
        "regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')"
    ),
    (
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    (
        "ALTER TABLE `storage_location` ADD CONSTRAINT `cya_storage_loc_parent_org_fk` "
        "FOREIGN KEY (organization_id,parent_id) REFERENCES `storage_location` "
        "(organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT"
    ),
    (
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_location_org_fk` "
        "FOREIGN KEY (organization_id,location_id) REFERENCES `storage_location` "
        "(organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT"
    ),
    (
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_parent_org_fk` "
        "FOREIGN KEY (organization_id,parent_id_at_time) REFERENCES `storage_location` "
        "(organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT"
    ),
    (
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_actor_org_fk` "
        "FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT"
    ),
    (
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_command_org_fk` "
        "FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` "
        "(organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT"
    ),
    r"""CREATE TRIGGER `cya_storage_evt_insert` BEFORE INSERT ON `storage_location_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (
  (NEW.event_type='CREATED' AND r.command_type='STORAGE_LOCATION_CREATE') OR
  (NEW.event_type='RENAMED' AND r.command_type='STORAGE_LOCATION_RENAME') OR
  (NEW.event_type='MOVED' AND r.command_type='STORAGE_LOCATION_MOVE') OR
  (NEW.event_type='RETIRED' AND r.command_type='STORAGE_LOCATION_RETIRE') OR
  (NEW.event_type='RESTORED' AND r.command_type='STORAGE_LOCATION_RESTORE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'storage location event receipt attribution mismatch'; END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM storage_location_event e
 WHERE e.location_id=NEW.location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'storage location event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM storage_location l WHERE l.organization_id=NEW.organization_id
 AND l.id=NEW.location_id AND l.name=NEW.name AND l.parent_id <=> NEW.parent_id_at_time
 AND l.kind=NEW.kind AND l.state=NEW.state)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'storage location event snapshot mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_storage_evt_update` BEFORE UPDATE ON `storage_location_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_storage_evt_delete` BEFORE DELETE ON `storage_location_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
]


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while either Inventory location table holds rows."""
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_inventory").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_inventory while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0001_initial")]
    operations = [migrations.RunSQL(sql, reverse_sql=migrations.RunSQL.noop) for sql in SQL] + [
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows)
    ]
