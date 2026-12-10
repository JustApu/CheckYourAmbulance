"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: keys, organization-pair foreign keys, the removal of single-column indexes
the composite keys cover, CHECK constraints, and triggers. They were copied from a database
migrated through the old chain, and a database built from the new migrations was compared with it
(the PR for #501 records the comparison). The SPEC and design notes cited in the old migrations
still describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, index, statement)
KEYS = [
    (
        "item_requirement_cutover",
        "cya_ix_642c1b5976ff51327cb1",
        "CREATE INDEX `cya_ix_642c1b5976ff51327cb1` ON `item_requirement_cutover` (`organization_id`,`actor_user_id`)",
    ),
    (
        "item_requirement_cutover",
        "cya_ix_76aad2481ad0766bb9f5",
        "CREATE INDEX `cya_ix_76aad2481ad0766bb9f5` ON `item_requirement_cutover` (`organization_id`,`command_id`)",
    ),
    (
        "item_requirement_map",
        "cya_ix_35155582cf12bc3bdff2",
        "CREATE INDEX `cya_ix_35155582cf12bc3bdff2` ON `item_requirement_map` (`organization_id`,`vehicle_id`)",
    ),
    (
        "item_requirement_map",
        "cya_ix_85cbd7b2800bbc6fc7db",
        "CREATE INDEX `cya_ix_85cbd7b2800bbc6fc7db` ON `item_requirement_map` (`organization_id`,`requirement_version_id`)",
    ),
    (
        "item_requirement_map",
        "cya_ix_91644f49183df2d6d5b4",
        "CREATE INDEX `cya_ix_91644f49183df2d6d5b4` ON `item_requirement_map` (`organization_id`,`checklist_version_id`)",
    ),
    (
        "item_requirement_map",
        "cya_ix_bb5b25db318d5c233f09",
        "CREATE INDEX `cya_ix_bb5b25db318d5c233f09` ON `item_requirement_map` (`organization_id`,`requirement_id`)",
    ),
    (
        "item_requirement_map",
        "cya_ix_d51c95507db419e99911",
        "CREATE INDEX `cya_ix_d51c95507db419e99911` ON `item_requirement_map` (`organization_id`,`actor_user_id`)",
    ),
    (
        "item_requirement_map",
        "cya_ix_d56ae5f1f6028aa6c0c5",
        "CREATE INDEX `cya_ix_d56ae5f1f6028aa6c0c5` ON `item_requirement_map` (`organization_id`,`item_def_id`)",
    ),
    (
        "item_requirement_map",
        "cya_ix_e1a4eaad8033be38887e",
        "CREATE INDEX `cya_ix_e1a4eaad8033be38887e` ON `item_requirement_map` (`organization_id`,`command_id`)",
    ),
    (
        "vehicle_item_requirement",
        "cya_ix_07e89e4dd10c66f5c8dc",
        "CREATE INDEX `cya_ix_07e89e4dd10c66f5c8dc` ON `vehicle_item_requirement` (`organization_id`,`actor_user_id`)",
    ),
    (
        "vehicle_item_requirement",
        "cya_ix_20ac51d7feb4408de715",
        "CREATE INDEX `cya_ix_20ac51d7feb4408de715` ON `vehicle_item_requirement` (`organization_id`,`item_id`)",
    ),
    (
        "vehicle_item_requirement",
        "cya_ix_7b3b6308fb6bc4fa435b",
        "CREATE INDEX `cya_ix_7b3b6308fb6bc4fa435b` ON `vehicle_item_requirement` (`organization_id`,`vehicle_id`)",
    ),
    (
        "vehicle_item_requirement",
        "cya_ix_9f5ab007c781a550a375",
        "CREATE INDEX `cya_ix_9f5ab007c781a550a375` ON `vehicle_item_requirement` (`organization_id`,`command_id`)",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_ix_05572d8e8c36f71d81d9",
        "CREATE INDEX `cya_ix_05572d8e8c36f71d81d9` ON `vehicle_item_requirement_version` (`organization_id`,`vehicle_id`)",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_ix_0761ee315e09445148d6",
        "CREATE INDEX `cya_ix_0761ee315e09445148d6` ON `vehicle_item_requirement_version` (`organization_id`,`command_id`)",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_ix_560d97b8dc788c98861b",
        "CREATE INDEX `cya_ix_560d97b8dc788c98861b` ON `vehicle_item_requirement_version` (`organization_id`,`item_id`)",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_ix_7882871e4f189b255d1d",
        "CREATE INDEX `cya_ix_7882871e4f189b255d1d` ON `vehicle_item_requirement_version` (`organization_id`,`compartment_id`)",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_ix_9f45b3564befa2c69eb6",
        "CREATE INDEX `cya_ix_9f45b3564befa2c69eb6` ON `vehicle_item_requirement_version` (`vehicle_id`,`item_id`,`requirement_id`)",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_ix_ab4c4dc3dbc18d0d0df8",
        "CREATE INDEX `cya_ix_ab4c4dc3dbc18d0d0df8` ON `vehicle_item_requirement_version` (`organization_id`,`system_id`)",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_ix_c37c8794208e0175682f",
        "CREATE INDEX `cya_ix_c37c8794208e0175682f` ON `vehicle_item_requirement_version` (`organization_id`,`actor_user_id`)",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_ix_fb89f2bed07d9d712c3e",
        "CREATE INDEX `cya_ix_fb89f2bed07d9d712c3e` ON `vehicle_item_requirement_version` (`organization_id`,`requirement_id`)",
    ),
]

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "checklist_cutover",
        "cya_chk_cutover_actor_org_fk",
        "ALTER TABLE `checklist_cutover` ADD CONSTRAINT `cya_chk_cutover_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_cutover",
        "cya_chk_cutover_command_org_fk",
        "ALTER TABLE `checklist_cutover` ADD CONSTRAINT `cya_chk_cutover_command_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_item_def",
        "cya_chk_itemdef_compartment_org_fk",
        "ALTER TABLE `checklist_item_def` ADD CONSTRAINT `cya_chk_itemdef_compartment_org_fk` FOREIGN KEY (organization_id,compartment_id) REFERENCES `compartment` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_item_def",
        "cya_chk_itemdef_item_org_fk",
        "ALTER TABLE `checklist_item_def` ADD CONSTRAINT `cya_chk_itemdef_item_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_item_def",
        "cya_chk_itemdef_kit_org_fk",
        "ALTER TABLE `checklist_item_def` ADD CONSTRAINT `cya_chk_itemdef_kit_org_fk` FOREIGN KEY (organization_id,kit_id) REFERENCES `kit_instance` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_item_def",
        "cya_chk_itemdef_override_org_fk",
        "ALTER TABLE `checklist_item_def` ADD CONSTRAINT `cya_chk_itemdef_override_org_fk` FOREIGN KEY (organization_id,override_version_id) REFERENCES `vehicle_override_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_item_def",
        "cya_chk_itemdef_system_org_fk",
        "ALTER TABLE `checklist_item_def` ADD CONSTRAINT `cya_chk_itemdef_system_org_fk` FOREIGN KEY (organization_id,system_id) REFERENCES `vehicle_system` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_item_def",
        "cya_chk_itemdef_version_org_fk",
        "ALTER TABLE `checklist_item_def` ADD CONSTRAINT `cya_chk_itemdef_version_org_fk` FOREIGN KEY (organization_id,checklist_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_publication",
        "cya_chk_publication_actor_org_fk",
        "ALTER TABLE `checklist_publication` ADD CONSTRAINT `cya_chk_publication_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_publication",
        "cya_chk_publication_command_org_fk",
        "ALTER TABLE `checklist_publication` ADD CONSTRAINT `cya_chk_publication_command_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_publication",
        "cya_chk_publication_override_org_fk",
        "ALTER TABLE `checklist_publication` ADD CONSTRAINT `cya_chk_publication_override_org_fk` FOREIGN KEY (organization_id,override_version_id) REFERENCES `vehicle_override_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_publication",
        "cya_chk_publication_version_org_fk",
        "ALTER TABLE `checklist_publication` ADD CONSTRAINT `cya_chk_publication_version_org_fk` FOREIGN KEY (organization_id,checklist_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_template",
        "cya_chk_template_vehicle_org_fk",
        "ALTER TABLE `checklist_template` ADD CONSTRAINT `cya_chk_template_vehicle_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "checklist_version",
        "cya_chk_version_template_org_fk",
        "ALTER TABLE `checklist_version` ADD CONSTRAINT `cya_chk_version_template_org_fk` FOREIGN KEY (organization_id,template_id) REFERENCES `checklist_template` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "compartment",
        "cya_chk_compartment_vehicle_org_fk",
        "ALTER TABLE `compartment` ADD CONSTRAINT `cya_chk_compartment_vehicle_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_requirement_cutover",
        "cya_item_requirement_cutover_actor_user_id_org_fk",
        "ALTER TABLE `item_requirement_cutover` ADD CONSTRAINT `cya_item_requirement_cutover_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_requirement_cutover",
        "cya_item_requirement_cutover_command_id_org_fk",
        "ALTER TABLE `item_requirement_cutover` ADD CONSTRAINT `cya_item_requirement_cutover_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_requirement_map",
        "cya_item_requirement_map_actor_user_id_org_fk",
        "ALTER TABLE `item_requirement_map` ADD CONSTRAINT `cya_item_requirement_map_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_requirement_map",
        "cya_item_requirement_map_checklist_version_id_org_fk",
        "ALTER TABLE `item_requirement_map` ADD CONSTRAINT `cya_item_requirement_map_checklist_version_id_org_fk` FOREIGN KEY (organization_id,checklist_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_requirement_map",
        "cya_item_requirement_map_command_id_org_fk",
        "ALTER TABLE `item_requirement_map` ADD CONSTRAINT `cya_item_requirement_map_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_requirement_map",
        "cya_item_requirement_map_item_def_id_org_fk",
        "ALTER TABLE `item_requirement_map` ADD CONSTRAINT `cya_item_requirement_map_item_def_id_org_fk` FOREIGN KEY (organization_id,item_def_id) REFERENCES `checklist_item_def` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_requirement_map",
        "cya_item_requirement_map_requirement_id_org_fk",
        "ALTER TABLE `item_requirement_map` ADD CONSTRAINT `cya_item_requirement_map_requirement_id_org_fk` FOREIGN KEY (organization_id,requirement_id) REFERENCES `vehicle_item_requirement` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_requirement_map",
        "cya_item_requirement_map_requirement_version_id_org_fk",
        "ALTER TABLE `item_requirement_map` ADD CONSTRAINT `cya_item_requirement_map_requirement_version_id_org_fk` FOREIGN KEY (organization_id,requirement_version_id) REFERENCES `vehicle_item_requirement_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "item_requirement_map",
        "cya_item_requirement_map_vehicle_id_org_fk",
        "ALTER TABLE `item_requirement_map` ADD CONSTRAINT `cya_item_requirement_map_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_instance",
        "cya_chk_kit_compartment_org_fk",
        "ALTER TABLE `kit_instance` ADD CONSTRAINT `cya_chk_kit_compartment_org_fk` FOREIGN KEY (organization_id,compartment_id) REFERENCES `compartment` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_instance",
        "cya_chk_kit_slot_vehicle_fk",
        "ALTER TABLE `kit_instance` ADD CONSTRAINT `cya_chk_kit_slot_vehicle_fk` FOREIGN KEY (vehicle_id,compartment_id) REFERENCES `compartment` (vehicle_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "kit_instance",
        "cya_chk_kit_vehicle_org_fk",
        "ALTER TABLE `kit_instance` ADD CONSTRAINT `cya_chk_kit_vehicle_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_checklist_map",
        "cya_legacy_checklist_map_actor_user_id_org_fk",
        "ALTER TABLE `legacy_checklist_map` ADD CONSTRAINT `cya_legacy_checklist_map_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_checklist_map",
        "cya_legacy_checklist_map_checklist_id_org_fk",
        "ALTER TABLE `legacy_checklist_map` ADD CONSTRAINT `cya_legacy_checklist_map_checklist_id_org_fk` FOREIGN KEY (organization_id,checklist_id) REFERENCES `checklist_template` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_checklist_map",
        "cya_legacy_checklist_map_command_id_org_fk",
        "ALTER TABLE `legacy_checklist_map` ADD CONSTRAINT `cya_legacy_checklist_map_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_checklist_map",
        "cya_legacy_checklist_map_legacy_template_id_org_fk",
        "ALTER TABLE `legacy_checklist_map` ADD CONSTRAINT `cya_legacy_checklist_map_legacy_template_id_org_fk` FOREIGN KEY (organization_id,legacy_template_id) REFERENCES `checklist_template` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_checklist_map",
        "cya_legacy_checklist_map_owner_fk",
        "ALTER TABLE `legacy_checklist_map` ADD CONSTRAINT `cya_legacy_checklist_map_owner_fk` FOREIGN KEY (vehicle_id,checklist_id) REFERENCES `checklist_template` (vehicle_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_checklist_map",
        "cya_legacy_checklist_map_vehicle_id_org_fk",
        "ALTER TABLE `legacy_checklist_map` ADD CONSTRAINT `cya_legacy_checklist_map_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_item_def_map",
        "cya_legacy_item_def_map_actor_user_id_org_fk",
        "ALTER TABLE `legacy_item_def_map` ADD CONSTRAINT `cya_legacy_item_def_map_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_item_def_map",
        "cya_legacy_item_def_map_command_id_org_fk",
        "ALTER TABLE `legacy_item_def_map` ADD CONSTRAINT `cya_legacy_item_def_map_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_item_def_map",
        "cya_legacy_item_def_map_item_def_id_org_fk",
        "ALTER TABLE `legacy_item_def_map` ADD CONSTRAINT `cya_legacy_item_def_map_item_def_id_org_fk` FOREIGN KEY (organization_id,item_def_id) REFERENCES `checklist_item_def` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_item_def_map",
        "cya_legacy_item_def_map_legacy_item_def_id_org_fk",
        "ALTER TABLE `legacy_item_def_map` ADD CONSTRAINT `cya_legacy_item_def_map_legacy_item_def_id_org_fk` FOREIGN KEY (organization_id,legacy_item_def_id) REFERENCES `checklist_item_def` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_position_map",
        "cya_legacy_position_map_actor_user_id_org_fk",
        "ALTER TABLE `legacy_position_map` ADD CONSTRAINT `cya_legacy_position_map_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_position_map",
        "cya_legacy_position_map_command_id_org_fk",
        "ALTER TABLE `legacy_position_map` ADD CONSTRAINT `cya_legacy_position_map_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_position_map",
        "cya_legacy_position_map_vehicle_id_org_fk",
        "ALTER TABLE `legacy_position_map` ADD CONSTRAINT `cya_legacy_position_map_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_version_map",
        "cya_legacy_version_map_actor_user_id_org_fk",
        "ALTER TABLE `legacy_version_map` ADD CONSTRAINT `cya_legacy_version_map_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_version_map",
        "cya_legacy_version_map_checklist_version_id_org_fk",
        "ALTER TABLE `legacy_version_map` ADD CONSTRAINT `cya_legacy_version_map_checklist_version_id_org_fk` FOREIGN KEY (organization_id,checklist_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_version_map",
        "cya_legacy_version_map_command_id_org_fk",
        "ALTER TABLE `legacy_version_map` ADD CONSTRAINT `cya_legacy_version_map_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_version_map",
        "cya_legacy_version_map_legacy_override_version_id_org_fk",
        "ALTER TABLE `legacy_version_map` ADD CONSTRAINT `cya_legacy_version_map_legacy_override_version_id_org_fk` FOREIGN KEY (organization_id,legacy_override_version_id) REFERENCES `vehicle_override_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "legacy_version_map",
        "cya_legacy_version_map_legacy_template_version_id_org_fk",
        "ALTER TABLE `legacy_version_map` ADD CONSTRAINT `cya_legacy_version_map_legacy_template_version_id_org_fk` FOREIGN KEY (organization_id,legacy_template_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stocking_deviation",
        "cya_chk_deviation_approver_org_fk",
        "ALTER TABLE `stocking_deviation` ADD CONSTRAINT `cya_chk_deviation_approver_org_fk` FOREIGN KEY (organization_id,approver_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stocking_deviation",
        "cya_chk_deviation_command_org_fk",
        "ALTER TABLE `stocking_deviation` ADD CONSTRAINT `cya_chk_deviation_command_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stocking_deviation",
        "cya_chk_deviation_item_org_fk",
        "ALTER TABLE `stocking_deviation` ADD CONSTRAINT `cya_chk_deviation_item_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stocking_deviation",
        "cya_chk_deviation_prior_org_fk",
        "ALTER TABLE `stocking_deviation` ADD CONSTRAINT `cya_chk_deviation_prior_org_fk` FOREIGN KEY (organization_id,prior_revision_id) REFERENCES `stocking_deviation` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stocking_deviation",
        "cya_chk_deviation_vehicle_org_fk",
        "ALTER TABLE `stocking_deviation` ADD CONSTRAINT `cya_chk_deviation_vehicle_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement",
        "cya_vehicle_item_requirement_actor_user_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement` ADD CONSTRAINT `cya_vehicle_item_requirement_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement",
        "cya_vehicle_item_requirement_command_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement` ADD CONSTRAINT `cya_vehicle_item_requirement_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement",
        "cya_vehicle_item_requirement_item_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement` ADD CONSTRAINT `cya_vehicle_item_requirement_item_id_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement",
        "cya_vehicle_item_requirement_vehicle_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement` ADD CONSTRAINT `cya_vehicle_item_requirement_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_actor_user_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement_version` ADD CONSTRAINT `cya_vehicle_item_requirement_version_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_command_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement_version` ADD CONSTRAINT `cya_vehicle_item_requirement_version_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_compartment_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement_version` ADD CONSTRAINT `cya_vehicle_item_requirement_version_compartment_id_org_fk` FOREIGN KEY (organization_id,compartment_id) REFERENCES `compartment` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_item_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement_version` ADD CONSTRAINT `cya_vehicle_item_requirement_version_item_id_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_requirement_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement_version` ADD CONSTRAINT `cya_vehicle_item_requirement_version_requirement_id_org_fk` FOREIGN KEY (organization_id,requirement_id) REFERENCES `vehicle_item_requirement` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_same_fk",
        "ALTER TABLE `vehicle_item_requirement_version` ADD CONSTRAINT `cya_vehicle_item_requirement_version_same_fk` FOREIGN KEY (vehicle_id,item_id,requirement_id) REFERENCES `vehicle_item_requirement` (vehicle_id,item_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_system_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement_version` ADD CONSTRAINT `cya_vehicle_item_requirement_version_system_id_org_fk` FOREIGN KEY (organization_id,system_id) REFERENCES `vehicle_system` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_vehicle_id_org_fk",
        "ALTER TABLE `vehicle_item_requirement_version` ADD CONSTRAINT `cya_vehicle_item_requirement_version_vehicle_id_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_override_item",
        "cya_chk_overrideitem_definition_org_fk",
        "ALTER TABLE `vehicle_override_item` ADD CONSTRAINT `cya_chk_overrideitem_definition_org_fk` FOREIGN KEY (organization_id,definition_id) REFERENCES `checklist_item_def` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_override_item",
        "cya_chk_overrideitem_item_org_fk",
        "ALTER TABLE `vehicle_override_item` ADD CONSTRAINT `cya_chk_overrideitem_item_org_fk` FOREIGN KEY (organization_id,item_id) REFERENCES `item` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_override_item",
        "cya_chk_overrideitem_owner_fk",
        "ALTER TABLE `vehicle_override_item` ADD CONSTRAINT `cya_chk_overrideitem_owner_fk` FOREIGN KEY (override_version_id,definition_id) REFERENCES `checklist_item_def` (override_version_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_override_item",
        "cya_chk_overrideitem_same_item_fk",
        "ALTER TABLE `vehicle_override_item` ADD CONSTRAINT `cya_chk_overrideitem_same_item_fk` FOREIGN KEY (definition_id,item_id) REFERENCES `checklist_item_def` (id,item_id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_override_item",
        "cya_chk_overrideitem_version_org_fk",
        "ALTER TABLE `vehicle_override_item` ADD CONSTRAINT `cya_chk_overrideitem_version_org_fk` FOREIGN KEY (organization_id,override_version_id) REFERENCES `vehicle_override_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_override_version",
        "cya_chk_override_template_version_org_fk",
        "ALTER TABLE `vehicle_override_version` ADD CONSTRAINT `cya_chk_override_template_version_org_fk` FOREIGN KEY (organization_id,template_version_id) REFERENCES `checklist_version` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_override_version",
        "cya_chk_override_vehicle_org_fk",
        "ALTER TABLE `vehicle_override_version` ADD CONSTRAINT `cya_chk_override_vehicle_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "vehicle_system",
        "cya_chk_system_vehicle_org_fk",
        "ALTER TABLE `vehicle_system` ADD CONSTRAINT `cya_chk_system_vehicle_org_fk` FOREIGN KEY (organization_id,vehicle_id) REFERENCES `vehicle` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, index, statement that recreates it): the index InnoDB made for a Django
# single-column foreign key. A composite key above starts with the same column, and
# InnoDB drops such an index itself once that key exists, hence IF EXISTS.
REDUNDANT_INDEXES = [
    (
        "kit_instance",
        "kit_instance_vehicle_id_c40010c1_fk_vehicle_id",
        "CREATE INDEX IF NOT EXISTS `kit_instance_vehicle_id_c40010c1_fk_vehicle_id` ON `kit_instance` (`vehicle_id`)",
    ),
    (
        "vehicle_item_requirement_version",
        "vehicle_item_require_vehicle_id_bd93c9b6_fk_vehicle_i",
        "CREATE INDEX IF NOT EXISTS `vehicle_item_require_vehicle_id_bd93c9b6_fk_vehicle_i` ON `vehicle_item_requirement_version` (`vehicle_id`)",
    ),
    (
        "vehicle_override_item",
        "vehicle_override_ite_definition_id_0fe69959_fk_checklist",
        "CREATE INDEX IF NOT EXISTS `vehicle_override_ite_definition_id_0fe69959_fk_checklist` ON `vehicle_override_item` (`definition_id`)",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "checklist_cutover",
        "cya_chk_checklist_cutover_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "checklist_cutover",
        "cya_chk_checklist_cutover_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "checklist_item_def",
        "cya_chk_checklist_item_def_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "checklist_item_def",
        "cya_chk_itemdef_outcomes",
        'json_type(`allowed_outcomes`) = \'ARRAY\' and json_length(`allowed_outcomes`) between 1 and 3 and json_contains(\'["PASSED","FAILED","UNABLE_TO_INSPECT"]\',`allowed_outcomes`) and json_contains(`allowed_outcomes`,\'"PASSED"\')',
    ),
    (
        "checklist_publication",
        "cya_chk_checklist_publication_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "checklist_publication",
        "cya_chk_publication_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "checklist_template",
        "cya_chk_checklist_template_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "checklist_version",
        "cya_chk_checklist_version_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "compartment",
        "cya_chk_compartment_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "item",
        "cya_chk_item_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "item_requirement_cutover",
        "cya_item_requirement_cutover_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "item_requirement_cutover",
        "cya_item_requirement_cutover_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "item_requirement_map",
        "cya_item_requirement_map_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "item_requirement_map",
        "cya_item_requirement_map_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "kit_instance",
        "cya_chk_kit_instance_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "legacy_checklist_map",
        "cya_legacy_checklist_map_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "legacy_checklist_map",
        "cya_legacy_checklist_map_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "legacy_item_def_map",
        "cya_legacy_item_def_map_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "legacy_item_def_map",
        "cya_legacy_item_def_map_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "legacy_position_map",
        "cya_legacy_position_map_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "legacy_position_map",
        "cya_legacy_position_map_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "legacy_version_map",
        "cya_legacy_version_map_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "legacy_version_map",
        "cya_legacy_version_map_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stocking_deviation",
        "cya_chk_stocking_deviation_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle",
        "cya_chk_vehicle_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_item_requirement",
        "cya_vehicle_item_requirement_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "vehicle_item_requirement",
        "cya_vehicle_item_requirement_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_item_requirement",
        "cya_vehicle_item_requirement_v5",
        "substr(`id`,15,1) = '5' and substr(`id`,20,1) in ('8','9','a','b')",
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_outcomes",
        'json_type(`allowed_outcomes`) = \'ARRAY\' and json_length(`allowed_outcomes`) between 1 and 3 and json_contains(\'["PASSED","FAILED","UNABLE_TO_INSPECT"]\',`allowed_outcomes`) and json_contains(`allowed_outcomes`,\'"PASSED"\')',
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 4 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "vehicle_item_requirement_version",
        "cya_vehicle_item_requirement_version_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_override_item",
        "cya_chk_vehicle_override_item_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_override_version",
        "cya_chk_vehicle_override_version_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "vehicle_system",
        "cya_chk_vehicle_system_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_checklist_cutover_bd": "CREATE TRIGGER cya_checklist_cutover_bd BEFORE DELETE ON checklist_cutover FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_checklist_cutover_bi": r"""CREATE TRIGGER cya_checklist_cutover_bi BEFORE INSERT ON checklist_cutover
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='CHECKLIST_CUTOVER')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cutover receipt attribution mismatch'; END IF;
END""",
    "cya_checklist_cutover_bu": "CREATE TRIGGER cya_checklist_cutover_bu BEFORE UPDATE ON checklist_cutover FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_checklist_item_def_frozen_bd": "CREATE TRIGGER cya_checklist_item_def_frozen_bd BEFORE DELETE ON checklist_item_def FOR EACH ROW BEGIN IF (OLD.checklist_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = OLD.checklist_version_id)) OR (OLD.override_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = OLD.override_version_id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published checklist definition is frozen'; END IF; END",
    "cya_checklist_item_def_frozen_bi": "CREATE TRIGGER cya_checklist_item_def_frozen_bi BEFORE INSERT ON checklist_item_def FOR EACH ROW BEGIN IF (NEW.checklist_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = NEW.checklist_version_id)) OR (NEW.override_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = NEW.override_version_id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published checklist definition is frozen'; END IF; END",
    "cya_checklist_item_def_presence_bi": "CREATE TRIGGER cya_checklist_item_def_presence_bi BEFORE INSERT ON checklist_item_def FOR EACH ROW BEGIN IF EXISTS (SELECT 1 FROM kit_definition d WHERE d.presence_item_id = NEW.item_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a presence item is never a checklist item'; END IF; END",
    "cya_checklist_item_def_owner_bi": r"""CREATE TRIGGER cya_checklist_item_def_owner_bi BEFORE INSERT ON checklist_item_def
FOR EACH ROW BEGIN
DECLARE owner CHAR(36) CHARACTER SET ascii COLLATE ascii_bin DEFAULT NULL;
IF NEW.checklist_version_id IS NOT NULL THEN
 SELECT t.vehicle_id INTO owner FROM checklist_version v JOIN checklist_template t
  ON t.id=v.template_id WHERE v.id=NEW.checklist_version_id;
END IF;
IF owner IS NULL AND NEW.compartment_id IS NULL AND NEW.system_id IS NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a vehicle checklist item may be not placed'; END IF;
IF owner IS NOT NULL AND NEW.compartment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM compartment p
 WHERE p.id=NEW.compartment_id AND p.vehicle_id=owner)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a vehicle checklist places items only on its own vehicle'; END IF;
IF owner IS NOT NULL AND NEW.system_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM vehicle_system p
 WHERE p.id=NEW.system_id AND p.vehicle_id=owner)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a vehicle checklist places items only on its own vehicle'; END IF;
END""",
    "cya_checklist_item_def_frozen_bu": "CREATE TRIGGER cya_checklist_item_def_frozen_bu BEFORE UPDATE ON checklist_item_def FOR EACH ROW BEGIN IF (OLD.checklist_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = OLD.checklist_version_id)) OR (OLD.override_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = OLD.override_version_id)) OR (NEW.checklist_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = NEW.checklist_version_id)) OR (NEW.override_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = NEW.override_version_id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published checklist definition is frozen'; END IF; END",
    "cya_checklist_publication_bd": "CREATE TRIGGER cya_checklist_publication_bd BEFORE DELETE ON checklist_publication FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_checklist_publication_owner_bi": r"""CREATE TRIGGER cya_checklist_publication_owner_bi BEFORE INSERT ON checklist_publication
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM checklist_cutover c WHERE c.organization_id=NEW.organization_id) AND (NEW.override_version_id IS NOT NULL
 OR EXISTS (SELECT 1 FROM checklist_version v JOIN checklist_template t ON t.id=v.template_id
  WHERE v.id=NEW.checklist_version_id AND t.vehicle_id IS NULL))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'legacy checklists are read-only after the cutover'; END IF;
END""",
    "cya_checklist_publication_bi": r"""CREATE TRIGGER cya_checklist_publication_bi BEFORE INSERT ON checklist_publication
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE
 r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND (r.actor_user_id <=> NEW.actor_user_id)
 AND r.recorded_at=NEW.recorded_at
 AND r.command_type IN ('CHECKLIST_PUBLISH', 'OVERRIDE_PUBLISH', 'CHECKLIST_CUTOVER')) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'publication receipt attribution mismatch';
END IF;
IF NEW.checklist_version_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM checklist_item_def d WHERE d.checklist_version_id=NEW.checklist_version_id) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cannot publish an empty checklist version';
END IF;
IF NEW.override_version_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM vehicle_override_item i WHERE i.override_version_id=NEW.override_version_id) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cannot publish an empty override version';
END IF;
END""",
    "cya_checklist_publication_itemreq_bi": r"""CREATE TRIGGER cya_checklist_publication_itemreq_bi BEFORE INSERT
ON checklist_publication FOR EACH ROW BEGIN
IF NEW.checklist_version_id IS NOT NULL
 AND EXISTS (SELECT 1 FROM item_requirement_cutover c WHERE c.organization_id=NEW.organization_id)
 AND EXISTS (SELECT 1 FROM checklist_item_def d JOIN checklist_version cv
  ON cv.id=d.checklist_version_id JOIN checklist_template t ON t.id=cv.template_id
  WHERE d.checklist_version_id=NEW.checklist_version_id AND t.vehicle_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM item_requirement_map m WHERE m.item_def_id=d.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'every item row names its item requirement after the cutover'; END IF;
END""",
    "cya_checklist_publication_bu": "CREATE TRIGGER cya_checklist_publication_bu BEFORE UPDATE ON checklist_publication FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_checklist_template_owner_bi": r"""CREATE TRIGGER cya_checklist_template_owner_bi BEFORE INSERT ON checklist_template
FOR EACH ROW BEGIN
IF NEW.vehicle_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM checklist_cutover c WHERE c.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'vehicle checklists start at the cutover'; END IF;
IF NEW.vehicle_id IS NULL AND EXISTS (SELECT 1 FROM checklist_cutover c WHERE c.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'legacy checklists are read-only after the cutover'; END IF;
END""",
    "cya_checklist_template_identity_bu": "CREATE TRIGGER cya_checklist_template_identity_bu BEFORE UPDATE ON checklist_template FOR EACH ROW BEGIN IF NOT (BINARY OLD.id <=> BINARY NEW.id) OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'row identity is immutable'; END IF; END",
    "cya_checklist_template_deactivate_bu": r"""CREATE TRIGGER cya_checklist_template_deactivate_bu
BEFORE UPDATE ON checklist_template FOR EACH ROW BEGIN
IF OLD.active <> 0 AND NEW.active = 0 AND EXISTS (
 SELECT 1 FROM requirement_binding b
 WHERE b.organization_id=OLD.organization_id AND b.template_id=OLD.id AND b.action='BIND'
 AND NOT EXISTS (SELECT 1 FROM requirement_binding n
  WHERE n.vehicle_id=b.vehicle_id AND n.template_id=b.template_id AND n.slot=b.slot
  AND n.revision > b.revision AND n.effective_at <= UTC_TIMESTAMP(6)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'template is still bound to a vehicle; unbind it first'; END IF;
END""",
    "cya_checklist_template_key_bu": "CREATE TRIGGER cya_checklist_template_key_bu BEFORE UPDATE ON `checklist_template` FOR EACH ROW BEGIN IF OLD.`key` IS NOT NULL AND NOT (BINARY OLD.`key` <=> BINARY NEW.`key`) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a key is set once and never changed'; END IF; END",
    "cya_checklist_template_owner_bu": r"""CREATE TRIGGER cya_checklist_template_owner_bu BEFORE UPDATE ON checklist_template
FOR EACH ROW BEGIN
IF NOT (BINARY OLD.vehicle_id <=> BINARY NEW.vehicle_id)
 OR NOT (OLD.precedence <=> NEW.precedence)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a checklist owner and precedence never change'; END IF;
IF OLD.vehicle_id IS NULL AND EXISTS (SELECT 1 FROM checklist_cutover c WHERE c.organization_id=OLD.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'legacy checklists are read-only after the cutover'; END IF;
END""",
    "cya_checklist_version_frozen_bd": "CREATE TRIGGER cya_checklist_version_frozen_bd BEFORE DELETE ON checklist_version FOR EACH ROW BEGIN IF (OLD.id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = OLD.id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published checklist version is frozen'; END IF; END",
    "cya_checklist_version_owner_bi": r"""CREATE TRIGGER cya_checklist_version_owner_bi BEFORE INSERT ON checklist_version
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM checklist_cutover c WHERE c.organization_id=NEW.organization_id) AND EXISTS (SELECT 1 FROM checklist_template t
 WHERE t.id=NEW.template_id AND t.vehicle_id IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'legacy checklists are read-only after the cutover'; END IF;
END""",
    "cya_checklist_version_frozen_bu": "CREATE TRIGGER cya_checklist_version_frozen_bu BEFORE UPDATE ON checklist_version FOR EACH ROW BEGIN IF (OLD.id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = OLD.id)) OR (NEW.id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.checklist_version_id = NEW.id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published checklist version is frozen'; END IF; END",
    "cya_compartment_immutable_bd": "CREATE TRIGGER cya_compartment_immutable_bd BEFORE DELETE ON compartment FOR EACH ROW BEGIN IF TRUE THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'versioned row is immutable'; END IF; END",
    "cya_compartment_immutable_bu": "CREATE TRIGGER cya_compartment_immutable_bu BEFORE UPDATE ON compartment FOR EACH ROW BEGIN IF TRUE THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'versioned row is immutable'; END IF; END",
    "cya_item_identity_bu": "CREATE TRIGGER cya_item_identity_bu BEFORE UPDATE ON item FOR EACH ROW BEGIN IF NOT (BINARY OLD.id <=> BINARY NEW.id) OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'row identity is immutable'; END IF; END",
    "cya_item_requirement_cutover_bd": "CREATE TRIGGER `cya_item_requirement_cutover_bd` BEFORE DELETE ON `item_requirement_cutover` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_item_requirement_cutover_bi": r"""CREATE TRIGGER cya_item_requirement_cutover_bi BEFORE INSERT ON item_requirement_cutover
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('ITEM_REQUIREMENT_CUTOVER'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'item requirement receipt attribution mismatch'; END IF;
END""",
    "cya_item_requirement_cutover_bu": "CREATE TRIGGER `cya_item_requirement_cutover_bu` BEFORE UPDATE ON `item_requirement_cutover` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_item_requirement_map_bd": "CREATE TRIGGER `cya_item_requirement_map_bd` BEFORE DELETE ON `item_requirement_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_item_requirement_map_bi": r"""CREATE TRIGGER cya_item_requirement_map_bi BEFORE INSERT ON item_requirement_map
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('CHECKLIST_PUBLISH','ITEM_REQUIREMENT_CUTOVER'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'item requirement receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM checklist_item_def d JOIN checklist_version cv
  ON cv.id=d.checklist_version_id JOIN checklist_template t ON t.id=cv.template_id
  WHERE d.id=NEW.item_def_id AND d.checklist_version_id=NEW.checklist_version_id
  AND t.vehicle_id=NEW.vehicle_id AND (d.kit_id IS NOT NULL)=(NEW.kit_content=1))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a map row names another vehicle or version, or misstates kit content'; END IF;
IF NEW.requirement_version_id IS NOT NULL AND NOT EXISTS (SELECT 1
  FROM vehicle_item_requirement_version v JOIN checklist_item_def d ON d.id=NEW.item_def_id
  WHERE v.id=NEW.requirement_version_id AND v.requirement_id=NEW.requirement_id
  AND v.vehicle_id=NEW.vehicle_id AND v.item_id=d.item_id
  AND v.place_kind=(CASE WHEN d.compartment_id IS NOT NULL THEN 'COMPARTMENT'
   WHEN d.system_id IS NOT NULL THEN 'SYSTEM' ELSE 'NOT_PLACED' END)
  AND v.place_slot_id <=> COALESCE(
   (SELECT c.stable_slot_id FROM compartment c WHERE c.id=d.compartment_id),
   (SELECT s.stable_slot_id FROM vehicle_system s WHERE s.id=d.system_id))
  AND v.kind=d.kind AND v.expected_quantity <=> d.expected_quantity
  AND v.unit <=> d.unit AND JSON_EQUALS(v.allowed_outcomes, d.allowed_outcomes)
  AND v.expiration_tracked=d.expiration_tracked AND v.instructions=d.instructions)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an item row names another requirement than its item and place'; END IF;
END""",
    "cya_item_requirement_map_bu": "CREATE TRIGGER `cya_item_requirement_map_bu` BEFORE UPDATE ON `item_requirement_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_kit_instance_identity_bu": "CREATE TRIGGER cya_kit_instance_identity_bu BEFORE UPDATE ON kit_instance FOR EACH ROW BEGIN IF NOT (BINARY OLD.id <=> BINARY NEW.id) OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'row identity is immutable'; END IF; END",
    "cya_legacy_checklist_map_bd": "CREATE TRIGGER `cya_legacy_checklist_map_bd` BEFORE DELETE ON `legacy_checklist_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_legacy_checklist_map_bi": r"""CREATE TRIGGER cya_legacy_checklist_map_bi BEFORE INSERT ON legacy_checklist_map
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='CHECKLIST_CUTOVER')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'migration map receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM checklist_template t WHERE t.id=NEW.legacy_template_id
 AND t.vehicle_id IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a legacy map names a legacy template'; END IF;
END""",
    "cya_legacy_checklist_map_bu": "CREATE TRIGGER `cya_legacy_checklist_map_bu` BEFORE UPDATE ON `legacy_checklist_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_legacy_item_def_map_bd": "CREATE TRIGGER `cya_legacy_item_def_map_bd` BEFORE DELETE ON `legacy_item_def_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_legacy_item_def_map_bi": r"""CREATE TRIGGER cya_legacy_item_def_map_bi BEFORE INSERT ON legacy_item_def_map
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='CHECKLIST_CUTOVER')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'migration map receipt attribution mismatch'; END IF;
END""",
    "cya_legacy_item_def_map_bu": "CREATE TRIGGER `cya_legacy_item_def_map_bu` BEFORE UPDATE ON `legacy_item_def_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_legacy_position_map_bd": "CREATE TRIGGER `cya_legacy_position_map_bd` BEFORE DELETE ON `legacy_position_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_legacy_position_map_bi": r"""CREATE TRIGGER cya_legacy_position_map_bi BEFORE INSERT ON legacy_position_map
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='CHECKLIST_CUTOVER')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'migration map receipt attribution mismatch'; END IF;
IF (NEW.kind='COMPARTMENT' AND NOT EXISTS (SELECT 1 FROM compartment c
  WHERE c.vehicle_id=NEW.vehicle_id AND c.stable_slot_id=NEW.stable_slot_id))
 OR (NEW.kind='SYSTEM' AND NOT EXISTS (SELECT 1 FROM vehicle_system s
  WHERE s.vehicle_id=NEW.vehicle_id AND s.stable_slot_id=NEW.stable_slot_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a position map names no position of its vehicle'; END IF;
END""",
    "cya_legacy_position_map_bu": "CREATE TRIGGER `cya_legacy_position_map_bu` BEFORE UPDATE ON `legacy_position_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_legacy_version_map_bd": "CREATE TRIGGER `cya_legacy_version_map_bd` BEFORE DELETE ON `legacy_version_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_legacy_version_map_bi": r"""CREATE TRIGGER cya_legacy_version_map_bi BEFORE INSERT ON legacy_version_map
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='CHECKLIST_CUTOVER')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'migration map receipt attribution mismatch'; END IF;
END""",
    "cya_legacy_version_map_bu": "CREATE TRIGGER `cya_legacy_version_map_bu` BEFORE UPDATE ON `legacy_version_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stocking_deviation_immutable_bd": "CREATE TRIGGER cya_stocking_deviation_immutable_bd BEFORE DELETE ON stocking_deviation FOR EACH ROW BEGIN IF TRUE THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'versioned row is immutable'; END IF; END",
    "cya_stocking_deviation_bi": r"""CREATE TRIGGER cya_stocking_deviation_bi BEFORE INSERT ON stocking_deviation
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE
 r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND (r.actor_user_id <=> NEW.approver_id)
 AND r.recorded_at=NEW.recorded_at
 AND r.command_type = 'STOCKING_DEVIATION_RECORD') THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deviation receipt attribution mismatch';
END IF;
IF NEW.prior_revision_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM stocking_deviation d WHERE d.id=NEW.prior_revision_id
 AND d.vehicle_id=NEW.vehicle_id AND d.item_id=NEW.item_id AND d.revision=NEW.revision-1) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deviation revision chain mismatch';
END IF;
END""",
    "cya_stocking_deviation_immutable_bu": "CREATE TRIGGER cya_stocking_deviation_immutable_bu BEFORE UPDATE ON stocking_deviation FOR EACH ROW BEGIN IF TRUE THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'versioned row is immutable'; END IF; END",
    "cya_vehicle_identity_bu": "CREATE TRIGGER cya_vehicle_identity_bu BEFORE UPDATE ON vehicle FOR EACH ROW BEGIN IF NOT (BINARY OLD.id <=> BINARY NEW.id) OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'row identity is immutable'; END IF; END",
    "cya_vehicle_key_bu": "CREATE TRIGGER cya_vehicle_key_bu BEFORE UPDATE ON `vehicle` FOR EACH ROW BEGIN IF OLD.`key` IS NOT NULL AND NOT (BINARY OLD.`key` <=> BINARY NEW.`key`) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a key is set once and never changed'; END IF; END",
    "cya_vehicle_item_requirement_bd": "CREATE TRIGGER `cya_vehicle_item_requirement_bd` BEFORE DELETE ON `vehicle_item_requirement` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_item_requirement_bi": r"""CREATE TRIGGER cya_vehicle_item_requirement_bi BEFORE INSERT ON vehicle_item_requirement
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('CHECKLIST_PUBLISH','ITEM_REQUIREMENT_CUTOVER','VEHICLE_DUPLICATE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'item requirement receipt attribution mismatch'; END IF;
END""",
    "cya_vehicle_item_requirement_bu": "CREATE TRIGGER `cya_vehicle_item_requirement_bu` BEFORE UPDATE ON `vehicle_item_requirement` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_item_requirement_version_bd": "CREATE TRIGGER `cya_vehicle_item_requirement_version_bd` BEFORE DELETE ON `vehicle_item_requirement_version` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_item_requirement_version_bi": r"""CREATE TRIGGER cya_vehicle_item_requirement_version_bi BEFORE INSERT ON vehicle_item_requirement_version
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('CHECKLIST_PUBLISH','ITEM_REQUIREMENT_CUTOVER','ITEM_REQUIREMENT_PUBLISH','VEHICLE_DUPLICATE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'item requirement receipt attribution mismatch'; END IF;
IF (NEW.compartment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM compartment c
  WHERE c.id=NEW.compartment_id AND c.vehicle_id=NEW.vehicle_id
  AND c.stable_slot_id=NEW.place_slot_id))
 OR (NEW.system_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM vehicle_system s
  WHERE s.id=NEW.system_id AND s.vehicle_id=NEW.vehicle_id
  AND s.stable_slot_id=NEW.place_slot_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an item requirement version names a position of another vehicle'; END IF;
IF NEW.revision <> COALESCE((SELECT MAX(v.revision)+1 FROM vehicle_item_requirement_version v
  WHERE v.requirement_id=NEW.requirement_id),1)
 OR NEW.effective_at <= COALESCE((SELECT MAX(v.effective_at) FROM vehicle_item_requirement_version v
  WHERE v.requirement_id=NEW.requirement_id),'1000-01-01 00:00:00.000000')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'item requirement version out of order'; END IF;
IF EXISTS (SELECT 1 FROM vehicle_item_requirement_version o
  WHERE o.vehicle_id=NEW.vehicle_id AND o.item_id=NEW.item_id
  AND o.requirement_id<>NEW.requirement_id
  AND o.place_kind=NEW.place_kind AND o.place_slot_id <=> NEW.place_slot_id
  AND NOT EXISTS (SELECT 1 FROM vehicle_item_requirement_version n
   WHERE n.requirement_id=o.requirement_id AND n.effective_at>o.effective_at
   AND n.effective_at<=NEW.effective_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'another item requirement is in force for this item and place'; END IF;
END""",
    "cya_vehicle_item_requirement_version_bu": "CREATE TRIGGER `cya_vehicle_item_requirement_version_bu` BEFORE UPDATE ON `vehicle_item_requirement_version` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_vehicle_override_item_frozen_bd": "CREATE TRIGGER cya_vehicle_override_item_frozen_bd BEFORE DELETE ON vehicle_override_item FOR EACH ROW BEGIN IF (OLD.override_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = OLD.override_version_id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published override entry is frozen'; END IF; END",
    "cya_vehicle_override_item_frozen_bi": "CREATE TRIGGER cya_vehicle_override_item_frozen_bi BEFORE INSERT ON vehicle_override_item FOR EACH ROW BEGIN IF (NEW.override_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = NEW.override_version_id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published override entry is frozen'; END IF; END",
    "cya_vehicle_override_item_frozen_bu": "CREATE TRIGGER cya_vehicle_override_item_frozen_bu BEFORE UPDATE ON vehicle_override_item FOR EACH ROW BEGIN IF (OLD.override_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = OLD.override_version_id)) OR (NEW.override_version_id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = NEW.override_version_id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published override entry is frozen'; END IF; END",
    "cya_vehicle_override_version_frozen_bd": "CREATE TRIGGER cya_vehicle_override_version_frozen_bd BEFORE DELETE ON vehicle_override_version FOR EACH ROW BEGIN IF (OLD.id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = OLD.id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published override version is frozen'; END IF; END",
    "cya_vehicle_override_version_owner_bi": r"""CREATE TRIGGER cya_vehicle_override_version_owner_bi BEFORE INSERT ON vehicle_override_version
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM checklist_cutover c WHERE c.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'legacy checklists are read-only after the cutover'; END IF;
IF EXISTS (SELECT 1 FROM checklist_version v JOIN checklist_template t ON t.id=v.template_id
 WHERE v.id=NEW.template_version_id AND t.vehicle_id IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a vehicle checklist has no overrides'; END IF;
END""",
    "cya_vehicle_override_version_frozen_bu": "CREATE TRIGGER cya_vehicle_override_version_frozen_bu BEFORE UPDATE ON vehicle_override_version FOR EACH ROW BEGIN IF (OLD.id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = OLD.id)) OR (NEW.id IS NOT NULL AND EXISTS (SELECT 1 FROM checklist_publication p WHERE p.override_version_id = NEW.id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published override version is frozen'; END IF; END",
    "cya_vehicle_system_immutable_bd": "CREATE TRIGGER cya_vehicle_system_immutable_bd BEFORE DELETE ON vehicle_system FOR EACH ROW BEGIN IF TRUE THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'versioned row is immutable'; END IF; END",
    "cya_vehicle_system_immutable_bu": "CREATE TRIGGER cya_vehicle_system_immutable_bu BEFORE UPDATE ON vehicle_system FOR EACH ROW BEGIN IF TRUE THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'versioned row is immutable'; END IF; END",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_checklists's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_checklists").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_checklists while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_core", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in KEYS],
            reverse_sql=[
                f"DROP INDEX `{name}` ON `{table}`" for table, name, _sql in reversed(KEYS)
            ],
        ),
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
