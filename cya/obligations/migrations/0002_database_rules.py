"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: organization-pair foreign keys, the removal of single-column indexes the
composite keys cover, CHECK constraints, and triggers. They were copied from a database migrated
through the old chain, and a database built from the new migrations was compared with it (the PR
for #501 records the comparison). The SPEC and design notes cited in the old migrations still
describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "obligation",
        "cya_obl_kit_fk_03",
        "ALTER TABLE `obligation` ADD CONSTRAINT `cya_obl_kit_fk_03` FOREIGN KEY (organization_id,kit_instance_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation",
        "cya_obl_org_fk_14",
        "ALTER TABLE `obligation` ADD CONSTRAINT `cya_obl_org_fk_14` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation",
        "cya_obl_org_fk_15",
        "ALTER TABLE `obligation` ADD CONSTRAINT `cya_obl_org_fk_15` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation",
        "cya_obl_org_fk_16",
        "ALTER TABLE `obligation` ADD CONSTRAINT `cya_obl_org_fk_16` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation",
        "cya_obl_org_fk_17",
        "ALTER TABLE `obligation` ADD CONSTRAINT `cya_obl_org_fk_17` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation",
        "cya_obl_org_fk_18",
        "ALTER TABLE `obligation` ADD CONSTRAINT `cya_obl_org_fk_18` FOREIGN KEY (organization_id,requirement_version_id) REFERENCES `requirement_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation",
        "cya_obl_version_anchor_kit_fk",
        "ALTER TABLE `obligation` ADD CONSTRAINT `cya_obl_version_anchor_kit_fk` FOREIGN KEY (requirement_version_id,vehicle_id,item_id,kit_key) REFERENCES `requirement_version` (id,vehicle_id,item_id,kit_key) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_kit_fk_04",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_kit_fk_04` FOREIGN KEY (organization_id,kit_instance_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_org_fk_19",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_org_fk_19` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_org_fk_20",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_org_fk_20` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_org_fk_21",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_org_fk_21` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_org_fk_22",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_org_fk_22` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_org_fk_23",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_org_fk_23` FOREIGN KEY (organization_id,selected_obligation_id) REFERENCES `obligation` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_org_fk_24",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_org_fk_24` FOREIGN KEY (organization_id,previous_selection_id) REFERENCES `obligation_selection` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_org_fk_25",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_org_fk_25` FOREIGN KEY (organization_id,supersession_determination_id) REFERENCES `obligation_determination` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_previous_anchor_kit_fk",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_previous_anchor_kit_fk` FOREIGN KEY (previous_selection_id,vehicle_id,item_id,kit_key,due_at) REFERENCES `obligation_selection` (id,vehicle_id,item_id,kit_key,due_at) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "obligation_selection",
        "cya_obl_selected_anchor_kit_fk",
        "ALTER TABLE `obligation_selection` ADD CONSTRAINT `cya_obl_selected_anchor_kit_fk` FOREIGN KEY (selected_obligation_id,vehicle_id,item_id,kit_key,due_at) REFERENCES `obligation` (id,vehicle_id,item_id,kit_key,due_at) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_obligation",
        "cya_obl_org_fk_26",
        "ALTER TABLE `odometer_obligation` ADD CONSTRAINT `cya_obl_org_fk_26` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_obligation",
        "cya_obl_org_fk_27",
        "ALTER TABLE `odometer_obligation` ADD CONSTRAINT `cya_obl_org_fk_27` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_obligation",
        "cya_obl_org_fk_28",
        "ALTER TABLE `odometer_obligation` ADD CONSTRAINT `cya_obl_org_fk_28` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "odometer_obligation",
        "cya_obl_org_fk_29",
        "ALTER TABLE `odometer_obligation` ADD CONSTRAINT `cya_obl_org_fk_29` FOREIGN KEY (organization_id,schedule_rule_id) REFERENCES `schedule_rule` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_binding",
        "cya_obl_org_fk_00",
        "ALTER TABLE `requirement_binding` ADD CONSTRAINT `cya_obl_org_fk_00` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_binding",
        "cya_obl_org_fk_01",
        "ALTER TABLE `requirement_binding` ADD CONSTRAINT `cya_obl_org_fk_01` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_binding",
        "cya_obl_org_fk_02",
        "ALTER TABLE `requirement_binding` ADD CONSTRAINT `cya_obl_org_fk_02` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_binding",
        "cya_obl_org_fk_03",
        "ALTER TABLE `requirement_binding` ADD CONSTRAINT `cya_obl_org_fk_03` FOREIGN KEY (organization_id,template_id) REFERENCES `checklist_template` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_item_def_item_fk",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_item_def_item_fk` FOREIGN KEY (item_def_id,item_id) REFERENCES `checklist_item_def` (id,item_id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_kit_fk_01",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_kit_fk_01` FOREIGN KEY (organization_id,kit_instance_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_kit_fk_02",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_kit_fk_02` FOREIGN KEY (organization_id,kit_event_id) REFERENCES `kit_assignment_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_04",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_04` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_05",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_05` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_06",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_06` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_07",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_07` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_08",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_08` FOREIGN KEY (organization_id,item_def_id) REFERENCES `checklist_item_def` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_09",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_09` FOREIGN KEY (organization_id,publication_id) REFERENCES `checklist_publication` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_10",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_10` FOREIGN KEY (organization_id,override_version_id) REFERENCES `vehicle_override_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_11",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_11` FOREIGN KEY (organization_id,binding_id) REFERENCES `requirement_binding` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_12",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_12` FOREIGN KEY (organization_id,schedule_rule_id) REFERENCES `schedule_rule` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_org_fk_13",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_org_fk_13` FOREIGN KEY (organization_id,conditional_rule_id) REFERENCES `conditional_rule` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_reqversion_kitdefitem_item_fk",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_reqversion_kitdefitem_item_fk` FOREIGN KEY (kit_definition_item_id,item_id) REFERENCES `kit_definition_item` (id,item_id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_reqversion_kitdefitem_org_fk",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_reqversion_kitdefitem_org_fk` FOREIGN KEY (organization_id,kit_definition_item_id) REFERENCES `kit_definition_item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_reqversion_kitreq_org_fk",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_reqversion_kitreq_org_fk` FOREIGN KEY (organization_id,kit_requirement_id) REFERENCES `vehicle_kit_requirement` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "requirement_version",
        "cya_obl_reqversion_placement_org_fk",
        "ALTER TABLE `requirement_version` ADD CONSTRAINT `cya_obl_reqversion_placement_org_fk` FOREIGN KEY (organization_id,placement_id) REFERENCES `checklist_kit_placement` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "shared_satisfaction_rule",
        "cya_shared_rule_org_fk",
        "ALTER TABLE `shared_satisfaction_rule` ADD CONSTRAINT `cya_shared_rule_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "shared_satisfaction_rule",
        "cya_shared_rule_receipt_fk",
        "ALTER TABLE `shared_satisfaction_rule` ADD CONSTRAINT `cya_shared_rule_receipt_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "shared_satisfaction_rule_member",
        "cya_shared_member_actor_fk",
        "ALTER TABLE `shared_satisfaction_rule_member` ADD CONSTRAINT `cya_shared_member_actor_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "shared_satisfaction_rule_member",
        "cya_shared_member_additional_fk",
        "ALTER TABLE `shared_satisfaction_rule_member` ADD CONSTRAINT `cya_shared_member_additional_fk` FOREIGN KEY (organization_id,additional_requirement_version_id) REFERENCES `requirement_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "shared_satisfaction_rule_member",
        "cya_shared_member_org_rule_fk",
        "ALTER TABLE `shared_satisfaction_rule_member` ADD CONSTRAINT `cya_shared_member_org_rule_fk` FOREIGN KEY (organization_id,rule_id) REFERENCES `shared_satisfaction_rule` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "shared_satisfaction_rule_member",
        "cya_shared_member_receipt_fk",
        "ALTER TABLE `shared_satisfaction_rule_member` ADD CONSTRAINT `cya_shared_member_receipt_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "shared_satisfaction_rule_member",
        "cya_shared_member_source_fk",
        "ALTER TABLE `shared_satisfaction_rule_member` ADD CONSTRAINT `cya_shared_member_source_fk` FOREIGN KEY (organization_id,source_requirement_version_id) REFERENCES `requirement_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, index, statement that recreates it): the index InnoDB made for a Django
# single-column foreign key. A composite key above starts with the same column, and
# InnoDB drops such an index itself once that key exists, hence IF EXISTS.
REDUNDANT_INDEXES = [
    (
        "obligation",
        "obligation_requirement_version__751d90c6_fk_requireme",
        "CREATE INDEX IF NOT EXISTS `obligation_requirement_version__751d90c6_fk_requireme` ON `obligation` (`requirement_version_id`)",
    ),
    (
        "obligation_selection",
        "obligation_selection_selected_obligation__7eda413a_fk_obligatio",
        "CREATE INDEX IF NOT EXISTS `obligation_selection_selected_obligation__7eda413a_fk_obligatio` ON `obligation_selection` (`selected_obligation_id`)",
    ),
    (
        "requirement_version",
        "requirement_version_item_def_id_087a8fa1_fk_checklist",
        "CREATE INDEX IF NOT EXISTS `requirement_version_item_def_id_087a8fa1_fk_checklist` ON `requirement_version` (`item_def_id`)",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "obligation",
        "cya_obl_obligation_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "obligation",
        "cya_obl_obligation_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "obligation_selection",
        "cya_obl_obligation_selection_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "obligation_selection",
        "cya_obl_obligation_selection_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "odometer_obligation",
        "cya_obl_odometer_obligation_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "odometer_obligation",
        "cya_obl_odometer_obligation_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "requirement_binding",
        "cya_obl_requirement_binding_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "requirement_binding",
        "cya_obl_requirement_binding_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "requirement_version",
        "cya_obl_requirement_version_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "requirement_version",
        "cya_obl_requirement_version_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "shared_satisfaction_rule",
        "cya_shared_rule_identity",
        'cast(`id` as char charset binary) regexp \'^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$\' and json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "shared_satisfaction_rule_member",
        "cya_shared_member_identity",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_obligation_bd": "CREATE TRIGGER cya_obligation_bd BEFORE DELETE ON obligation FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_obligation_bi": r"""CREATE TRIGGER cya_obligation_bi BEFORE INSERT ON obligation
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key
 AND r.recorded_at=NEW.recorded_at AND r.command_type = IF(NEW.routine, 'OBLIGATIONS_RECONCILE', 'AD_HOC_INSPECTION_REQUEST')) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'obligation receipt attribution mismatch'; END IF;

IF NOT EXISTS (SELECT 1 FROM requirement_version v WHERE v.id=NEW.requirement_version_id
 AND ((NEW.routine=1 AND v.binding_id IS NOT NULL) OR (NEW.routine=0
 AND v.binding_id IS NULL AND v.command_id=NEW.command_id AND v.recorded_at=NEW.recorded_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'obligation origin mismatch'; END IF;
IF NEW.routine=0 AND (NEW.actor_user_id IS NULL OR NEW.service_identity IS NOT NULL
 OR NEW.job_key IS NOT NULL OR NEW.early_at<>NEW.recorded_at OR NEW.due_at<=NEW.recorded_at
 OR NEW.grace_at<>NEW.due_at OR NEW.basis_at<>NEW.recorded_at OR CHAR_LENGTH(NEW.explanation)>4000)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'invalid ad hoc obligation window or actor'; END IF;
END""",
    "cya_obligation_bu": "CREATE TRIGGER cya_obligation_bu BEFORE UPDATE ON obligation FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_obligation_selection_bd": "CREATE TRIGGER cya_obligation_selection_bd BEFORE DELETE ON obligation_selection FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_obligation_selection_bi": r"""CREATE TRIGGER cya_obligation_selection_bi BEFORE INSERT ON obligation_selection
FOR EACH ROW BEGIN
DECLARE prior_selected CHAR(36) CHARACTER SET ascii;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key
 AND r.recorded_at=NEW.recorded_at AND (r.command_type = 'OBLIGATIONS_RECONCILE'
 OR (r.command_type = 'SCHEDULE_ZONE_CHANGE' AND NEW.selection_type = 'RETIRE' AND NEW.selected_obligation_id IS NULL))) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'selection receipt attribution mismatch'; END IF;
IF NEW.sequence > 1 THEN
 IF NOT EXISTS (SELECT 1 FROM obligation_selection s WHERE s.id=NEW.previous_selection_id
  AND s.organization_id=NEW.organization_id AND s.vehicle_id=NEW.vehicle_id
  AND s.item_id=NEW.item_id AND s.kit_key=NEW.kit_key AND s.due_at=NEW.due_at
  AND s.sequence=NEW.sequence-1)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'selection predecessor mismatch'; END IF;
 SELECT s.selected_obligation_id INTO prior_selected FROM obligation_selection s
  WHERE s.id=NEW.previous_selection_id;
 IF prior_selected IS NOT NULL THEN
  IF NEW.supersession_determination_id IS NULL OR NOT EXISTS (SELECT 1
   FROM obligation_determination d WHERE d.id=NEW.supersession_determination_id
   AND d.organization_id=NEW.organization_id AND d.command_id=NEW.command_id
   AND d.determination_type='SUPERSEDED' AND d.obligation_id=prior_selected
   AND d.vehicle_id=NEW.vehicle_id AND d.due_at=NEW.due_at)
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'selection supersession mismatch'; END IF;
 ELSE
  IF NEW.selection_type <> 'REPLACE' OR NEW.supersession_determination_id IS NOT NULL
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'selection after retirement mismatch'; END IF;
 END IF;
END IF;
IF NEW.selected_obligation_id IS NOT NULL THEN
 IF NOT EXISTS (SELECT 1 FROM obligation o WHERE o.id=NEW.selected_obligation_id
  AND o.organization_id=NEW.organization_id AND o.command_id=NEW.command_id AND o.routine=1)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'selected obligation was not created by this command'; END IF;
 IF EXISTS (SELECT 1 FROM obligation_selection s WHERE s.organization_id=NEW.organization_id
  AND s.vehicle_id=NEW.vehicle_id AND s.item_id=NEW.item_id AND s.kit_key=NEW.kit_key
  AND s.due_at=NEW.due_at
  AND s.selected_obligation_id=NEW.selected_obligation_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'obligation already selected'; END IF;
END IF;
END""",
    "cya_obligation_selection_bu": "CREATE TRIGGER cya_obligation_selection_bu BEFORE UPDATE ON obligation_selection FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_odometer_obligation_bd": "CREATE TRIGGER cya_odometer_obligation_bd BEFORE DELETE ON odometer_obligation FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_odometer_obligation_bi": r"""CREATE TRIGGER cya_odometer_obligation_bi BEFORE INSERT ON odometer_obligation
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key
 AND r.recorded_at=NEW.recorded_at AND r.command_type = 'OBLIGATIONS_RECONCILE') THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'odometer receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM schedule_rule s WHERE s.id=NEW.schedule_rule_id
 AND s.organization_id=NEW.organization_id
 AND NEW.scheduled_inspection_key = CONCAT(s.slot, '@',
  DATE_FORMAT(NEW.due_at, '%Y-%m-%dT%H:%i:%s.%fZ'), '#', NEW.schedule_rule_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'odometer inspection key mismatch'; END IF;
END""",
    "cya_odometer_obligation_bu": "CREATE TRIGGER cya_odometer_obligation_bu BEFORE UPDATE ON odometer_obligation FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_requirement_binding_bd": "CREATE TRIGGER cya_requirement_binding_bd BEFORE DELETE ON requirement_binding FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_requirement_binding_bi": r"""CREATE TRIGGER cya_requirement_binding_bi BEFORE INSERT ON requirement_binding
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('REQUIREMENT_BIND','VEHICLE_IMPORT','VEHICLE_DUPLICATE','CHECKLIST_CUTOVER')) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'binding receipt attribution mismatch'; END IF;
IF NEW.effective_at < NEW.recorded_at THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'binding is retroactive'; END IF;
IF NEW.revision = 1 AND EXISTS (SELECT 1 FROM requirement_binding b
 WHERE b.vehicle_id=NEW.vehicle_id AND b.template_id=NEW.template_id AND b.slot=NEW.slot)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'binding revision chain mismatch'; END IF;
IF NEW.revision > 1 AND NOT EXISTS (SELECT 1 FROM requirement_binding b
 WHERE b.organization_id=NEW.organization_id AND b.vehicle_id=NEW.vehicle_id
 AND b.template_id=NEW.template_id AND b.slot=NEW.slot AND b.revision=NEW.revision-1
 AND b.effective_at < NEW.effective_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'binding revision chain mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM schedule_rule s
 WHERE s.organization_id=NEW.organization_id AND s.slot=NEW.slot)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'binding names an unknown schedule slot'; END IF;
IF EXISTS (SELECT 1 FROM checklist_template t WHERE t.id=NEW.template_id
 AND t.vehicle_id IS NOT NULL AND NOT (BINARY t.vehicle_id <=> BINARY NEW.vehicle_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment names another vehicle checklist'; END IF;
IF EXISTS (SELECT 1 FROM checklist_template t WHERE t.id=NEW.template_id AND t.vehicle_id IS NOT NULL)
 AND NOT EXISTS (SELECT 1 FROM checklist_cutover c WHERE c.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'vehicle checklists start at the cutover'; END IF;
IF EXISTS (SELECT 1 FROM checklist_template t WHERE t.id=NEW.template_id AND t.vehicle_id IS NULL)
 AND EXISTS (SELECT 1 FROM checklist_cutover c WHERE c.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'legacy checklists are read-only after the cutover'; END IF;
END""",
    "cya_requirement_binding_bu": "CREATE TRIGGER cya_requirement_binding_bu BEFORE UPDATE ON requirement_binding FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_requirement_version_bd": "CREATE TRIGGER cya_requirement_version_bd BEFORE DELETE ON requirement_version FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_requirement_version_bi": r"""CREATE TRIGGER cya_requirement_version_bi BEFORE INSERT ON requirement_version
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key
 AND r.recorded_at=NEW.recorded_at AND r.command_type = IF(NEW.binding_id IS NULL, 'AD_HOC_INSPECTION_REQUEST', 'OBLIGATIONS_RECONCILE')) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement receipt attribution mismatch'; END IF;
IF NEW.binding_id IS NOT NULL THEN
IF NOT EXISTS (SELECT 1 FROM requirement_binding b
 JOIN checklist_publication p ON p.organization_id=b.organization_id
 JOIN checklist_version v ON v.id=p.checklist_version_id
 WHERE b.id=NEW.binding_id AND b.organization_id=NEW.organization_id
 AND b.vehicle_id=NEW.vehicle_id AND b.action='BIND'
 AND p.id=NEW.publication_id AND v.template_id=b.template_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement binding or publication mismatch'; END IF;
END IF;
IF NEW.item_def_id IS NOT NULL THEN
IF NOT EXISTS (SELECT 1 FROM checklist_item_def d
 JOIN checklist_publication p ON p.id=NEW.publication_id
 WHERE d.id=NEW.item_def_id AND d.organization_id=NEW.organization_id
 AND (d.checklist_version_id=p.checklist_version_id
  OR (NEW.override_version_id IS NOT NULL AND d.override_version_id=NEW.override_version_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement definition mismatch'; END IF;
ELSEIF NEW.kit_requirement_id IS NULL THEN
IF NEW.kit_presence THEN
IF NOT EXISTS (
 SELECT 1 FROM kit_instance_definition kd
 JOIN checklist_kit_placement pl ON pl.definition_id=kd.definition_id
 JOIN checklist_publication cp ON cp.checklist_version_id=pl.checklist_version_id
 JOIN kit_definition d ON d.id=kd.definition_id
 JOIN kit_assignment_event e ON e.id=NEW.kit_event_id
 WHERE kd.kit_id=NEW.kit_instance_id AND kd.organization_id=NEW.organization_id
 AND pl.id=NEW.placement_id AND pl.organization_id=NEW.organization_id
 AND cp.id=NEW.publication_id AND cp.organization_id=NEW.organization_id
 AND d.organization_id=NEW.organization_id AND e.organization_id=NEW.organization_id
 AND d.presence_item_id=NEW.item_id
 AND e.kit_id=NEW.kit_instance_id AND e.vehicle_id=NEW.vehicle_id
 AND e.active=1 AND e.compartment_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='physical kit presence requirement mismatch'; END IF;
ELSE
IF NOT EXISTS (SELECT 1 FROM checklist_kit_placement pl
 JOIN checklist_publication p ON p.id=NEW.publication_id
 JOIN kit_definition_item i ON i.id=NEW.kit_definition_item_id
 JOIN kit_definition_version kv ON kv.id=i.version_id
 JOIN kit_definition_publication kp ON kp.version_id=kv.id
 WHERE pl.id=NEW.placement_id AND pl.organization_id=NEW.organization_id AND i.organization_id=NEW.organization_id
 AND pl.checklist_version_id=p.checklist_version_id
 AND kv.definition_id=pl.definition_id AND i.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement kit content mismatch'; END IF;
END IF;
ELSE
IF NOT EXISTS (SELECT 1 FROM vehicle_kit_requirement l
 JOIN vehicle_kit_list_version v ON v.id=l.version_id
 JOIN vehicle_kit_list_publication lp ON lp.version_id=v.id
 JOIN checklist_kit_placement pl ON pl.id=NEW.placement_id
 JOIN checklist_publication p ON p.id=NEW.publication_id
 JOIN kit_definition d ON d.id=l.definition_id
 WHERE l.id=NEW.kit_requirement_id AND l.organization_id=NEW.organization_id AND v.vehicle_id=NEW.vehicle_id
 AND pl.checklist_version_id=p.checklist_version_id AND pl.definition_id=l.definition_id
 AND d.presence_item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement kit presence mismatch'; END IF;
END IF;
IF NEW.override_version_id IS NOT NULL AND NOT EXISTS (SELECT 1
 FROM vehicle_override_version o JOIN checklist_publication p ON p.id=NEW.publication_id
 WHERE o.id=NEW.override_version_id AND o.vehicle_id=NEW.vehicle_id
 AND o.template_version_id=p.checklist_version_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement override mismatch'; END IF;
IF NEW.binding_id IS NOT NULL THEN
IF NOT EXISTS (SELECT 1 FROM schedule_rule s JOIN requirement_binding b ON b.id=NEW.binding_id
 WHERE s.id=NEW.schedule_rule_id AND s.organization_id=NEW.organization_id AND s.slot=b.slot)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement schedule mismatch'; END IF;
END IF;
IF NEW.conditional_rule_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM conditional_rule c
 WHERE c.id=NEW.conditional_rule_id AND c.organization_id=NEW.organization_id
 AND c.rule_type='CARRY_OVER_FROM_PRIOR_SHIFT'
 AND JSON_VALUE(c.typed_inputs, '$.item_id')=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement conditional rule mismatch'; END IF;
IF NEW.item_def_id IS NOT NULL THEN
IF NEW.kit_instance_id IS NULL THEN
 IF EXISTS (SELECT 1 FROM checklist_item_def d WHERE d.id=NEW.item_def_id AND d.kit_id IS NOT NULL)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement for a kit item must name a kit instance'; END IF;
ELSE
 IF NOT EXISTS (SELECT 1 FROM kit_assignment_event e
  JOIN compartment ec ON ec.id=e.compartment_id
  JOIN checklist_item_def d ON d.id=NEW.item_def_id
  JOIN kit_instance rk ON rk.id=d.kit_id
  LEFT JOIN kit_assignment_event rf ON rf.kit_id=rk.id AND rf.sequence=1
  JOIN compartment rc ON rc.id=IF(rf.id IS NOT NULL, rf.compartment_id, rk.compartment_id)
  WHERE e.id=NEW.kit_event_id AND e.organization_id=NEW.organization_id AND e.kit_id=NEW.kit_instance_id
  AND e.vehicle_id=NEW.vehicle_id AND e.active=1 AND ec.stable_slot_id=rc.stable_slot_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement kit instance is not active on the vehicle in the item slot'; END IF;
END IF;
ELSEIF NEW.kit_requirement_id IS NULL THEN
IF NEW.kit_presence THEN
 IF NEW.kit_instance_id IS NULL OR NEW.kit_event_id IS NULL OR NEW.placement_id IS NULL
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='physical kit presence requires an assigned unit'; END IF;
 IF NOT EXISTS (SELECT 1 FROM kit_assignment_event e
  JOIN kit_instance_definition kd ON kd.kit_id=e.kit_id
  JOIN checklist_kit_placement pl ON pl.definition_id=kd.definition_id
  JOIN kit_definition d ON d.id=kd.definition_id
  WHERE e.id=NEW.kit_event_id AND e.organization_id=NEW.organization_id
  AND e.kit_id=NEW.kit_instance_id AND kd.organization_id=NEW.organization_id
  AND pl.organization_id=NEW.organization_id AND d.organization_id=NEW.organization_id
  AND e.vehicle_id=NEW.vehicle_id AND e.active=1 AND e.compartment_id IS NOT NULL
  AND pl.id=NEW.placement_id AND d.presence_item_id=NEW.item_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='physical kit assignment does not match its presence item'; END IF;
ELSE
IF NEW.kit_instance_id IS NULL THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement for kit content must name a kit instance';
ELSEIF NOT EXISTS (SELECT 1 FROM kit_assignment_event e
  JOIN checklist_kit_placement pl ON pl.id=NEW.placement_id
  JOIN kit_instance_definition kd ON kd.kit_id=NEW.kit_instance_id AND kd.definition_id=pl.definition_id
  WHERE e.id=NEW.kit_event_id AND e.organization_id=NEW.organization_id AND e.kit_id=NEW.kit_instance_id
  AND e.vehicle_id=NEW.vehicle_id AND e.active=1 AND e.compartment_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement kit instance does not have the placed definition on the vehicle';
END IF;
END IF;
ELSE
IF NEW.kit_instance_id IS NOT NULL THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kit presence requirement names no kit instance';
END IF;
END IF;
IF NEW.binding_id IS NULL AND (NEW.actor_user_id IS NULL OR NEW.service_identity IS NOT NULL OR NEW.job_key IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ad hoc requirement must be human'; END IF;

IF NEW.item_requirement_version_id IS NOT NULL AND (NEW.item_def_id IS NULL
 OR NOT EXISTS (SELECT 1 FROM vehicle_item_requirement_version v
  WHERE v.id=NEW.item_requirement_version_id AND v.vehicle_id=NEW.vehicle_id
  AND v.item_id=NEW.item_id AND v.requirement_id=NEW.kit_key
  AND v.requirement_id=(SELECT m.requirement_id FROM item_requirement_map m WHERE m.item_def_id=NEW.item_def_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requirement version names another item requirement'; END IF;
END""",
    "cya_requirement_version_bu": "CREATE TRIGGER cya_requirement_version_bu BEFORE UPDATE ON requirement_version FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_shared_satisfaction_rule_bd": "CREATE TRIGGER cya_shared_satisfaction_rule_bd BEFORE DELETE ON shared_satisfaction_rule FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_shared_rule_bi": "CREATE TRIGGER cya_shared_rule_bi BEFORE INSERT ON shared_satisfaction_rule FOR EACH ROW BEGIN IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='SHARED_SATISFACTION_RULE_SET') OR NEW.service_identity IS NOT NULL OR NEW.job_key IS NOT NULL OR JSON_CONTAINS(NEW.actor_roles_at_time, JSON_QUOTE('ADMINISTRATOR'))=0 OR NEW.revision <> COALESCE((SELECT MAX(x.revision)+1 FROM shared_satisfaction_rule x WHERE x.organization_id=NEW.organization_id),1) OR NEW.effective_at<NEW.recorded_at OR NEW.effective_at<=COALESCE((SELECT MAX(x.effective_at) FROM shared_satisfaction_rule x WHERE x.organization_id=NEW.organization_id),'1000-01-01 00:00:00.000000') THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'shared rule receipt or revision mismatch'; END IF; SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'shared-satisfaction rules are history only'; END",
    "cya_shared_satisfaction_rule_bu": "CREATE TRIGGER cya_shared_satisfaction_rule_bu BEFORE UPDATE ON shared_satisfaction_rule FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_shared_satisfaction_rule_member_bd": "CREATE TRIGGER cya_shared_satisfaction_rule_member_bd BEFORE DELETE ON shared_satisfaction_rule_member FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_shared_rule_member_bi": "CREATE TRIGGER cya_shared_rule_member_bi BEFORE INSERT ON shared_satisfaction_rule_member FOR EACH ROW BEGIN IF NOT EXISTS (SELECT 1 FROM shared_satisfaction_rule r JOIN requirement_version s ON s.id=NEW.source_requirement_version_id JOIN requirement_version a ON a.id=NEW.additional_requirement_version_id JOIN command_receipt c ON c.id=NEW.command_id WHERE r.id=NEW.rule_id AND r.organization_id=NEW.organization_id AND s.organization_id=NEW.organization_id AND a.organization_id=NEW.organization_id AND s.vehicle_id=a.vehicle_id AND s.item_id=a.item_id AND s.kit_key=a.kit_key AND NEW.command_id=r.command_id AND NEW.actor_user_id=r.actor_user_id AND NEW.recorded_at=r.recorded_at AND NEW.actor_roles_at_time <=> r.actor_roles_at_time AND NEW.service_identity IS NULL AND NEW.job_key IS NULL AND c.command_type='SHARED_SATISFACTION_RULE_SET' AND c.organization_id=NEW.organization_id AND c.actor_user_id=NEW.actor_user_id AND c.recorded_at=NEW.recorded_at) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'shared rule member attribution or scope mismatch'; END IF; END",
    "cya_shared_satisfaction_rule_member_bu": "CREATE TRIGGER cya_shared_satisfaction_rule_member_bu BEFORE UPDATE ON shared_satisfaction_rule_member FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_obligations's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_obligations").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_obligations while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_conditions", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_kits", "0001_initial"),
        ("cya_obligations", "0001_initial"),
        ("cya_schedules", "0001_initial"),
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
                f"DROP INDEX IF EXISTS `{name}` ON `{table}`"
                for table, name, _sql in REDUNDANT_INDEXES
            ],
            reverse_sql=[sql for _table, _name, sql in reversed(REDUNDANT_INDEXES)],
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
