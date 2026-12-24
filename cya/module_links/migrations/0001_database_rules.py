"""The links between Inventory, Ambulance checks and the shared stored files (issue #720).

The foreign keys from one module's table to the other's, and the full text of the four triggers
that read another module's table. The owning apps install a narrower form that refuses the
cross-module case, so each module's tables can be built without the other's. Every key and
statement is copied from a database built by the old chains.
"""

from django.db import migrations, router

from cya.core.role_widening import replace_trigger

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_item_org_fk",
        "ALTER TABLE `inspection_item_catalog_map` ADD CONSTRAINT `cya_item_catalog_map_item_org_fk` FOREIGN KEY (`organization_id`,`inspection_item_id`) REFERENCES `item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inspection_item_catalog_map",
        "inspection_item_catal_inspection_item_id_716a4b70_fk_item_id",
        "ALTER TABLE `inspection_item_catalog_map` ADD CONSTRAINT `inspection_item_catal_inspection_item_id_716a4b70_fk_item_id` FOREIGN KEY (`inspection_item_id`) REFERENCES `item` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return",
        "cya_inv_return_vehicle_org_fk",
        "ALTER TABLE `inventory_return` ADD CONSTRAINT `cya_inv_return_vehicle_org_fk` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return",
        "inventory_return_vehicle_id_ca2d2505_fk_vehicle_id",
        "ALTER TABLE `inventory_return` ADD CONSTRAINT `inventory_return_vehicle_id_ca2d2505_fk_vehicle_id` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicle` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal",
        "cya_inv_withdrawal_deficiency_org_fk",
        "ALTER TABLE `inventory_withdrawal` ADD CONSTRAINT `cya_inv_withdrawal_deficiency_org_fk` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal",
        "cya_inv_withdrawal_vehicle_org_fk",
        "ALTER TABLE `inventory_withdrawal` ADD CONSTRAINT `cya_inv_withdrawal_vehicle_org_fk` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal",
        "inventory_withdrawal_deficiency_id_9e621e7d_fk_deficiency_id",
        "ALTER TABLE `inventory_withdrawal` ADD CONSTRAINT `inventory_withdrawal_deficiency_id_9e621e7d_fk_deficiency_id` FOREIGN KEY (`deficiency_id`) REFERENCES `deficiency` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal",
        "inventory_withdrawal_vehicle_id_dd4c172c_fk_vehicle_id",
        "ALTER TABLE `inventory_withdrawal` ADD CONSTRAINT `inventory_withdrawal_vehicle_id_dd4c172c_fk_vehicle_id` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicle` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "photo_purge_outbox",
        "cya_photopurge_fk_01",
        "ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `cya_photopurge_fk_01` FOREIGN KEY (`organization_id`,`photo_id`) REFERENCES `deficiency_photo` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "photo_purge_outbox",
        "cya_photopurge_fk_03",
        "ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `cya_photopurge_fk_03` FOREIGN KEY (`organization_id`,`incident_file_id`) REFERENCES `property_incident_file` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "photo_purge_outbox",
        "photo_purge_outbox_incident_file_id_e4f2c96e_fk_property_",
        "ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `photo_purge_outbox_incident_file_id_e4f2c96e_fk_property_` FOREIGN KEY (`incident_file_id`) REFERENCES `property_incident_file` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "photo_purge_outbox",
        "photo_purge_outbox_photo_id_7ab7f750_fk_deficiency_photo_id",
        "ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `photo_purge_outbox_photo_id_7ab7f750_fk_deficiency_photo_id` FOREIGN KEY (`photo_id`) REFERENCES `deficiency_photo` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment",
        "cya_property_assignment_vehicle_org_fk",
        "ALTER TABLE `property_assignment` ADD CONSTRAINT `cya_property_assignment_vehicle_org_fk` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment",
        "property_assignment_vehicle_id_76511e08_fk_vehicle_id",
        "ALTER TABLE `property_assignment` ADD CONSTRAINT `property_assignment_vehicle_id_76511e08_fk_vehicle_id` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicle` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "cya_prop_audit_veh_fk",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `cya_prop_audit_veh_fk` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "property_audit_vehicle_id_7bb1fdba_fk_vehicle_id",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `property_audit_vehicle_id_7bb1fdba_fk_vehicle_id` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicle` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_veh_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_veh_fk` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "property_audit_expected_vehicle_id_a35ee13f_fk_vehicle_id",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `property_audit_expected_vehicle_id_a35ee13f_fk_vehicle_id` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicle` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_veh_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_veh_fk` FOREIGN KEY (`organization_id`,`found_vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "property_audit_finding_found_vehicle_id_c1ae4881_fk_vehicle_id",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `property_audit_finding_found_vehicle_id_c1ae4881_fk_vehicle_id` FOREIGN KEY (`found_vehicle_id`) REFERENCES `vehicle` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule",
        "cya_prop_audit_sched_veh_fk",
        "ALTER TABLE `property_audit_schedule` ADD CONSTRAINT `cya_prop_audit_sched_veh_fk` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule",
        "property_audit_schedule_vehicle_id_bd7a3dd5_fk_vehicle_id",
        "ALTER TABLE `property_audit_schedule` ADD CONSTRAINT `property_audit_schedule_vehicle_id_bd7a3dd5_fk_vehicle_id` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicle` (`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# The owning app's form of each trigger, and the full one that replaces it.
NARROW = {
    "cya_inv_withdrawal_bi": """CREATE TRIGGER `cya_inv_withdrawal_bi` BEFORE INSERT ON `inventory_withdrawal`
FOR EACH ROW BEGIN
IF NEW.status <> 'DRAFT' OR NEW.revision <> 1 OR NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal starts as a draft'; END IF;
IF NEW.deficiency_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a linked withdrawal goes to the vehicle of its problem';
END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_CREATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=NEW.id
 AND r.actor_user_id=NEW.created_by_id AND r.recorded_at=NEW.created_at
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new withdrawal needs its create command'; END IF;
END""",
    "cya_inv_withdrawal_bu": """CREATE TRIGGER `cya_inv_withdrawal_bu` BEFORE UPDATE ON `inventory_withdrawal`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_UPDATE','INVENTORY_WITHDRAWAL_DISCARD','INVENTORY_WITHDRAWAL_POST')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal changes only by its command'; END IF;
IF OLD.status <> 'DRAFT'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded withdrawal never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal revision mismatch'; END IF;
IF NOT (NEW.deficiency_id <=> OLD.deficiency_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal problem link never changes';
END IF;
IF NEW.deficiency_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a linked withdrawal goes to the vehicle of its problem';
END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.destination <=> OLD.destination)
 OR NOT (NEW.custom_destination_id <=> OLD.custom_destination_id)
 OR NOT (NEW.vehicle_id <=> OLD.vehicle_id)
 OR NOT (BINARY NEW.destination_text <=> BINARY OLD.destination_text)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NEW.status = 'POSTED' AND (
 NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.id
  AND x.removed IS NULL)
 OR (NEW.posted_transaction_id IS NULL AND EXISTS (SELECT 1 FROM inventory_withdrawal_pick k
  JOIN inventory_withdrawal_line x ON x.id=k.line_id WHERE x.withdrawal_id=NEW.id
  AND k.removed > 0))
 OR (NEW.posted_transaction_id IS NOT NULL AND (NOT EXISTS (SELECT 1 FROM ledger_transaction t
   JOIN command_receipt c ON c.id=t.command_id
   WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
   AND t.transaction_type='WITHDRAWAL' AND t.destination=NEW.destination
   AND t.recorded_at=NEW.posted_at AND c.command_type='INVENTORY_WITHDRAWAL_POST'
   AND t.line_count=(SELECT COUNT(*) FROM inventory_withdrawal_pick k
    JOIN inventory_withdrawal_line x ON x.id=k.line_id WHERE x.withdrawal_id=NEW.id
    AND k.removed > 0))
  OR EXISTS (SELECT 1 FROM inventory_withdrawal_pick k
   JOIN inventory_withdrawal_line x ON x.id=k.line_id WHERE x.withdrawal_id=NEW.id
   AND k.removed > 0 AND NOT EXISTS (SELECT 1 FROM ledger_line g
    WHERE g.ledger_transaction_id=NEW.posted_transaction_id AND g.balance_id=k.balance_id
    AND g.base_quantity = -k.removed)))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted withdrawal records its posting';
END IF;
END""",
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
    "cya_stored_file_event_bi": """CREATE TRIGGER `cya_stored_file_event_bi` BEFORE INSERT ON `stored_file_event` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id AND
        (NEW.event_type<>'PURGED' OR r.command_type='DEFICIENCY_PHOTO_PURGE'))
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stored file event receipt attribution mismatch';
       END IF; END""",
}
FULL = {
    "cya_inv_withdrawal_bi": """CREATE TRIGGER `cya_inv_withdrawal_bi` BEFORE INSERT ON `inventory_withdrawal`
FOR EACH ROW BEGIN
IF NEW.status <> 'DRAFT' OR NEW.revision <> 1 OR NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal starts as a draft'; END IF;
IF NEW.deficiency_id IS NOT NULL AND (NEW.destination <> 'AMBULANCE'
 OR NOT EXISTS (SELECT 1 FROM deficiency d WHERE d.id=NEW.deficiency_id
  AND d.organization_id=NEW.organization_id AND d.vehicle_id <=> NEW.vehicle_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a linked withdrawal goes to the vehicle of its problem';
END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_CREATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=NEW.id
 AND r.actor_user_id=NEW.created_by_id AND r.recorded_at=NEW.created_at
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new withdrawal needs its create command'; END IF;
END""",
    "cya_inv_withdrawal_bu": """CREATE TRIGGER `cya_inv_withdrawal_bu` BEFORE UPDATE ON `inventory_withdrawal`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_UPDATE','INVENTORY_WITHDRAWAL_DISCARD','INVENTORY_WITHDRAWAL_POST')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal changes only by its command'; END IF;
IF OLD.status <> 'DRAFT'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded withdrawal never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal revision mismatch'; END IF;
IF NOT (NEW.deficiency_id <=> OLD.deficiency_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal problem link never changes';
END IF;
IF NEW.deficiency_id IS NOT NULL AND (NEW.destination <> 'AMBULANCE'
 OR NOT EXISTS (SELECT 1 FROM deficiency d WHERE d.id=NEW.deficiency_id
  AND d.organization_id=NEW.organization_id AND d.vehicle_id <=> NEW.vehicle_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a linked withdrawal goes to the vehicle of its problem';
END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.destination <=> OLD.destination)
 OR NOT (NEW.custom_destination_id <=> OLD.custom_destination_id)
 OR NOT (NEW.vehicle_id <=> OLD.vehicle_id)
 OR NOT (BINARY NEW.destination_text <=> BINARY OLD.destination_text)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NEW.status = 'POSTED' AND (
 NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.id
  AND x.removed IS NULL)
 OR (NEW.posted_transaction_id IS NULL AND EXISTS (SELECT 1 FROM inventory_withdrawal_pick k
  JOIN inventory_withdrawal_line x ON x.id=k.line_id WHERE x.withdrawal_id=NEW.id
  AND k.removed > 0))
 OR (NEW.posted_transaction_id IS NOT NULL AND (NOT EXISTS (SELECT 1 FROM ledger_transaction t
   JOIN command_receipt c ON c.id=t.command_id
   WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
   AND t.transaction_type='WITHDRAWAL' AND t.destination=NEW.destination
   AND t.recorded_at=NEW.posted_at AND c.command_type='INVENTORY_WITHDRAWAL_POST'
   AND t.line_count=(SELECT COUNT(*) FROM inventory_withdrawal_pick k
    JOIN inventory_withdrawal_line x ON x.id=k.line_id WHERE x.withdrawal_id=NEW.id
    AND k.removed > 0))
  OR EXISTS (SELECT 1 FROM inventory_withdrawal_pick k
   JOIN inventory_withdrawal_line x ON x.id=k.line_id WHERE x.withdrawal_id=NEW.id
   AND k.removed > 0 AND NOT EXISTS (SELECT 1 FROM ledger_line g
    WHERE g.ledger_transaction_id=NEW.posted_transaction_id AND g.balance_id=k.balance_id
    AND g.base_quantity = -k.removed)))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted withdrawal records its posting';
END IF;
END""",
    "cya_photo_purge_outbox_bi": """CREATE TRIGGER `cya_photo_purge_outbox_bi` BEFORE INSERT ON `photo_purge_outbox` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id
        AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
        AND ((NEW.photo_id IS NOT NULL AND r.command_type='DEFICIENCY_PHOTO_PURGE')
         OR (NEW.incident_file_id IS NOT NULL AND r.command_type='PROPERTY_INCIDENT_FILE_PURGE'
             AND EXISTS (SELECT 1 FROM `property_incident_file` f WHERE f.id=NEW.incident_file_id AND f.organization_id=NEW.organization_id AND f.stored_file_id=NEW.stored_file_id)))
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
    "cya_stored_file_event_bi": """CREATE TRIGGER `cya_stored_file_event_bi` BEFORE INSERT ON `stored_file_event` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id AND
        (NEW.event_type<>'PURGED' OR r.command_type='DEFICIENCY_PHOTO_PURGE'
         OR (r.command_type='PROPERTY_INCIDENT_FILE_PURGE' AND EXISTS (SELECT 1 FROM `property_incident_file` f WHERE f.stored_file_id=NEW.stored_file_id AND f.organization_id=NEW.organization_id))))
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stored file event receipt attribution mismatch';
       END IF; END""",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to drop the links while a table that holds one has rows, as after issue #501."""
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        for table in sorted({table for table, _name, _sql in FOREIGN_KEYS}):
            cursor.execute(f"SELECT EXISTS (SELECT 1 FROM `{table}`)")
            if cursor.fetchone()[0]:
                raise RuntimeError(
                    f"cannot reverse cya_module_links while {table} holds rows (issue #720); "
                    "restore a backup or rebuild the database instead"
                )


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_deficiencies", "0002_database_rules_reset"),
        ("cya_inventory", "0002_database_rules_reset"),
        ("cya_stored_files", "0002_database_rules"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in FOREIGN_KEYS],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"
                for table, name, _sql in reversed(FOREIGN_KEYS)
            ],
        ),
        *(replace_trigger(name, NARROW[name], FULL[name]) for name in FULL),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
