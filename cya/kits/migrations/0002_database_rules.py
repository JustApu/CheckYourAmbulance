"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: organization-pair foreign keys, CHECK constraints, and triggers. They were
copied from a database migrated through the old chain, and a database built from the new migrations
was compared with it (the PR for #501 records the comparison). The SPEC and design notes cited in
the old migrations still describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "checklist_kit_placement",
        "cya_checklist_kit_placement_checklist_version_id_org_fk",
        "ALTER TABLE `checklist_kit_placement` ADD CONSTRAINT `cya_checklist_kit_placement_checklist_version_id_org_fk` FOREIGN KEY (organization_id,checklist_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_kit_placement",
        "cya_checklist_kit_placement_definition_id_org_fk",
        "ALTER TABLE `checklist_kit_placement` ADD CONSTRAINT `cya_checklist_kit_placement_definition_id_org_fk` FOREIGN KEY (organization_id,definition_id) REFERENCES `kit_definition` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_assignment_event",
        "cya_kit_assignment_event_actor_user_id_org_fk",
        "ALTER TABLE `kit_assignment_event` ADD CONSTRAINT `cya_kit_assignment_event_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_assignment_event",
        "cya_kit_assignment_event_command_id_org_fk",
        "ALTER TABLE `kit_assignment_event` ADD CONSTRAINT `cya_kit_assignment_event_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_assignment_event",
        "cya_kit_assignment_event_compartment_id_org_fk",
        "ALTER TABLE `kit_assignment_event` ADD CONSTRAINT `cya_kit_assignment_event_compartment_id_org_fk` FOREIGN KEY (organization_id,compartment_id) REFERENCES `compartment` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_assignment_event",
        "cya_kit_assignment_event_kit_id_org_fk",
        "ALTER TABLE `kit_assignment_event` ADD CONSTRAINT `cya_kit_assignment_event_kit_id_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_assignment_event",
        "cya_kit_assignment_event_prior_event_id_org_fk",
        "ALTER TABLE `kit_assignment_event` ADD CONSTRAINT `cya_kit_assignment_event_prior_event_id_org_fk` FOREIGN KEY (organization_id,prior_event_id) REFERENCES `kit_assignment_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_assignment_event",
        "cya_kit_assignment_event_vehicle_id_org_fk",
        "ALTER TABLE `kit_assignment_event` ADD CONSTRAINT `cya_kit_assignment_event_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_definition",
        "cya_kit_definition_presence_item_id_org_fk",
        "ALTER TABLE `kit_definition` ADD CONSTRAINT `cya_kit_definition_presence_item_id_org_fk` FOREIGN KEY (organization_id,presence_item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_definition_item",
        "cya_kit_definition_item_item_id_org_fk",
        "ALTER TABLE `kit_definition_item` ADD CONSTRAINT `cya_kit_definition_item_item_id_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_definition_item",
        "cya_kit_definition_item_version_id_org_fk",
        "ALTER TABLE `kit_definition_item` ADD CONSTRAINT `cya_kit_definition_item_version_id_org_fk` FOREIGN KEY (organization_id,version_id) REFERENCES `kit_definition_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_definition_publication",
        "cya_kit_definition_publication_actor_user_id_org_fk",
        "ALTER TABLE `kit_definition_publication` ADD CONSTRAINT `cya_kit_definition_publication_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_definition_publication",
        "cya_kit_definition_publication_command_id_org_fk",
        "ALTER TABLE `kit_definition_publication` ADD CONSTRAINT `cya_kit_definition_publication_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_definition_publication",
        "cya_kit_definition_publication_version_id_org_fk",
        "ALTER TABLE `kit_definition_publication` ADD CONSTRAINT `cya_kit_definition_publication_version_id_org_fk` FOREIGN KEY (organization_id,version_id) REFERENCES `kit_definition_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_definition_version",
        "cya_kit_definition_version_definition_id_org_fk",
        "ALTER TABLE `kit_definition_version` ADD CONSTRAINT `cya_kit_definition_version_definition_id_org_fk` FOREIGN KEY (organization_id,definition_id) REFERENCES `kit_definition` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_instance_definition",
        "cya_kit_instance_definition_actor_user_id_org_fk",
        "ALTER TABLE `kit_instance_definition` ADD CONSTRAINT `cya_kit_instance_definition_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_instance_definition",
        "cya_kit_instance_definition_command_id_org_fk",
        "ALTER TABLE `kit_instance_definition` ADD CONSTRAINT `cya_kit_instance_definition_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_instance_definition",
        "cya_kit_instance_definition_definition_id_org_fk",
        "ALTER TABLE `kit_instance_definition` ADD CONSTRAINT `cya_kit_instance_definition_definition_id_org_fk` FOREIGN KEY (organization_id,definition_id) REFERENCES `kit_definition` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_instance_definition",
        "cya_kit_instance_definition_kit_id_org_fk",
        "ALTER TABLE `kit_instance_definition` ADD CONSTRAINT `cya_kit_instance_definition_kit_id_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_seal_designation",
        "cya_kit_seal_designation_actor_user_id_org_fk",
        "ALTER TABLE `kit_seal_designation` ADD CONSTRAINT `cya_kit_seal_designation_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_seal_designation",
        "cya_kit_seal_designation_command_id_org_fk",
        "ALTER TABLE `kit_seal_designation` ADD CONSTRAINT `cya_kit_seal_designation_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_seal_designation",
        "cya_kit_seal_designation_kit_id_org_fk",
        "ALTER TABLE `kit_seal_designation` ADD CONSTRAINT `cya_kit_seal_designation_kit_id_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_seal_designation",
        "cya_kit_seal_designation_prior_designation_id_org_fk",
        "ALTER TABLE `kit_seal_designation` ADD CONSTRAINT `cya_kit_seal_designation_prior_designation_id_org_fk` FOREIGN KEY (organization_id,prior_designation_id) REFERENCES `kit_seal_designation` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "position_key",
        "cya_position_key_actor_user_id_org_fk",
        "ALTER TABLE `position_key` ADD CONSTRAINT `cya_position_key_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "position_key",
        "cya_position_key_command_id_org_fk",
        "ALTER TABLE `position_key` ADD CONSTRAINT `cya_position_key_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_kit_list_publication",
        "cya_vehicle_kit_list_publication_actor_user_id_org_fk",
        "ALTER TABLE `vehicle_kit_list_publication` ADD CONSTRAINT `cya_vehicle_kit_list_publication_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_kit_list_publication",
        "cya_vehicle_kit_list_publication_command_id_org_fk",
        "ALTER TABLE `vehicle_kit_list_publication` ADD CONSTRAINT `cya_vehicle_kit_list_publication_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_kit_list_publication",
        "cya_vehicle_kit_list_publication_version_id_org_fk",
        "ALTER TABLE `vehicle_kit_list_publication` ADD CONSTRAINT `cya_vehicle_kit_list_publication_version_id_org_fk` FOREIGN KEY (organization_id,version_id) REFERENCES `vehicle_kit_list_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_kit_list_version",
        "cya_vehicle_kit_list_version_vehicle_id_org_fk",
        "ALTER TABLE `vehicle_kit_list_version` ADD CONSTRAINT `cya_vehicle_kit_list_version_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_kit_requirement",
        "cya_vehicle_kit_requirement_compartment_id_org_fk",
        "ALTER TABLE `vehicle_kit_requirement` ADD CONSTRAINT `cya_vehicle_kit_requirement_compartment_id_org_fk` FOREIGN KEY (organization_id,compartment_id) REFERENCES `compartment` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_kit_requirement",
        "cya_vehicle_kit_requirement_definition_id_org_fk",
        "ALTER TABLE `vehicle_kit_requirement` ADD CONSTRAINT `cya_vehicle_kit_requirement_definition_id_org_fk` FOREIGN KEY (organization_id,definition_id) REFERENCES `kit_definition` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_kit_requirement",
        "cya_vehicle_kit_requirement_version_id_org_fk",
        "ALTER TABLE `vehicle_kit_requirement` ADD CONSTRAINT `cya_vehicle_kit_requirement_version_id_org_fk` FOREIGN KEY (organization_id,version_id) REFERENCES `vehicle_kit_list_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_position_key",
        "cya_vehicle_position_key_actor_user_id_org_fk",
        "ALTER TABLE `vehicle_position_key` ADD CONSTRAINT `cya_vehicle_position_key_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_position_key",
        "cya_vehicle_position_key_command_id_org_fk",
        "ALTER TABLE `vehicle_position_key` ADD CONSTRAINT `cya_vehicle_position_key_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_position_key",
        "cya_vehicle_position_key_vehicle_id_org_fk",
        "ALTER TABLE `vehicle_position_key` ADD CONSTRAINT `cya_vehicle_position_key_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "checklist_kit_placement",
        "cya_checklist_kit_placement_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "kit_assignment_event",
        "cya_kit_assignment_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "kit_assignment_event",
        "cya_kit_assignment_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    ("kit_definition", "cya_kit_definition_presence_item_set", "`presence_item_id` is not null"),
    (
        "kit_definition",
        "cya_kit_definition_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "kit_definition_item",
        "cya_kit_definition_item_outcomes",
        'json_type(`allowed_outcomes`) = \'ARRAY\' and json_length(`allowed_outcomes`) between 1 and 3 and json_contains(\'["PASSED","FAILED","UNABLE_TO_INSPECT"]\',`allowed_outcomes`) and json_contains(`allowed_outcomes`,\'"PASSED"\')',
    ),
    (
        "kit_definition_item",
        "cya_kit_definition_item_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "kit_definition_publication",
        "cya_kit_definition_publication_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "kit_definition_publication",
        "cya_kit_definition_publication_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "kit_definition_version",
        "cya_kit_definition_version_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "kit_instance_definition",
        "cya_kit_instance_definition_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "kit_instance_definition",
        "cya_kit_instance_definition_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "kit_seal_designation",
        "cya_kit_seal_designation_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "kit_seal_designation",
        "cya_kit_seal_designation_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "position_key",
        "cya_position_key_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "position_key",
        "cya_position_key_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_kit_list_publication",
        "cya_vehicle_kit_list_publication_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "vehicle_kit_list_publication",
        "cya_vehicle_kit_list_publication_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_kit_list_version",
        "cya_vehicle_kit_list_version_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_kit_requirement",
        "cya_vehicle_kit_requirement_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_position_key",
        "cya_vehicle_position_key_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "vehicle_position_key",
        "cya_vehicle_position_key_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_checklist_kit_placement_frozen_bd": "CREATE TRIGGER cya_checklist_kit_placement_frozen_bd BEFORE DELETE ON checklist_kit_placement FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = OLD.checklist_version_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published checklist kit placement is frozen'; END IF; END",
    "cya_checklist_kit_placement_frozen_bi": "CREATE TRIGGER cya_checklist_kit_placement_frozen_bi BEFORE INSERT ON checklist_kit_placement FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = NEW.checklist_version_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published checklist kit placement is frozen'; END IF; END",
    "cya_checklist_kit_placement_frozen_bu": "CREATE TRIGGER cya_checklist_kit_placement_frozen_bu BEFORE UPDATE ON checklist_kit_placement FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = OLD.checklist_version_id) OR EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = NEW.checklist_version_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published checklist kit placement is frozen'; END IF; END",
    "cya_kit_assignment_event_bd": "CREATE TRIGGER cya_kit_assignment_event_bd BEFORE DELETE ON kit_assignment_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_assignment_event_bi": r"""CREATE TRIGGER cya_kit_assignment_event_bi BEFORE INSERT ON kit_assignment_event
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('KIT_ADD','KIT_ASSIGNMENT_RECORD','VEHICLE_IMPORT')) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit assignment receipt attribution mismatch'; END IF;
IF NEW.prior_event_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM kit_assignment_event p
 WHERE p.id=NEW.prior_event_id AND p.organization_id=NEW.organization_id AND p.kit_id=NEW.kit_id
 AND p.sequence=NEW.sequence-1 AND p.effective_at < NEW.effective_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit assignment chain mismatch'; END IF;
IF NEW.compartment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM compartment c
 WHERE c.id=NEW.compartment_id AND c.organization_id=NEW.organization_id AND c.vehicle_id=NEW.vehicle_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit compartment is not on the vehicle'; END IF;
END""",
    "cya_kit_assignment_event_bu": "CREATE TRIGGER cya_kit_assignment_event_bu BEFORE UPDATE ON kit_assignment_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_definition_immutable_bu": "CREATE TRIGGER `cya_kit_definition_immutable_bu` BEFORE UPDATE ON `kit_definition` FOR EACH ROW BEGIN IF NOT (BINARY OLD.`id` <=> BINARY NEW.`id`) OR NOT (BINARY OLD.`organization_id` <=> BINARY NEW.`organization_id`) OR NOT (BINARY OLD.`key` <=> BINARY NEW.`key`) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable header fields'; END IF; END",
    "cya_kit_definition_presence_bu": "CREATE TRIGGER cya_kit_definition_presence_bu BEFORE UPDATE ON kit_definition FOR EACH ROW BEGIN IF NOT (BINARY OLD.presence_item_id <=> BINARY NEW.presence_item_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit definition presence item is immutable'; END IF; END",
    "cya_kit_definition_item_frozen_bd": "CREATE TRIGGER cya_kit_definition_item_frozen_bd BEFORE DELETE ON kit_definition_item FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM kit_definition_publication p WHERE p.version_id = OLD.version_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published kit definition content is frozen'; END IF; END",
    "cya_kit_definition_item_frozen_bi": "CREATE TRIGGER cya_kit_definition_item_frozen_bi BEFORE INSERT ON kit_definition_item FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM kit_definition_publication p WHERE p.version_id = NEW.version_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published kit definition content is frozen'; END IF; END",
    "cya_kit_definition_item_presence_bi": "CREATE TRIGGER cya_kit_definition_item_presence_bi BEFORE INSERT ON kit_definition_item FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM kit_definition d WHERE d.presence_item_id = NEW.item_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a presence item is never kit content'; END IF; END",
    "cya_kit_definition_item_frozen_bu": "CREATE TRIGGER cya_kit_definition_item_frozen_bu BEFORE UPDATE ON kit_definition_item FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM kit_definition_publication p WHERE p.version_id = OLD.version_id) OR EXISTS (SELECT 1 FROM kit_definition_publication p WHERE p.version_id = NEW.version_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published kit definition content is frozen'; END IF; END",
    "cya_kit_definition_publication_bd": "CREATE TRIGGER `cya_kit_definition_publication_bd` BEFORE DELETE ON `kit_definition_publication` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_definition_publication_bi": r"""CREATE TRIGGER cya_kit_definition_publication_bi BEFORE INSERT ON kit_definition_publication
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='KIT_DEFINITION_PUBLISH')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit definition publication receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM kit_definition_item i WHERE i.version_id=NEW.version_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cannot publish an empty kit definition version'; END IF;
END""",
    "cya_kit_definition_publication_bu": "CREATE TRIGGER `cya_kit_definition_publication_bu` BEFORE UPDATE ON `kit_definition_publication` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_definition_version_frozen_bd": "CREATE TRIGGER cya_kit_definition_version_frozen_bd BEFORE DELETE ON kit_definition_version FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM kit_definition_publication p WHERE p.version_id = OLD.id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published kit definition version is frozen'; END IF; END",
    "cya_kit_definition_version_frozen_bu": "CREATE TRIGGER cya_kit_definition_version_frozen_bu BEFORE UPDATE ON kit_definition_version FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM kit_definition_publication p WHERE p.version_id = OLD.id) OR EXISTS (SELECT 1 FROM kit_definition_publication p WHERE p.version_id = NEW.id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published kit definition version is frozen'; END IF; END",
    "cya_kit_instance_definition_bd": "CREATE TRIGGER `cya_kit_instance_definition_bd` BEFORE DELETE ON `kit_instance_definition` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_instance_definition_bi": r"""CREATE TRIGGER cya_kit_instance_definition_bi BEFORE INSERT ON kit_instance_definition
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('KIT_ADD','VEHICLE_IMPORT'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit instance definition receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM kit_assignment_event e WHERE e.kit_id=NEW.kit_id
 AND e.organization_id=NEW.organization_id AND e.sequence=1 AND e.command_id=NEW.command_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit definition must be given by the command that created the kit'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND (JSON_VALUE(r.response_body, '$.definition_id') = NEW.definition_id OR (r.command_type='VEHICLE_IMPORT' AND JSON_CONTAINS(r.response_body, JSON_OBJECT('kit_id', NEW.kit_id, 'definition_id', NEW.definition_id), '$.kits'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit definition was not requested when the kit was created'; END IF;
IF NOT EXISTS (SELECT 1 FROM kit_definition d WHERE d.id=NEW.definition_id
 AND d.organization_id=NEW.organization_id AND d.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit definition is inactive'; END IF;
END""",
    "cya_kit_instance_definition_bu": "CREATE TRIGGER `cya_kit_instance_definition_bu` BEFORE UPDATE ON `kit_instance_definition` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_seal_designation_bd": "CREATE TRIGGER cya_kit_seal_designation_bd BEFORE DELETE ON kit_seal_designation FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_seal_designation_bi": r"""CREATE TRIGGER cya_kit_seal_designation_bi BEFORE INSERT ON kit_seal_designation
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='KIT_SEAL_DESIGNATE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit seal designation receipt attribution mismatch'; END IF;
IF NEW.prior_designation_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM kit_seal_designation p
 WHERE p.id=NEW.prior_designation_id AND p.organization_id=NEW.organization_id AND p.kit_id=NEW.kit_id
 AND p.sequence=NEW.sequence-1 AND p.effective_at < NEW.effective_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit seal designation chain mismatch'; END IF;
END""",
    "cya_kit_seal_designation_bu": "CREATE TRIGGER cya_kit_seal_designation_bu BEFORE UPDATE ON kit_seal_designation FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_position_key_bd": "CREATE TRIGGER `cya_position_key_bd` BEFORE DELETE ON `position_key` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_position_key_bi": r"""CREATE TRIGGER cya_position_key_bi BEFORE INSERT ON position_key
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('POSITION_KEY_SET','VEHICLE_IMPORT','POSITION_ADD'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'position key receipt attribution mismatch'; END IF;
IF (NEW.kind='COMPARTMENT' AND NOT EXISTS (SELECT 1 FROM compartment c
  WHERE c.organization_id=NEW.organization_id AND c.stable_slot_id=NEW.stable_slot_id))
 OR (NEW.kind='SYSTEM' AND NOT EXISTS (SELECT 1 FROM vehicle_system s
  WHERE s.organization_id=NEW.organization_id AND s.stable_slot_id=NEW.stable_slot_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'position key names no position'; END IF;
END""",
    "cya_position_key_bu": "CREATE TRIGGER `cya_position_key_bu` BEFORE UPDATE ON `position_key` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_kit_list_publication_bd": "CREATE TRIGGER `cya_vehicle_kit_list_publication_bd` BEFORE DELETE ON `vehicle_kit_list_publication` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_kit_list_publication_bi": r"""CREATE TRIGGER cya_vehicle_kit_list_publication_bi BEFORE INSERT ON vehicle_kit_list_publication
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='VEHICLE_KIT_LIST_PUBLISH')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'vehicle kit list publication receipt attribution mismatch'; END IF;
END""",
    "cya_vehicle_kit_list_publication_bu": "CREATE TRIGGER `cya_vehicle_kit_list_publication_bu` BEFORE UPDATE ON `vehicle_kit_list_publication` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_kit_list_version_frozen_bd": "CREATE TRIGGER cya_vehicle_kit_list_version_frozen_bd BEFORE DELETE ON vehicle_kit_list_version FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM vehicle_kit_list_publication p WHERE p.version_id = OLD.id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published vehicle kit list is frozen'; END IF; END",
    "cya_vehicle_kit_list_version_frozen_bu": "CREATE TRIGGER cya_vehicle_kit_list_version_frozen_bu BEFORE UPDATE ON vehicle_kit_list_version FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM vehicle_kit_list_publication p WHERE p.version_id = OLD.id) OR EXISTS (SELECT 1 FROM vehicle_kit_list_publication p WHERE p.version_id = NEW.id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published vehicle kit list is frozen'; END IF; END",
    "cya_vehicle_kit_requirement_frozen_bd": "CREATE TRIGGER cya_vehicle_kit_requirement_frozen_bd BEFORE DELETE ON vehicle_kit_requirement FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM vehicle_kit_list_publication p WHERE p.version_id = OLD.version_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published vehicle kit list is frozen'; END IF; END",
    "cya_vehicle_kit_requirement_bi": r"""CREATE TRIGGER cya_vehicle_kit_requirement_bi BEFORE INSERT ON vehicle_kit_requirement
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM vehicle_kit_list_publication p WHERE p.version_id = NEW.version_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published vehicle kit list is frozen'; END IF;
IF NOT EXISTS (SELECT 1 FROM vehicle_kit_list_version v JOIN compartment c ON c.id=NEW.compartment_id
 WHERE v.id=NEW.version_id AND v.organization_id=NEW.organization_id AND c.organization_id=NEW.organization_id
 AND c.vehicle_id=v.vehicle_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit list compartment is not on the list vehicle'; END IF;
END""",
    "cya_vehicle_kit_requirement_frozen_bu": "CREATE TRIGGER cya_vehicle_kit_requirement_frozen_bu BEFORE UPDATE ON vehicle_kit_requirement FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM vehicle_kit_list_publication p WHERE p.version_id = OLD.version_id) OR EXISTS (SELECT 1 FROM vehicle_kit_list_publication p WHERE p.version_id = NEW.version_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published vehicle kit list is frozen'; END IF; END",
    "cya_vehicle_position_key_bd": "CREATE TRIGGER `cya_vehicle_position_key_bd` BEFORE DELETE ON `vehicle_position_key` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_position_key_bi": r"""CREATE TRIGGER cya_vehicle_position_key_bi BEFORE INSERT ON vehicle_position_key
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('CHECKLIST_CUTOVER','POSITION_ADD','POSITION_KEY_SET','VEHICLE_DUPLICATE','VEHICLE_IMPORT'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'position key receipt attribution mismatch'; END IF;
IF (NEW.kind='COMPARTMENT' AND NOT EXISTS (SELECT 1 FROM compartment c
  WHERE c.vehicle_id=NEW.vehicle_id AND c.stable_slot_id=NEW.stable_slot_id))
 OR (NEW.kind='SYSTEM' AND NOT EXISTS (SELECT 1 FROM vehicle_system s
  WHERE s.vehicle_id=NEW.vehicle_id AND s.stable_slot_id=NEW.stable_slot_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'position key names no position of its vehicle'; END IF;
END""",
    "cya_vehicle_position_key_bu": "CREATE TRIGGER `cya_vehicle_position_key_bu` BEFORE UPDATE ON `vehicle_position_key` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_kits's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_kits").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_kits while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_kits", "0001_initial"),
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
