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
        "seal_event",
        "cya_seal_event_actor_user_id_org_fk",
        "ALTER TABLE `seal_event` ADD CONSTRAINT `cya_seal_event_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_event",
        "cya_seal_event_audit_request_id_org_fk",
        "ALTER TABLE `seal_event` ADD CONSTRAINT `cya_seal_event_audit_request_id_org_fk` FOREIGN KEY (organization_id,audit_request_id) REFERENCES `seal_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_event",
        "cya_seal_event_command_id_org_fk",
        "ALTER TABLE `seal_event` ADD CONSTRAINT `cya_seal_event_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_event",
        "cya_seal_event_kit_id_org_fk",
        "ALTER TABLE `seal_event` ADD CONSTRAINT `cya_seal_event_kit_id_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_event",
        "cya_seal_event_paper_batch_org_fk",
        "ALTER TABLE `seal_event` ADD CONSTRAINT `cya_seal_event_paper_batch_org_fk` FOREIGN KEY (organization_id,paper_entry_batch_id) REFERENCES `paper_entry_batch` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_event",
        "cya_seal_event_prior_event_id_org_fk",
        "ALTER TABLE `seal_event` ADD CONSTRAINT `cya_seal_event_prior_event_id_org_fk` FOREIGN KEY (organization_id,prior_event_id) REFERENCES `seal_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_event",
        "cya_seal_event_vehicle_id_org_fk",
        "ALTER TABLE `seal_event` ADD CONSTRAINT `cya_seal_event_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection",
        "cya_seal_inspection_actor_user_id_org_fk",
        "ALTER TABLE `seal_inspection` ADD CONSTRAINT `cya_seal_inspection_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection",
        "cya_seal_inspection_break_event_id_org_fk",
        "ALTER TABLE `seal_inspection` ADD CONSTRAINT `cya_seal_inspection_break_event_id_org_fk` FOREIGN KEY (organization_id,break_event_id) REFERENCES `seal_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection",
        "cya_seal_inspection_command_id_org_fk",
        "ALTER TABLE `seal_inspection` ADD CONSTRAINT `cya_seal_inspection_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection",
        "cya_seal_inspection_reseal_id_org_fk",
        "ALTER TABLE `seal_inspection` ADD CONSTRAINT `cya_seal_inspection_reseal_id_org_fk` FOREIGN KEY (organization_id,reseal_id) REFERENCES `seal_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection",
        "cya_seal_inspection_start_org_fk",
        "ALTER TABLE `seal_inspection` ADD CONSTRAINT `cya_seal_inspection_start_org_fk` FOREIGN KEY (organization_id,start_receipt_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_item",
        "cya_seal_inspection_item_actor_user_id_org_fk",
        "ALTER TABLE `seal_inspection_item` ADD CONSTRAINT `cya_seal_inspection_item_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_item",
        "cya_seal_inspection_item_command_id_org_fk",
        "ALTER TABLE `seal_inspection_item` ADD CONSTRAINT `cya_seal_inspection_item_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_item",
        "cya_seal_inspection_item_inspection_id_org_fk",
        "ALTER TABLE `seal_inspection_item` ADD CONSTRAINT `cya_seal_inspection_item_inspection_id_org_fk` FOREIGN KEY (organization_id,inspection_id) REFERENCES `seal_inspection` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_item",
        "cya_seal_inspection_item_item_def_id_org_fk",
        "ALTER TABLE `seal_inspection_item` ADD CONSTRAINT `cya_seal_inspection_item_item_def_id_org_fk` FOREIGN KEY (organization_id,item_def_id) REFERENCES `checklist_item_def` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_item",
        "cya_seal_inspection_item_item_id_org_fk",
        "ALTER TABLE `seal_inspection_item` ADD CONSTRAINT `cya_seal_inspection_item_item_id_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_item",
        "cya_seal_inspection_item_kit_definition_item_id_org_fk",
        "ALTER TABLE `seal_inspection_item` ADD CONSTRAINT `cya_seal_inspection_item_kit_definition_item_id_org_fk` FOREIGN KEY (organization_id,kit_definition_item_id) REFERENCES `kit_definition_item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_item",
        "cya_seal_inspection_item_kit_id_org_fk",
        "ALTER TABLE `seal_inspection_item` ADD CONSTRAINT `cya_seal_inspection_item_kit_id_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_count",
        "cya_seal_inspection_kit_count_actor_user_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_count` ADD CONSTRAINT `cya_seal_inspection_kit_count_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_count",
        "cya_seal_inspection_kit_count_command_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_count` ADD CONSTRAINT `cya_seal_inspection_kit_count_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_count",
        "cya_seal_inspection_kit_count_inspection_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_count` ADD CONSTRAINT `cya_seal_inspection_kit_count_inspection_id_org_fk` FOREIGN KEY (organization_id,inspection_id) REFERENCES `seal_inspection` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_count",
        "cya_seal_inspection_kit_count_kit_requirement_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_count` ADD CONSTRAINT `cya_seal_inspection_kit_count_kit_requirement_id_org_fk` FOREIGN KEY (organization_id,kit_requirement_id) REFERENCES `vehicle_kit_requirement` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_count",
        "cya_sealkitcount_check_org_fk",
        "ALTER TABLE `seal_inspection_kit_count` ADD CONSTRAINT `cya_sealkitcount_check_org_fk` FOREIGN KEY (organization_id,check_record_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_instance",
        "cya_seal_inspection_kit_instance_actor_user_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_instance` ADD CONSTRAINT `cya_seal_inspection_kit_instance_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_instance",
        "cya_seal_inspection_kit_instance_assignment_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_instance` ADD CONSTRAINT `cya_seal_inspection_kit_instance_assignment_id_org_fk` FOREIGN KEY (organization_id,assignment_id) REFERENCES `kit_assignment_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_instance",
        "cya_seal_inspection_kit_instance_command_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_instance` ADD CONSTRAINT `cya_seal_inspection_kit_instance_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_instance",
        "cya_seal_inspection_kit_instance_kit_count_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_instance` ADD CONSTRAINT `cya_seal_inspection_kit_instance_kit_count_id_org_fk` FOREIGN KEY (organization_id,kit_count_id) REFERENCES `seal_inspection_kit_count` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_instance",
        "cya_seal_inspection_kit_instance_kit_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_instance` ADD CONSTRAINT `cya_seal_inspection_kit_instance_kit_id_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_presence",
        "cya_seal_inspection_kit_presence_actor_user_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_presence` ADD CONSTRAINT `cya_seal_inspection_kit_presence_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_presence",
        "cya_seal_inspection_kit_presence_assignment_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_presence` ADD CONSTRAINT `cya_seal_inspection_kit_presence_assignment_id_org_fk` FOREIGN KEY (organization_id,assignment_id) REFERENCES `kit_assignment_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_presence",
        "cya_seal_inspection_kit_presence_check_record_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_presence` ADD CONSTRAINT `cya_seal_inspection_kit_presence_check_record_id_org_fk` FOREIGN KEY (organization_id,check_record_id) REFERENCES `check_record` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_presence",
        "cya_seal_inspection_kit_presence_command_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_presence` ADD CONSTRAINT `cya_seal_inspection_kit_presence_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_presence",
        "cya_seal_inspection_kit_presence_inspection_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_presence` ADD CONSTRAINT `cya_seal_inspection_kit_presence_inspection_id_org_fk` FOREIGN KEY (organization_id,inspection_id) REFERENCES `seal_inspection` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_presence",
        "cya_seal_inspection_kit_presence_item_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_presence` ADD CONSTRAINT `cya_seal_inspection_kit_presence_item_id_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_presence",
        "cya_seal_inspection_kit_presence_kit_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_presence` ADD CONSTRAINT `cya_seal_inspection_kit_presence_kit_id_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_verification",
        "cya_seal_inspection_kit_verification_actor_user_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_verification` ADD CONSTRAINT `cya_seal_inspection_kit_verification_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_verification",
        "cya_seal_inspection_kit_verification_command_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_verification` ADD CONSTRAINT `cya_seal_inspection_kit_verification_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_verification",
        "cya_seal_inspection_kit_verification_inspection_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_verification` ADD CONSTRAINT `cya_seal_inspection_kit_verification_inspection_id_org_fk` FOREIGN KEY (organization_id,inspection_id) REFERENCES `seal_inspection` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_verification",
        "cya_seal_inspection_kit_verification_kit_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_verification` ADD CONSTRAINT `cya_seal_inspection_kit_verification_kit_id_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_kit_verification",
        "cya_seal_inspection_kit_verification_substitution_id_org_fk",
        "ALTER TABLE `seal_inspection_kit_verification` ADD CONSTRAINT `cya_seal_inspection_kit_verification_substitution_id_org_fk` FOREIGN KEY (organization_id,substitution_id) REFERENCES `seal_substitution` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_obligation",
        "cya_seal_inspection_obligation_actor_user_id_org_fk",
        "ALTER TABLE `seal_inspection_obligation` ADD CONSTRAINT `cya_seal_inspection_obligation_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_obligation",
        "cya_seal_inspection_obligation_command_id_org_fk",
        "ALTER TABLE `seal_inspection_obligation` ADD CONSTRAINT `cya_seal_inspection_obligation_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_obligation",
        "cya_seal_inspection_obligation_inspection_item_id_org_fk",
        "ALTER TABLE `seal_inspection_obligation` ADD CONSTRAINT `cya_seal_inspection_obligation_inspection_item_id_org_fk` FOREIGN KEY (organization_id,inspection_item_id) REFERENCES `seal_inspection_item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_obligation",
        "cya_seal_inspection_obligation_obligation_id_org_fk",
        "ALTER TABLE `seal_inspection_obligation` ADD CONSTRAINT `cya_seal_inspection_obligation_obligation_id_org_fk` FOREIGN KEY (organization_id,obligation_id) REFERENCES `obligation` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_inspection_obligation",
        "cya_seal_inspection_obligation_shared_rule_id_org_fk",
        "ALTER TABLE `seal_inspection_obligation` ADD CONSTRAINT `cya_seal_inspection_obligation_shared_rule_id_org_fk` FOREIGN KEY (organization_id,shared_rule_id) REFERENCES `shared_satisfaction_rule` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution",
        "cya_seal_substitution_actor_user_id_org_fk",
        "ALTER TABLE `seal_substitution` ADD CONSTRAINT `cya_seal_substitution_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution",
        "cya_seal_substitution_command_id_org_fk",
        "ALTER TABLE `seal_substitution` ADD CONSTRAINT `cya_seal_substitution_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution",
        "cya_seal_substitution_paper_batch_org_fk",
        "ALTER TABLE `seal_substitution` ADD CONSTRAINT `cya_seal_substitution_paper_batch_org_fk` FOREIGN KEY (organization_id,paper_entry_batch_id) REFERENCES `paper_entry_batch` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution",
        "cya_seal_substitution_seal_event_id_org_fk",
        "ALTER TABLE `seal_substitution` ADD CONSTRAINT `cya_seal_substitution_seal_event_id_org_fk` FOREIGN KEY (organization_id,seal_event_id) REFERENCES `seal_event` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution",
        "cya_seal_substitution_vehicle_id_org_fk",
        "ALTER TABLE `seal_substitution` ADD CONSTRAINT `cya_seal_substitution_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution_obligation",
        "cya_seal_substitution_obligation_actor_user_id_org_fk",
        "ALTER TABLE `seal_substitution_obligation` ADD CONSTRAINT `cya_seal_substitution_obligation_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution_obligation",
        "cya_seal_substitution_obligation_command_id_org_fk",
        "ALTER TABLE `seal_substitution_obligation` ADD CONSTRAINT `cya_seal_substitution_obligation_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution_obligation",
        "cya_seal_substitution_obligation_conditional_rule_id_org_fk",
        "ALTER TABLE `seal_substitution_obligation` ADD CONSTRAINT `cya_seal_substitution_obligation_conditional_rule_id_org_fk` FOREIGN KEY (organization_id,conditional_rule_id) REFERENCES `conditional_rule` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution_obligation",
        "cya_seal_substitution_obligation_item_id_org_fk",
        "ALTER TABLE `seal_substitution_obligation` ADD CONSTRAINT `cya_seal_substitution_obligation_item_id_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution_obligation",
        "cya_seal_substitution_obligation_obligation_id_org_fk",
        "ALTER TABLE `seal_substitution_obligation` ADD CONSTRAINT `cya_seal_substitution_obligation_obligation_id_org_fk` FOREIGN KEY (organization_id,obligation_id) REFERENCES `obligation` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution_obligation",
        "cya_seal_substitution_obligation_shared_rule_id_org_fk",
        "ALTER TABLE `seal_substitution_obligation` ADD CONSTRAINT `cya_seal_substitution_obligation_shared_rule_id_org_fk` FOREIGN KEY (organization_id,shared_rule_id) REFERENCES `shared_satisfaction_rule` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "seal_substitution_obligation",
        "cya_seal_substitution_obligation_substitution_id_org_fk",
        "ALTER TABLE `seal_substitution_obligation` ADD CONSTRAINT `cya_seal_substitution_obligation_substitution_id_org_fk` FOREIGN KEY (organization_id,substitution_id) REFERENCES `seal_substitution` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "seal_event",
        "cya_seal_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_event",
        "cya_seal_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "seal_inspection",
        "cya_seal_inspection_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_inspection",
        "cya_seal_inspection_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "seal_inspection_item",
        "cya_seal_inspection_item_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_inspection_item",
        "cya_seal_inspection_item_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "seal_inspection_kit_count",
        "cya_seal_inspection_kit_count_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_inspection_kit_count",
        "cya_seal_inspection_kit_count_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "seal_inspection_kit_instance",
        "cya_seal_inspection_kit_instance_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_inspection_kit_instance",
        "cya_seal_inspection_kit_instance_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "seal_inspection_kit_presence",
        "cya_seal_inspection_kit_presence_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_inspection_kit_presence",
        "cya_seal_inspection_kit_presence_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "seal_inspection_kit_verification",
        "cya_seal_inspection_kit_verification_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_inspection_kit_verification",
        "cya_seal_inspection_kit_verification_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "seal_inspection_obligation",
        "cya_seal_inspection_obligation_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_inspection_obligation",
        "cya_seal_inspection_obligation_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "seal_substitution",
        "cya_seal_substitution_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_substitution",
        "cya_seal_substitution_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "seal_substitution_obligation",
        "cya_seal_substitution_obligation_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "seal_substitution_obligation",
        "cya_seal_substitution_obligation_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_seal_event_bd": "CREATE TRIGGER cya_seal_event_bd BEFORE DELETE ON `seal_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_event_bi": r"""CREATE TRIGGER cya_seal_event_bi BEFORE INSERT ON `seal_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_BREAK','SEAL_RESEAL','SEAL_AUDIT_REQUEST'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND
 ((NEW.event_type='BREAK' AND r.command_type='SEAL_BREAK') OR
  (NEW.event_type IN ('RESEAL','AUDIT_FULFILLED') AND r.command_type='SEAL_RESEAL') OR
  (NEW.event_type='AUDIT_REQUEST' AND r.command_type='SEAL_AUDIT_REQUEST')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal event command mismatch'; END IF;
IF NEW.kit_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM kit_instance k WHERE k.id=NEW.kit_id
 AND k.organization_id=NEW.organization_id AND k.vehicle_id=NEW.vehicle_id AND k.active=1)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal kit vehicle mismatch'; END IF;
IF NEW.kit_id IS NOT NULL AND NEW.event_type<>'BREAK' AND NOT EXISTS
 (SELECT 1 FROM kit_seal_designation d WHERE d.kit_id=NEW.kit_id
 AND d.organization_id=NEW.organization_id AND d.recorded_at<=COALESCE(NEW.performed_at,NEW.recorded_at) AND d.sealable=1
 AND NOT EXISTS (SELECT 1 FROM kit_seal_designation n WHERE n.kit_id=d.kit_id
 AND n.organization_id=d.organization_id AND n.sequence>d.sequence AND n.recorded_at<=COALESCE(NEW.performed_at,NEW.recorded_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal kit not sealable'; END IF;
IF NEW.compartment_slot_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM compartment c
 WHERE c.organization_id=NEW.organization_id AND c.vehicle_id=NEW.vehicle_id
 AND c.stable_slot_id=NEW.compartment_slot_id AND c.effective_at<=COALESCE(NEW.performed_at,NEW.recorded_at)
 AND (c.sealable=1 OR NEW.event_type='BREAK') AND NOT EXISTS (SELECT 1 FROM compartment n
 WHERE n.organization_id=c.organization_id AND n.vehicle_id=c.vehicle_id
 AND n.stable_slot_id=c.stable_slot_id AND n.revision>c.revision
 AND n.effective_at<=COALESCE(NEW.performed_at,NEW.recorded_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal compartment not sealable'; END IF;
IF NEW.prior_event_id IS NOT NULL AND NOT EXISTS
 (SELECT 1 FROM seal_event p WHERE p.id=NEW.prior_event_id
 AND p.organization_id=NEW.organization_id AND p.sequence=NEW.sequence-1
 AND (p.recorded_at < NEW.recorded_at OR (p.recorded_at=NEW.recorded_at
 AND p.command_id=NEW.command_id AND p.event_type='RESEAL' AND NEW.event_type='AUDIT_FULFILLED'))
 AND p.kit_id <=> NEW.kit_id AND COALESCE(p.performed_at,p.recorded_at)<=COALESCE(NEW.performed_at,NEW.recorded_at)
 AND (NEW.kit_id IS NOT NULL OR (p.vehicle_id=NEW.vehicle_id
 AND p.compartment_slot_id=NEW.compartment_slot_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal event chain mismatch'; END IF;
IF NEW.audit_request_id IS NOT NULL AND NOT EXISTS
 (SELECT 1 FROM seal_event a WHERE a.id=NEW.audit_request_id
 AND a.organization_id=NEW.organization_id AND a.event_type='AUDIT_REQUEST'
 AND a.sequence < NEW.sequence AND a.kit_id <=> NEW.kit_id
 AND (NEW.kit_id IS NOT NULL OR (a.vehicle_id=NEW.vehicle_id
 AND a.compartment_slot_id=NEW.compartment_slot_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal audit request mismatch'; END IF;
IF (NEW.paper_entry_batch_id IS NULL) <> (NEW.performed_at IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal record needs its batch and performance time'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND (NEW.event_type='AUDIT_REQUEST' OR NEW.performed_at>NEW.recorded_at
 OR NOT EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=NEW.paper_entry_batch_id
  AND b.organization_id=NEW.organization_id AND b.vehicle_id=NEW.vehicle_id
  AND b.actor_user_id=NEW.actor_user_id AND b.performed_at=NEW.performed_at
  AND b.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal record does not match its batch'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND EXISTS (SELECT 1 FROM seal_substitution s
 JOIN seal_event e ON e.id=s.seal_event_id WHERE e.organization_id=NEW.organization_id
 AND e.kit_id<=>NEW.kit_id AND (NEW.kit_id IS NOT NULL OR (e.vehicle_id=NEW.vehicle_id AND e.compartment_slot_id=NEW.compartment_slot_id)) AND COALESCE(s.performed_at,s.recorded_at)>NEW.performed_at
 AND NOT EXISTS (SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=s.paper_entry_batch_id)
 AND NOT EXISTS (SELECT 1 FROM paper_entry_invalidation_event j WHERE j.batch_id=e.paper_entry_batch_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal event precedes later seal evidence'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=NEW.paper_entry_batch_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry batch is invalidated'; END IF;
END""",
    "cya_seal_event_bu": "CREATE TRIGGER cya_seal_event_bu BEFORE UPDATE ON `seal_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_bd": "CREATE TRIGGER cya_seal_inspection_bd BEFORE DELETE ON `seal_inspection` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_bi": r"""CREATE TRIGGER cya_seal_inspection_bi BEFORE INSERT ON `seal_inspection`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM seal_event e WHERE e.id=NEW.reseal_id
 AND e.organization_id=NEW.organization_id AND e.event_type='RESEAL'
 AND e.command_id=NEW.command_id AND e.recorded_at=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal inspection reseal mismatch'; END IF;
IF NEW.break_event_id IS NOT NULL AND NOT EXISTS
 (SELECT 1 FROM seal_event b JOIN seal_event e ON e.id=NEW.reseal_id
 WHERE b.id=NEW.break_event_id AND b.organization_id=NEW.organization_id
 AND b.event_type='BREAK' AND b.sequence < e.sequence AND b.kit_id <=> e.kit_id
 AND (e.kit_id IS NOT NULL OR (b.vehicle_id=e.vehicle_id
 AND b.compartment_slot_id=e.compartment_slot_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal inspection break mismatch'; END IF;
IF NEW.start_receipt_id IS NOT NULL AND EXISTS (SELECT 1 FROM seal_event e
 WHERE e.id=NEW.reseal_id AND e.performed_at IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal inspection has no live start'; END IF;IF NEW.start_receipt_id IS NOT NULL AND NOT EXISTS
 (SELECT 1 FROM command_receipt r JOIN seal_event e ON e.id=NEW.reseal_id
 WHERE r.id=NEW.start_receipt_id AND r.organization_id=NEW.organization_id
 AND r.actor_user_id=NEW.actor_user_id AND r.command_type='SEAL_INSPECTION_START'
 AND r.recorded_at<=NEW.recorded_at AND e.organization_id=NEW.organization_id
 AND JSON_CONTAINS(r.response_body, JSON_OBJECT('vehicle_id', e.vehicle_id,
  'kit_id', e.kit_id, 'slot_id', e.compartment_slot_id, 'expected_tip_id', e.prior_event_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal inspection start mismatch'; END IF;
END""",
    "cya_seal_inspection_bu": "CREATE TRIGGER cya_seal_inspection_bu BEFORE UPDATE ON `seal_inspection` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_item_bd": "CREATE TRIGGER cya_seal_inspection_item_bd BEFORE DELETE ON `seal_inspection_item` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_item_bi": r"""CREATE TRIGGER cya_seal_inspection_item_bi BEFORE INSERT ON `seal_inspection_item`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM seal_inspection i WHERE i.id=NEW.inspection_id
 AND i.organization_id=NEW.organization_id AND i.command_id=NEW.command_id
 AND i.recorded_at=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal inspection item receipt mismatch'; END IF;
IF NOT (NEW.instance_key <=> COALESCE(NEW.kit_id,'00000000-0000-0000-0000-000000000000'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal inspection instance mismatch'; END IF;
IF (NEW.item_def_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM checklist_item_def d
 WHERE d.id=NEW.item_def_id AND d.organization_id=NEW.organization_id AND d.item_id=NEW.item_id))
 OR (NEW.kit_definition_item_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM kit_definition_item d
 WHERE d.id=NEW.kit_definition_item_id AND d.organization_id=NEW.organization_id AND d.item_id=NEW.item_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal inspection item source mismatch'; END IF;
END""",
    "cya_seal_inspection_item_itemreq_bi": r"""CREATE TRIGGER cya_seal_inspection_item_itemreq_bi BEFORE INSERT
ON seal_inspection_item FOR EACH ROW BEGIN
IF NEW.item_requirement_version_id IS NOT NULL AND (NEW.kit_id IS NOT NULL
 OR NEW.item_def_id IS NULL OR NOT EXISTS (SELECT 1 FROM vehicle_item_requirement_version v
  WHERE v.id=NEW.item_requirement_version_id AND v.item_id=NEW.item_id
  AND v.requirement_id=(SELECT m.requirement_id FROM item_requirement_map m WHERE m.item_def_id=NEW.item_def_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal inspection names another item requirement'; END IF;
END""",
    "cya_seal_inspection_item_bu": "CREATE TRIGGER cya_seal_inspection_item_bu BEFORE UPDATE ON `seal_inspection_item` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_kit_count_bd": "CREATE TRIGGER cya_seal_inspection_kit_count_bd BEFORE DELETE ON `seal_inspection_kit_count` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_kit_count_bi": r"""CREATE TRIGGER cya_seal_inspection_kit_count_bi BEFORE INSERT ON `seal_inspection_kit_count`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM seal_inspection i JOIN seal_event e
 ON e.id=i.reseal_id AND e.organization_id=i.organization_id JOIN vehicle_kit_requirement r
 ON r.id=NEW.kit_requirement_id AND r.organization_id=i.organization_id JOIN compartment c
 ON c.id=r.compartment_id AND c.organization_id=i.organization_id
 WHERE i.id=NEW.inspection_id AND i.organization_id=NEW.organization_id
 AND i.command_id=NEW.command_id AND i.recorded_at=NEW.recorded_at
 AND e.kit_id IS NULL AND e.vehicle_id=c.vehicle_id AND e.compartment_slot_id=c.stable_slot_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal kit count scope mismatch'; END IF;IF NEW.check_record_id IS NULL OR NOT EXISTS
 (SELECT 1 FROM seal_inspection i LEFT JOIN command_receipt start ON start.id=i.start_receipt_id
 JOIN seal_event e ON e.id=i.reseal_id JOIN check_record c ON c.id=NEW.check_record_id
 JOIN check_record root ON root.id=c.root_check_id
 WHERE i.id=NEW.inspection_id AND i.organization_id=NEW.organization_id
 AND c.organization_id=NEW.organization_id
 AND root.organization_id=NEW.organization_id AND root.actor_user_id=NEW.actor_user_id
 AND c.actor_user_id=NEW.actor_user_id AND c.vehicle_id=e.vehicle_id
 AND c.kit_requirement_id=NEW.kit_requirement_id AND c.quantity=NEW.count
 AND c.outcome IN ('PASSED','FAILED') AND ((e.paper_entry_batch_id IS NULL AND start.organization_id=NEW.organization_id AND start.actor_user_id=NEW.actor_user_id AND start.command_type='SEAL_INSPECTION_START' AND start.recorded_at<root.recorded_at AND c.paper_entry_batch_id IS NULL) OR (e.paper_entry_batch_id IS NOT NULL AND i.start_receipt_id IS NULL AND c.paper_entry_batch_id=e.paper_entry_batch_id AND root.paper_entry_batch_id=e.paper_entry_batch_id))
 AND c.recorded_at<=NEW.recorded_at
 AND NOT EXISTS (SELECT 1 FROM check_event invalidation
  WHERE invalidation.organization_id=NEW.organization_id AND invalidation.root_check_id=c.root_check_id
  AND invalidation.event_type='INVALIDATION' AND invalidation.recorded_at<=NEW.recorded_at)
 AND NOT EXISTS (SELECT 1 FROM check_record successor
  WHERE successor.organization_id=NEW.organization_id AND successor.predecessor_check_id=c.id
  AND successor.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal kit count needs fresh check'; END IF;
END""",
    "cya_seal_inspection_kit_count_bu": "CREATE TRIGGER cya_seal_inspection_kit_count_bu BEFORE UPDATE ON `seal_inspection_kit_count` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_kit_instance_bd": "CREATE TRIGGER cya_seal_inspection_kit_instance_bd BEFORE DELETE ON `seal_inspection_kit_instance` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_kit_instance_bi": r"""CREATE TRIGGER cya_seal_inspection_kit_instance_bi BEFORE INSERT ON `seal_inspection_kit_instance`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM seal_inspection_kit_count c
 JOIN vehicle_kit_requirement r ON r.id=c.kit_requirement_id AND r.organization_id=c.organization_id
 JOIN seal_inspection i ON i.id=c.inspection_id AND i.organization_id=c.organization_id
 JOIN seal_event e ON e.id=i.reseal_id AND e.organization_id=i.organization_id
 JOIN kit_instance_definition d ON d.kit_id=NEW.kit_id AND d.organization_id=c.organization_id
 AND d.definition_id=r.definition_id
 JOIN kit_assignment_event a ON a.id=NEW.assignment_id AND a.organization_id=c.organization_id
 JOIN compartment p ON p.id=a.compartment_id AND p.organization_id=a.organization_id
 WHERE c.id=NEW.kit_count_id AND c.organization_id=NEW.organization_id
 AND c.command_id=NEW.command_id AND c.recorded_at=NEW.recorded_at
 AND a.kit_id=NEW.kit_id AND a.active=1 AND a.effective_at <= COALESCE(e.performed_at,NEW.recorded_at)
 AND a.vehicle_id=e.vehicle_id AND p.stable_slot_id=e.compartment_slot_id
 AND NOT EXISTS (SELECT 1 FROM kit_assignment_event newer WHERE newer.kit_id=a.kit_id
 AND newer.organization_id=a.organization_id AND newer.sequence>a.sequence
 AND newer.effective_at<=COALESCE(e.performed_at,NEW.recorded_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal counted kit mismatch'; END IF;
END""",
    "cya_seal_inspection_kit_instance_bu": "CREATE TRIGGER cya_seal_inspection_kit_instance_bu BEFORE UPDATE ON `seal_inspection_kit_instance` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_kit_presence_bd": "CREATE TRIGGER cya_seal_inspection_kit_presence_bd BEFORE DELETE ON `seal_inspection_kit_presence` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_kit_presence_bi": r"""CREATE TRIGGER cya_seal_inspection_kit_presence_bi BEFORE INSERT ON `seal_inspection_kit_presence`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='SEAL_RESEAL')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (
 SELECT 1 FROM seal_inspection i JOIN seal_event subject
 ON subject.id=i.reseal_id AND subject.organization_id=i.organization_id
 LEFT JOIN command_receipt started ON started.id=i.start_receipt_id
 JOIN kit_assignment_event a ON a.id=NEW.assignment_id
 JOIN kit_instance_definition kd ON kd.kit_id=a.kit_id AND kd.organization_id=a.organization_id
 JOIN kit_definition d ON d.id=kd.definition_id AND d.organization_id=kd.organization_id
 JOIN compartment c ON c.id=a.compartment_id AND c.organization_id=a.organization_id
 JOIN check_record check_row ON check_row.id=NEW.check_record_id
 JOIN check_record root ON root.id=check_row.root_check_id
 WHERE i.id=NEW.inspection_id AND i.organization_id=NEW.organization_id
 AND subject.vehicle_id=a.vehicle_id AND a.organization_id=NEW.organization_id
 AND a.kit_id=NEW.kit_id AND a.active=1 AND a.compartment_id IS NOT NULL
 AND a.effective_at<=COALESCE(subject.performed_at,NEW.recorded_at) AND a.recorded_at<=NEW.recorded_at
 AND d.presence_item_id=NEW.item_id
 AND (subject.kit_id=NEW.kit_id OR (subject.kit_id IS NULL
  AND c.stable_slot_id=subject.compartment_slot_id))
 AND NOT EXISTS (SELECT 1 FROM kit_assignment_event newer
  WHERE newer.organization_id=a.organization_id AND newer.kit_id=a.kit_id
  AND newer.sequence>a.sequence AND newer.effective_at<=COALESCE(subject.performed_at,NEW.recorded_at))
 AND ((subject.paper_entry_batch_id IS NULL AND started.organization_id=NEW.organization_id AND started.actor_user_id=NEW.actor_user_id AND started.command_type='SEAL_INSPECTION_START' AND started.recorded_at<root.recorded_at AND check_row.paper_entry_batch_id IS NULL) OR (subject.paper_entry_batch_id IS NOT NULL AND i.start_receipt_id IS NULL AND check_row.paper_entry_batch_id=subject.paper_entry_batch_id AND root.paper_entry_batch_id=subject.paper_entry_batch_id))
 AND check_row.organization_id=NEW.organization_id AND check_row.actor_user_id=NEW.actor_user_id
 AND root.organization_id=NEW.organization_id AND root.actor_user_id=NEW.actor_user_id
 AND check_row.vehicle_id=subject.vehicle_id AND check_row.item_id=NEW.item_id
 AND check_row.kit_id=NEW.kit_id AND check_row.kit_assignment_event_id=NEW.assignment_id
 AND check_row.kit_presence=1 AND check_row.kit_requirement_id IS NULL
 AND check_row.quantity=NEW.count
 AND ((NEW.count=1 AND check_row.outcome='PASSED') OR
      (NEW.count=0 AND check_row.outcome='FAILED'))
 AND check_row.recorded_at<=NEW.recorded_at
 AND NOT EXISTS (SELECT 1 FROM check_event invalidation
  WHERE invalidation.organization_id=NEW.organization_id
  AND invalidation.root_check_id=check_row.root_check_id
  AND invalidation.event_type='INVALIDATION' AND invalidation.recorded_at<=NEW.recorded_at)
 AND NOT EXISTS (SELECT 1 FROM check_record successor
  WHERE successor.organization_id=NEW.organization_id
  AND successor.predecessor_check_id=check_row.id AND successor.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal kit presence needs a fresh matching check'; END IF;
END""",
    "cya_seal_inspection_kit_presence_bu": "CREATE TRIGGER cya_seal_inspection_kit_presence_bu BEFORE UPDATE ON `seal_inspection_kit_presence` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_kit_verification_bd": "CREATE TRIGGER cya_seal_inspection_kit_verification_bd BEFORE DELETE ON `seal_inspection_kit_verification` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_kit_verification_bi": r"""CREATE TRIGGER cya_seal_inspection_kit_verification_bi BEFORE INSERT ON `seal_inspection_kit_verification`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM seal_inspection i
 JOIN seal_event cabinet ON cabinet.id=i.reseal_id AND cabinet.organization_id=i.organization_id
 JOIN seal_substitution s ON s.id=NEW.substitution_id AND s.organization_id=i.organization_id
 JOIN seal_event kit ON kit.id=s.seal_event_id AND kit.organization_id=s.organization_id
 WHERE i.id=NEW.inspection_id AND i.organization_id=NEW.organization_id
 AND i.command_id=NEW.command_id AND i.recorded_at=NEW.recorded_at
 AND cabinet.kit_id IS NULL AND kit.kit_id=NEW.kit_id AND s.vehicle_id=cabinet.vehicle_id
 AND s.recorded_at<=NEW.recorded_at AND s.performed_at IS NULL AND cabinet.performed_at IS NULL
 AND (i.break_event_id IS NULL OR s.recorded_at >=
  (SELECT b.recorded_at FROM seal_event b WHERE b.id=i.break_event_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'nested kit verification mismatch'; END IF;
END""",
    "cya_seal_inspection_kit_verification_bu": "CREATE TRIGGER cya_seal_inspection_kit_verification_bu BEFORE UPDATE ON `seal_inspection_kit_verification` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_obligation_bd": "CREATE TRIGGER cya_seal_inspection_obligation_bd BEFORE DELETE ON `seal_inspection_obligation` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_inspection_obligation_bi": r"""CREATE TRIGGER cya_seal_inspection_obligation_bi BEFORE INSERT ON `seal_inspection_obligation`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM seal_inspection_item item
 JOIN seal_inspection inspection ON inspection.id=item.inspection_id
 AND inspection.organization_id=item.organization_id
 JOIN seal_event ev ON ev.id=inspection.reseal_id
 AND ev.organization_id=inspection.organization_id
 JOIN obligation ob ON ob.id=NEW.obligation_id
 AND ob.organization_id=item.organization_id
 WHERE item.id=NEW.inspection_item_id AND item.organization_id=NEW.organization_id
 AND item.command_id=NEW.command_id AND item.recorded_at=NEW.recorded_at
 AND ob.vehicle_id=ev.vehicle_id AND ob.item_id=item.item_id
 AND (item.item_requirement_version_id IS NULL AND ob.kit_key=COALESCE(item.kit_id,'00000000-0000-0000-0000-000000000000') OR item.item_requirement_version_id IS NOT NULL AND item.kit_id IS NULL AND (ob.kit_key=(SELECT iv.requirement_id FROM vehicle_item_requirement_version iv WHERE iv.id=item.item_requirement_version_id) OR ob.kit_key='00000000-0000-0000-0000-000000000000' AND COALESCE(ev.performed_at,NEW.recorded_at)<=ob.late_limit_at AND EXISTS (SELECT 1 FROM requirement_version ov JOIN vehicle_item_requirement_version iv ON iv.id=item.item_requirement_version_id WHERE ov.id=ob.requirement_version_id AND ov.item_def_id IS NOT NULL AND iv.requirement_id=(SELECT m.requirement_id FROM item_requirement_map m WHERE m.item_def_id=ov.item_def_id))))
 AND (ob.routine=0 AND ob.recorded_at<=NEW.recorded_at OR EXISTS
  (SELECT 1 FROM obligation_selection s WHERE s.organization_id=ob.organization_id
   AND s.vehicle_id=ob.vehicle_id AND s.item_id=ob.item_id
   AND s.kit_key=ob.kit_key AND s.due_at=ob.due_at
   AND s.selected_obligation_id=ob.id AND s.recorded_at<=NEW.recorded_at
   AND s.sequence=(SELECT MAX(x.sequence) FROM obligation_selection x
    WHERE x.organization_id=s.organization_id AND x.vehicle_id=s.vehicle_id
    AND x.item_id=s.item_id AND x.kit_key=s.kit_key AND x.due_at=s.due_at
    AND x.recorded_at<=NEW.recorded_at))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal inspection obligation scope mismatch'; END IF;
IF NEW.ordinal=0 AND EXISTS (SELECT 1 FROM seal_inspection_obligation prior
 WHERE prior.inspection_item_id=NEW.inspection_item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'primary inspection link must be first'; END IF;
IF NEW.ordinal>0 AND NOT EXISTS (SELECT 1 FROM seal_inspection_obligation primary_link
 JOIN obligation primary_ob ON primary_ob.id=primary_link.obligation_id
 JOIN obligation target_ob ON target_ob.id=NEW.obligation_id
 JOIN shared_satisfaction_rule rule ON rule.id=NEW.shared_rule_id
 JOIN shared_satisfaction_rule_member member ON member.rule_id=rule.id
 AND member.organization_id=NEW.organization_id
 AND member.source_requirement_version_id=primary_ob.requirement_version_id
 AND member.additional_requirement_version_id=target_ob.requirement_version_id
 WHERE primary_link.inspection_item_id=NEW.inspection_item_id AND primary_link.ordinal=0
 AND primary_link.organization_id=NEW.organization_id AND rule.organization_id=NEW.organization_id
 AND rule.effective_at<=NEW.recorded_at AND rule.recorded_at<=NEW.recorded_at
 AND rule.id=(SELECT r.id FROM shared_satisfaction_rule r
  WHERE r.organization_id=NEW.organization_id AND r.effective_at<=NEW.recorded_at
  AND r.recorded_at<=NEW.recorded_at ORDER BY r.effective_at DESC,r.revision DESC,r.id DESC LIMIT 1))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal inspection shared rule mismatch'; END IF;
IF EXISTS (SELECT 1 FROM seal_inspection_item item JOIN seal_inspection i
 ON i.id=item.inspection_id JOIN seal_event ev ON ev.id=i.reseal_id
 JOIN obligation o ON o.id=NEW.obligation_id
 WHERE item.id=NEW.inspection_item_id AND ev.performed_at IS NOT NULL
 AND NOT (o.early_at<=ev.performed_at AND (ev.performed_at<=o.grace_at
  OR (NEW.late_eligible=1 AND o.late_limit_at IS NOT NULL AND ev.performed_at<=o.late_limit_at))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal inspection link outside the obligation window'; END IF;
END""",
    "cya_seal_inspection_obligation_bu": "CREATE TRIGGER cya_seal_inspection_obligation_bu BEFORE UPDATE ON `seal_inspection_obligation` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_substitution_bd": "CREATE TRIGGER cya_seal_substitution_bd BEFORE DELETE ON `seal_substitution` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_substitution_bi": r"""CREATE TRIGGER cya_seal_substitution_bi BEFORE INSERT ON `seal_substitution`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_SUBSTITUTE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM seal_event e WHERE e.id=NEW.seal_event_id
 AND e.organization_id=NEW.organization_id AND e.event_type='RESEAL'
 AND e.recorded_at <= NEW.recorded_at AND BINARY e.marking=BINARY NEW.entered_marking)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal substitution requires reseal'; END IF;
IF (NEW.paper_entry_batch_id IS NULL) <> (NEW.performed_at IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal record needs its batch and performance time'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND (NEW.performed_at>NEW.recorded_at
 OR NOT EXISTS (SELECT 1 FROM paper_entry_batch b WHERE b.id=NEW.paper_entry_batch_id
  AND b.organization_id=NEW.organization_id AND b.vehicle_id=NEW.vehicle_id
  AND b.actor_user_id=NEW.actor_user_id AND b.performed_at=NEW.performed_at
  AND b.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal record does not match its batch'; END IF;
IF NEW.performed_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM seal_event e
 WHERE e.id=NEW.seal_event_id AND COALESCE(e.performed_at,e.recorded_at)<=NEW.performed_at
 AND NOT EXISTS (SELECT 1 FROM seal_event later WHERE later.organization_id=e.organization_id
  AND later.kit_id<=>e.kit_id AND (e.kit_id IS NOT NULL OR (later.vehicle_id=e.vehicle_id AND later.compartment_slot_id=e.compartment_slot_id)) AND later.sequence>e.sequence
  AND later.event_type IN ('BREAK','RESEAL','AUDIT_REQUEST')
  AND COALESCE(later.performed_at,later.recorded_at)<=NEW.performed_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal substitution needs the seal intact then'; END IF;
IF NEW.paper_entry_batch_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM paper_entry_invalidation_event i WHERE i.batch_id=NEW.paper_entry_batch_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper entry batch is invalidated'; END IF;
IF EXISTS (SELECT 1 FROM seal_event e JOIN paper_entry_invalidation_event i
 ON i.batch_id=e.paper_entry_batch_id WHERE e.id=NEW.seal_event_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal substitution relies on an invalidated paper reseal'; END IF;
END""",
    "cya_seal_substitution_bu": "CREATE TRIGGER cya_seal_substitution_bu BEFORE UPDATE ON `seal_substitution` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_substitution_obligation_bd": "CREATE TRIGGER cya_seal_substitution_obligation_bd BEFORE DELETE ON `seal_substitution_obligation` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_seal_substitution_obligation_bi": r"""CREATE TRIGGER cya_seal_substitution_obligation_bi BEFORE INSERT ON `seal_substitution_obligation`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('SEAL_SUBSTITUTE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal evidence receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM seal_substitution s JOIN obligation o
 ON o.organization_id=s.organization_id AND o.vehicle_id=s.vehicle_id JOIN seal_event e
 ON e.id=s.seal_event_id AND e.organization_id=s.organization_id
 WHERE s.id=NEW.substitution_id AND o.id=NEW.obligation_id
 AND (NEW.conditional_rule_id IS NULL OR EXISTS (SELECT 1 FROM conditional_rule r
  WHERE r.id=NEW.conditional_rule_id AND r.organization_id=NEW.organization_id
  AND r.rule_type='SEAL_SUBSTITUTION' AND r.effective_at<=NEW.recorded_at
  AND r.recorded_at<=NEW.recorded_at)) AND s.organization_id=NEW.organization_id
 AND (e.kit_id IS NULL OR o.kit_instance_id=e.kit_id)
 AND o.item_id=NEW.item_id AND o.kit_key=NEW.kit_key
 AND s.command_id=NEW.command_id AND s.recorded_at=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal substitution link mismatch'; END IF;
IF NEW.ordinal>0 AND NOT EXISTS (SELECT 1 FROM seal_substitution_obligation primary_link
 JOIN obligation primary_ob ON primary_ob.id=primary_link.obligation_id
 JOIN obligation target_ob ON target_ob.id=NEW.obligation_id
 JOIN shared_satisfaction_rule_member member ON member.rule_id=NEW.shared_rule_id
 AND member.organization_id=NEW.organization_id
 AND member.source_requirement_version_id=primary_ob.requirement_version_id
 AND member.additional_requirement_version_id=target_ob.requirement_version_id
 WHERE primary_link.substitution_id=NEW.substitution_id AND primary_link.item_id=NEW.item_id
 AND primary_link.kit_key=NEW.kit_key AND primary_link.ordinal=0
 AND primary_link.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal shared rule mismatch'; END IF;
IF EXISTS (SELECT 1 FROM seal_substitution s JOIN obligation o ON o.id=NEW.obligation_id
 WHERE s.id=NEW.substitution_id AND s.performed_at IS NOT NULL
 AND NOT (o.early_at<=s.performed_at AND (s.performed_at<=o.grace_at
  OR (NEW.late_eligible=1 AND o.late_limit_at IS NOT NULL AND s.performed_at<=o.late_limit_at))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'paper seal link outside the obligation window'; END IF;
END""",
    "cya_seal_substitution_obligation_bu": "CREATE TRIGGER cya_seal_substitution_obligation_bu BEFORE UPDATE ON `seal_substitution_obligation` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_seals's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_seals").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_seals while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_checks", "0002_initial"),
        ("cya_conditions", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_kits", "0001_initial"),
        ("cya_obligations", "0001_initial"),
        ("cya_paper", "0001_initial"),
        ("cya_seals", "0001_initial"),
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
