"""Database rules the deficiency models cannot express, after the reset of issue #720.

Copied from a database built by the old chain of 12 migrations, as issue #501 did. The keys and
rules that need another module are in cya_module_links. The default categories (old 0003) are not
repeated: a new database has no organization yet, and provisioning seeds each one.
"""

from django.db import migrations

from cya.core.audit_guard_operation import SyncAuditTargetGuard

# (table, index, statement): made before the keys below, which would add their own otherwise.
KEY_INDEXES = [
    (
        "check_suspension",
        "cya_ix_be255db167a36b0e3ca3",
        "CREATE INDEX `cya_ix_be255db167a36b0e3ca3` ON `check_suspension` (`organization_id`,`item_requirement_version_id`)",
    ),
    (
        "deficiency",
        "cya_ix_492c085e326a26816b8a",
        "CREATE INDEX `cya_ix_492c085e326a26816b8a` ON `deficiency` (`organization_id`,`item_requirement_version_id`)",
    ),
    (
        "deficiency_affected_item",
        "cya_ix_4f2b0620e8e7f36557f3",
        "CREATE INDEX `cya_ix_4f2b0620e8e7f36557f3` ON `deficiency_affected_item` (`organization_id`,`item_requirement_version_id`)",
    ),
    (
        "deficiency_place",
        "cya_ix_00969f4e5bb3a562e9fc",
        "CREATE INDEX `cya_ix_00969f4e5bb3a562e9fc` ON `deficiency_place` (`organization_id`,`item_id`)",
    ),
    (
        "deficiency_place",
        "cya_ix_1a22cc63dc97679e5111",
        "CREATE INDEX `cya_ix_1a22cc63dc97679e5111` ON `deficiency_place` (`organization_id`,`vehicle_id`)",
    ),
    (
        "deficiency_place",
        "cya_ix_4020b7f7f99a03e0aebd",
        "CREATE INDEX `cya_ix_4020b7f7f99a03e0aebd` ON `deficiency_place` (`organization_id`,`command_id`)",
    ),
    (
        "deficiency_place",
        "cya_ix_5355ef58d6da438542a4",
        "CREATE INDEX `cya_ix_5355ef58d6da438542a4` ON `deficiency_place` (`organization_id`,`deficiency_id`)",
    ),
    (
        "deficiency_place",
        "cya_ix_a64fb2270b21c15f4fc6",
        "CREATE INDEX `cya_ix_a64fb2270b21c15f4fc6` ON `deficiency_place` (`organization_id`,`compartment_id`)",
    ),
    (
        "deficiency_place",
        "cya_ix_e45a819c55cd1b9ccfc9",
        "CREATE INDEX `cya_ix_e45a819c55cd1b9ccfc9` ON `deficiency_place` (`organization_id`,`actor_user_id`)",
    ),
    (
        "deficiency_place",
        "cya_ix_e88796b18335f65027f4",
        "CREATE INDEX `cya_ix_e88796b18335f65027f4` ON `deficiency_place` (`organization_id`,`system_id`)",
    ),
    (
        "deficiency_requirement_map",
        "cya_ix_0133eaeaa5abc4030c20",
        "CREATE INDEX `cya_ix_0133eaeaa5abc4030c20` ON `deficiency_requirement_map` (`organization_id`,`vehicle_id`)",
    ),
    (
        "deficiency_requirement_map",
        "cya_ix_05114c8ad674510c5ae4",
        "CREATE INDEX `cya_ix_05114c8ad674510c5ae4` ON `deficiency_requirement_map` (`organization_id`,`item_id`)",
    ),
    (
        "deficiency_requirement_map",
        "cya_ix_064ac0df7a89303939a1",
        "CREATE INDEX `cya_ix_064ac0df7a89303939a1` ON `deficiency_requirement_map` (`organization_id`,`requirement_version_id`)",
    ),
    (
        "deficiency_requirement_map",
        "cya_ix_1a6991eea4f279e28d01",
        "CREATE INDEX `cya_ix_1a6991eea4f279e28d01` ON `deficiency_requirement_map` (`organization_id`,`actor_user_id`)",
    ),
    (
        "deficiency_requirement_map",
        "cya_ix_5fde2d0b13d6529c3972",
        "CREATE INDEX `cya_ix_5fde2d0b13d6529c3972` ON `deficiency_requirement_map` (`organization_id`,`deficiency_id`)",
    ),
    (
        "deficiency_requirement_map",
        "cya_ix_70e5078a534049061d82",
        "CREATE INDEX `cya_ix_70e5078a534049061d82` ON `deficiency_requirement_map` (`organization_id`,`requirement_id`)",
    ),
    (
        "deficiency_requirement_map",
        "cya_ix_b7480379572ce79801e6",
        "CREATE INDEX `cya_ix_b7480379572ce79801e6` ON `deficiency_requirement_map` (`organization_id`,`command_id`)",
    ),
    (
        "deficiency_scope_expansion",
        "cya_ix_eab045edb72a41624b68",
        "CREATE INDEX `cya_ix_eab045edb72a41624b68` ON `deficiency_scope_expansion` (`organization_id`,`item_requirement_version_id`)",
    ),
    (
        "verification_scope_row",
        "cya_ix_2c3d86eeab1094388539",
        "CREATE INDEX `cya_ix_2c3d86eeab1094388539` ON `verification_scope_row` (`organization_id`,`item_requirement_version_id`)",
    ),
]


# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "check_suspension",
        "cya_check_suspension_itemreqver_org_fk",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_check_suspension_itemreqver_org_fk` FOREIGN KEY (`organization_id`,`item_requirement_version_id`) REFERENCES `vehicle_item_requirement_version` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_check_suspension_kitreq_org_fk",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_check_suspension_kitreq_org_fk` FOREIGN KEY (`organization_id`,`kit_requirement_id`) REFERENCES `vehicle_kit_requirement` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_definition_item_fk",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_definition_item_fk` FOREIGN KEY (`definition_id`,`item_id`) REFERENCES `checklist_item_def` (`id`,`item_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_event_deficiency_fk",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_event_deficiency_fk` FOREIGN KEY (`deficiency_event_id`,`deficiency_id`) REFERENCES `deficiency_event` (`id`,`deficiency_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_fk_01",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_fk_01` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_fk_02",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_fk_02` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_fk_03",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_fk_03` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_fk_04",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_fk_04` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_fk_05",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_fk_05` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_fk_06",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_fk_06` FOREIGN KEY (`organization_id`,`kit_instance_id`) REFERENCES `kit_instance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_fk_07",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_fk_07` FOREIGN KEY (`organization_id`,`deficiency_event_id`) REFERENCES `deficiency_event` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_fk_08",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_fk_08` FOREIGN KEY (`organization_id`,`prior_suspension_id`) REFERENCES `check_suspension` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_kitdefitem_org_fk",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_kitdefitem_org_fk` FOREIGN KEY (`organization_id`,`kit_definition_item_id`) REFERENCES `kit_definition_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "check_suspension",
        "cya_checksusp_kitdefitem_pair_fk",
        "ALTER TABLE `check_suspension` ADD CONSTRAINT `cya_checksusp_kitdefitem_pair_fk` FOREIGN KEY (`kit_definition_item_id`,`item_id`) REFERENCES `kit_definition_item` (`id`,`item_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_compartment_vehicle_fk",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_compartment_vehicle_fk` FOREIGN KEY (`vehicle_id`,`compartment_id`) REFERENCES `compartment` (`vehicle_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_fk_01",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_fk_01` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_fk_02",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_fk_02` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_fk_03",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_fk_03` FOREIGN KEY (`organization_id`,`reporter_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_fk_04",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_fk_04` FOREIGN KEY (`organization_id`,`category_version_id`) REFERENCES `deficiency_category` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_fk_05",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_fk_05` FOREIGN KEY (`organization_id`,`severity_version_id`) REFERENCES `deficiency_severity` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_fk_06",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_fk_06` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_fk_07",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_fk_07` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_fk_08",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_fk_08` FOREIGN KEY (`organization_id`,`kit_id`) REFERENCES `kit_instance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_def_fk_09",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_def_fk_09` FOREIGN KEY (`organization_id`,`compartment_id`) REFERENCES `compartment` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency",
        "cya_deficiency_itemreqver_org_fk",
        "ALTER TABLE `deficiency` ADD CONSTRAINT `cya_deficiency_itemreqver_org_fk` FOREIGN KEY (`organization_id`,`item_requirement_version_id`) REFERENCES `vehicle_item_requirement_version` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_acknowledgement_rule",
        "cya_defackrule_actor_org_fk",
        "ALTER TABLE `deficiency_acknowledgement_rule` ADD CONSTRAINT `cya_defackrule_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_acknowledgement_rule",
        "cya_defackrule_command_org_fk",
        "ALTER TABLE `deficiency_acknowledgement_rule` ADD CONSTRAINT `cya_defackrule_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_def_affected_pair_fk",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_def_affected_pair_fk` FOREIGN KEY (`definition_id`,`item_id`) REFERENCES `checklist_item_def` (`id`,`item_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_def_fk_11",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_def_fk_11` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_def_fk_12",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_def_fk_12` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_def_fk_13",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_def_fk_13` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_def_fk_14",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_def_fk_14` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_def_fk_15",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_def_fk_15` FOREIGN KEY (`organization_id`,`definition_id`) REFERENCES `checklist_item_def` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_defaffect_kitdefitem_org_fk",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_defaffect_kitdefitem_org_fk` FOREIGN KEY (`organization_id`,`kit_definition_item_id`) REFERENCES `kit_definition_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_defaffect_kitdefitem_pair_fk",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_defaffect_kitdefitem_pair_fk` FOREIGN KEY (`kit_definition_item_id`,`item_id`) REFERENCES `kit_definition_item` (`id`,`item_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_deficiency_affected_item_itemreqver_org_fk",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_deficiency_affected_item_itemreqver_org_fk` FOREIGN KEY (`organization_id`,`item_requirement_version_id`) REFERENCES `vehicle_item_requirement_version` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_affected_item",
        "cya_deficiency_affected_item_kitreq_org_fk",
        "ALTER TABLE `deficiency_affected_item` ADD CONSTRAINT `cya_deficiency_affected_item_kitreq_org_fk` FOREIGN KEY (`organization_id`,`kit_requirement_id`) REFERENCES `vehicle_kit_requirement` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_age_rule",
        "cya_deficiency_age_rule_actor_user_id_org_fk",
        "ALTER TABLE `deficiency_age_rule` ADD CONSTRAINT `cya_deficiency_age_rule_actor_user_id_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_age_rule",
        "cya_deficiency_age_rule_command_id_org_fk",
        "ALTER TABLE `deficiency_age_rule` ADD CONSTRAINT `cya_deficiency_age_rule_command_id_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_event",
        "cya_def_fk_16",
        "ALTER TABLE `deficiency_event` ADD CONSTRAINT `cya_def_fk_16` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_event",
        "cya_def_fk_17",
        "ALTER TABLE `deficiency_event` ADD CONSTRAINT `cya_def_fk_17` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_event",
        "cya_def_fk_18",
        "ALTER TABLE `deficiency_event` ADD CONSTRAINT `cya_def_fk_18` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_event",
        "cya_def_fk_19",
        "ALTER TABLE `deficiency_event` ADD CONSTRAINT `cya_def_fk_19` FOREIGN KEY (`organization_id`,`assignee_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_event",
        "cya_def_predecessor_anchor_fk",
        "ALTER TABLE `deficiency_event` ADD CONSTRAINT `cya_def_predecessor_anchor_fk` FOREIGN KEY (`predecessor_event_id`,`deficiency_id`) REFERENCES `deficiency_event` (`id`,`deficiency_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_event",
        "cya_def_regrade_fk_01",
        "ALTER TABLE `deficiency_event` ADD CONSTRAINT `cya_def_regrade_fk_01` FOREIGN KEY (`organization_id`,`previous_severity_version_id`) REFERENCES `deficiency_severity` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_event",
        "cya_def_regrade_fk_02",
        "ALTER TABLE `deficiency_event` ADD CONSTRAINT `cya_def_regrade_fk_02` FOREIGN KEY (`organization_id`,`severity_version_id`) REFERENCES `deficiency_severity` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_event",
        "cya_defevent_verification_check_org_fk",
        "ALTER TABLE `deficiency_event` ADD CONSTRAINT `cya_defevent_verification_check_org_fk` FOREIGN KEY (`organization_id`,`verification_check_id`) REFERENCES `check_record` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_evidence",
        "cya_def_fk_20",
        "ALTER TABLE `deficiency_evidence` ADD CONSTRAINT `cya_def_fk_20` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_evidence",
        "cya_def_fk_21",
        "ALTER TABLE `deficiency_evidence` ADD CONSTRAINT `cya_def_fk_21` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_evidence",
        "cya_def_fk_22",
        "ALTER TABLE `deficiency_evidence` ADD CONSTRAINT `cya_def_fk_22` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_evidence",
        "cya_def_fk_23",
        "ALTER TABLE `deficiency_evidence` ADD CONSTRAINT `cya_def_fk_23` FOREIGN KEY (`organization_id`,`check_id`) REFERENCES `check_record` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_evidence",
        "cya_defevidence_sealitem_org_fk",
        "ALTER TABLE `deficiency_evidence` ADD CONSTRAINT `cya_defevidence_sealitem_org_fk` FOREIGN KEY (`organization_id`,`seal_inspection_item_id`) REFERENCES `seal_inspection_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_evidence",
        "cya_defevidence_sealkitcount_org_fk",
        "ALTER TABLE `deficiency_evidence` ADD CONSTRAINT `cya_defevidence_sealkitcount_org_fk` FOREIGN KEY (`organization_id`,`seal_kit_count_id`) REFERENCES `seal_inspection_kit_count` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_link",
        "cya_def_fk_24",
        "ALTER TABLE `deficiency_link` ADD CONSTRAINT `cya_def_fk_24` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_link",
        "cya_def_fk_25",
        "ALTER TABLE `deficiency_link` ADD CONSTRAINT `cya_def_fk_25` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_link",
        "cya_def_fk_26",
        "ALTER TABLE `deficiency_link` ADD CONSTRAINT `cya_def_fk_26` FOREIGN KEY (`organization_id`,`lower_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_link",
        "cya_def_fk_27",
        "ALTER TABLE `deficiency_link` ADD CONSTRAINT `cya_def_fk_27` FOREIGN KEY (`organization_id`,`upper_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_link",
        "cya_def_fk_28",
        "ALTER TABLE `deficiency_link` ADD CONSTRAINT `cya_def_fk_28` FOREIGN KEY (`organization_id`,`prior_link_event_id`) REFERENCES `deficiency_link` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_lock",
        "cya_def_fk_10",
        "ALTER TABLE `deficiency_lock` ADD CONSTRAINT `cya_def_fk_10` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_photo",
        "cya_photo_fk_01",
        "ALTER TABLE `deficiency_photo` ADD CONSTRAINT `cya_photo_fk_01` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_photo",
        "cya_photo_fk_02",
        "ALTER TABLE `deficiency_photo` ADD CONSTRAINT `cya_photo_fk_02` FOREIGN KEY (`organization_id`,`stored_file_id`) REFERENCES `stored_file` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_photo_event",
        "cya_photoevent_fk_01",
        "ALTER TABLE `deficiency_photo_event` ADD CONSTRAINT `cya_photoevent_fk_01` FOREIGN KEY (`organization_id`,`photo_id`) REFERENCES `deficiency_photo` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_place",
        "cya_deficiency_place_actor_user_id_org_fk",
        "ALTER TABLE `deficiency_place` ADD CONSTRAINT `cya_deficiency_place_actor_user_id_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_place",
        "cya_deficiency_place_command_id_org_fk",
        "ALTER TABLE `deficiency_place` ADD CONSTRAINT `cya_deficiency_place_command_id_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_place",
        "cya_deficiency_place_compartment_id_org_fk",
        "ALTER TABLE `deficiency_place` ADD CONSTRAINT `cya_deficiency_place_compartment_id_org_fk` FOREIGN KEY (`organization_id`,`compartment_id`) REFERENCES `compartment` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_place",
        "cya_deficiency_place_deficiency_id_org_fk",
        "ALTER TABLE `deficiency_place` ADD CONSTRAINT `cya_deficiency_place_deficiency_id_org_fk` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_place",
        "cya_deficiency_place_item_id_org_fk",
        "ALTER TABLE `deficiency_place` ADD CONSTRAINT `cya_deficiency_place_item_id_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_place",
        "cya_deficiency_place_system_id_org_fk",
        "ALTER TABLE `deficiency_place` ADD CONSTRAINT `cya_deficiency_place_system_id_org_fk` FOREIGN KEY (`organization_id`,`system_id`) REFERENCES `vehicle_system` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_place",
        "cya_deficiency_place_vehicle_id_org_fk",
        "ALTER TABLE `deficiency_place` ADD CONSTRAINT `cya_deficiency_place_vehicle_id_org_fk` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_projection",
        "cya_def_fk_29",
        "ALTER TABLE `deficiency_projection` ADD CONSTRAINT `cya_def_fk_29` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_projection",
        "cya_def_fk_30",
        "ALTER TABLE `deficiency_projection` ADD CONSTRAINT `cya_def_fk_30` FOREIGN KEY (`organization_id`,`assignee_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_projection",
        "cya_def_fk_31",
        "ALTER TABLE `deficiency_projection` ADD CONSTRAINT `cya_def_fk_31` FOREIGN KEY (`organization_id`,`last_applied_event_id`) REFERENCES `deficiency_event` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_projection",
        "cya_def_projection_anchor_fk",
        "ALTER TABLE `deficiency_projection` ADD CONSTRAINT `cya_def_projection_anchor_fk` FOREIGN KEY (`last_applied_event_id`,`deficiency_id`) REFERENCES `deficiency_event` (`id`,`deficiency_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_projection",
        "cya_def_regrade_fk_03",
        "ALTER TABLE `deficiency_projection` ADD CONSTRAINT `cya_def_regrade_fk_03` FOREIGN KEY (`organization_id`,`severity_version_id`) REFERENCES `deficiency_severity` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_requirement_map",
        "cya_deficiency_requirement_map_actor_user_id_org_fk",
        "ALTER TABLE `deficiency_requirement_map` ADD CONSTRAINT `cya_deficiency_requirement_map_actor_user_id_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_requirement_map",
        "cya_deficiency_requirement_map_command_id_org_fk",
        "ALTER TABLE `deficiency_requirement_map` ADD CONSTRAINT `cya_deficiency_requirement_map_command_id_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_requirement_map",
        "cya_deficiency_requirement_map_deficiency_id_org_fk",
        "ALTER TABLE `deficiency_requirement_map` ADD CONSTRAINT `cya_deficiency_requirement_map_deficiency_id_org_fk` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_requirement_map",
        "cya_deficiency_requirement_map_item_id_org_fk",
        "ALTER TABLE `deficiency_requirement_map` ADD CONSTRAINT `cya_deficiency_requirement_map_item_id_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_requirement_map",
        "cya_deficiency_requirement_map_requirement_id_org_fk",
        "ALTER TABLE `deficiency_requirement_map` ADD CONSTRAINT `cya_deficiency_requirement_map_requirement_id_org_fk` FOREIGN KEY (`organization_id`,`requirement_id`) REFERENCES `vehicle_item_requirement` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_requirement_map",
        "cya_deficiency_requirement_map_requirement_version_id_org_fk",
        "ALTER TABLE `deficiency_requirement_map` ADD CONSTRAINT `cya_deficiency_requirement_map_requirement_version_id_org_fk` FOREIGN KEY (`organization_id`,`requirement_version_id`) REFERENCES `vehicle_item_requirement_version` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_requirement_map",
        "cya_deficiency_requirement_map_vehicle_id_org_fk",
        "ALTER TABLE `deficiency_requirement_map` ADD CONSTRAINT `cya_deficiency_requirement_map_vehicle_id_org_fk` FOREIGN KEY (`organization_id`,`vehicle_id`) REFERENCES `vehicle` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_definition_item_fk",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_definition_item_fk` FOREIGN KEY (`definition_id`,`item_id`) REFERENCES `checklist_item_def` (`id`,`item_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_event_deficiency_fk",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_event_deficiency_fk` FOREIGN KEY (`event_id`,`deficiency_id`) REFERENCES `deficiency_event` (`id`,`deficiency_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_fk_01",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_fk_01` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_fk_02",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_fk_02` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_fk_03",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_fk_03` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_fk_04",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_fk_04` FOREIGN KEY (`organization_id`,`event_id`) REFERENCES `deficiency_event` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_fk_05",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_fk_05` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_fk_06",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_fk_06` FOREIGN KEY (`organization_id`,`kit_instance_id`) REFERENCES `kit_instance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_kitdefitem_org_fk",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_kitdefitem_org_fk` FOREIGN KEY (`organization_id`,`kit_definition_item_id`) REFERENCES `kit_definition_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_kitdefitem_pair_fk",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_defexp_kitdefitem_pair_fk` FOREIGN KEY (`kit_definition_item_id`,`item_id`) REFERENCES `kit_definition_item` (`id`,`item_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_deficiency_scope_expansion_itemreqver_org_fk",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_deficiency_scope_expansion_itemreqver_org_fk` FOREIGN KEY (`organization_id`,`item_requirement_version_id`) REFERENCES `vehicle_item_requirement_version` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "deficiency_scope_expansion",
        "cya_deficiency_scope_expansion_kitreq_org_fk",
        "ALTER TABLE `deficiency_scope_expansion` ADD CONSTRAINT `cya_deficiency_scope_expansion_kitreq_org_fk` FOREIGN KEY (`organization_id`,`kit_requirement_id`) REFERENCES `vehicle_kit_requirement` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "photo_purge_delivery",
        "cya_photopurgedel_fk_01",
        "ALTER TABLE `photo_purge_delivery` ADD CONSTRAINT `cya_photopurgedel_fk_01` FOREIGN KEY (`organization_id`,`outbox_id`) REFERENCES `photo_purge_outbox` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verification_scope_row_itemreqver_org_fk",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verification_scope_row_itemreqver_org_fk` FOREIGN KEY (`organization_id`,`item_requirement_version_id`) REFERENCES `vehicle_item_requirement_version` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verification_scope_row_kitreq_org_fk",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verification_scope_row_kitreq_org_fk` FOREIGN KEY (`organization_id`,`kit_requirement_id`) REFERENCES `vehicle_kit_requirement` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_definition_item_fk",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_definition_item_fk` FOREIGN KEY (`definition_id`,`item_id`) REFERENCES `checklist_item_def` (`id`,`item_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_event_deficiency_fk",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_event_deficiency_fk` FOREIGN KEY (`correction_event_id`,`deficiency_id`) REFERENCES `deficiency_event` (`id`,`deficiency_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_fk_01",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_fk_01` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_fk_02",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_fk_02` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_fk_03",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_fk_03` FOREIGN KEY (`organization_id`,`deficiency_id`) REFERENCES `deficiency` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_fk_04",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_fk_04` FOREIGN KEY (`organization_id`,`correction_event_id`) REFERENCES `deficiency_event` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_fk_05",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_fk_05` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_fk_06",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_fk_06` FOREIGN KEY (`organization_id`,`kit_instance_id`) REFERENCES `kit_instance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_kitdefitem_org_fk",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_kitdefitem_org_fk` FOREIGN KEY (`organization_id`,`kit_definition_item_id`) REFERENCES `kit_definition_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "verification_scope_row",
        "cya_verscope_kitdefitem_pair_fk",
        "ALTER TABLE `verification_scope_row` ADD CONSTRAINT `cya_verscope_kitdefitem_pair_fk` FOREIGN KEY (`kit_definition_item_id`,`item_id`) REFERENCES `kit_definition_item` (`id`,`item_id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, index, statement that restores it): a composite key covers each of these.
REDUNDANT_INDEXES = [
    (
        "check_suspension",
        "check_suspension_definition_id_0ad390fe_fk_checklist_item_def_id",
        "CREATE INDEX IF NOT EXISTS `check_suspension_definition_id_0ad390fe_fk_checklist_item_def_id` ON `check_suspension` (`definition_id`)",
    ),
    (
        "deficiency",
        "deficiency_vehicle_id_b5b45b1a_fk_vehicle_id",
        "CREATE INDEX IF NOT EXISTS `deficiency_vehicle_id_b5b45b1a_fk_vehicle_id` ON `deficiency` (`vehicle_id`)",
    ),
    (
        "deficiency_affected_item",
        "deficiency_affected__definition_id_1cf5943f_fk_checklist",
        "CREATE INDEX IF NOT EXISTS `deficiency_affected__definition_id_1cf5943f_fk_checklist` ON `deficiency_affected_item` (`definition_id`)",
    ),
    (
        "deficiency_projection",
        "deficiency_projectio_last_applied_event_i_3334add1_fk_deficienc",
        "CREATE INDEX IF NOT EXISTS `deficiency_projectio_last_applied_event_i_3334add1_fk_deficienc` ON `deficiency_projection` (`last_applied_event_id`)",
    ),
    (
        "deficiency_scope_expansion",
        "deficiency_scope_exp_definition_id_2ac6727a_fk_checklist",
        "CREATE INDEX IF NOT EXISTS `deficiency_scope_exp_definition_id_2ac6727a_fk_checklist` ON `deficiency_scope_expansion` (`definition_id`)",
    ),
    (
        "verification_scope_row",
        "verification_scope_r_correction_event_id_aa3be2f6_fk_deficienc",
        "CREATE INDEX IF NOT EXISTS `verification_scope_r_correction_event_id_aa3be2f6_fk_deficienc` ON `verification_scope_row` (`correction_event_id`)",
    ),
    (
        "verification_scope_row",
        "verification_scope_r_definition_id_d74d6fd5_fk_checklist",
        "CREATE INDEX IF NOT EXISTS `verification_scope_r_definition_id_d74d6fd5_fk_checklist` ON `verification_scope_row` (`definition_id`)",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "check_suspension",
        "cya_checksusp_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "check_suspension",
        "cya_checksusp_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency",
        "cya_def_deficiency_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency",
        "cya_def_deficiency_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency",
        "cya_def_operation_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_acknowledgement_rule",
        "cya_defackrule_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_acknowledgement_rule",
        "cya_defackrule_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' and cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_affected_item",
        "cya_def_deficiency_affected_item_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_affected_item",
        "cya_def_deficiency_affected_item_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_age_rule",
        "cya_deficiency_age_rule_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_age_rule",
        "cya_deficiency_age_rule_thresholds",
        "json_type(`age_thresholds_days`) = 'ARRAY' and json_length(`age_thresholds_days`) <= 5",
    ),
    (
        "deficiency_age_rule",
        "cya_deficiency_age_rule_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' and cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_category",
        "cya_def_category_stable_uuid",
        "cast(`stable_category_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_category",
        "cya_def_deficiency_category_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_event",
        "cya_def_deficiency_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_event",
        "cya_def_deficiency_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_evidence",
        "cya_def_deficiency_evidence_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_evidence",
        "cya_def_deficiency_evidence_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_link",
        "cya_def_deficiency_link_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_link",
        "cya_def_deficiency_link_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_lock",
        "cya_def_deficiency_lock_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo",
        "cya_deficiency_photo_actor_user_id_uuid",
        "`actor_user_id` is null or cast(`actor_user_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo",
        "cya_deficiency_photo_command_id_uuid",
        "cast(`command_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo",
        "cya_deficiency_photo_deficiency_id_uuid",
        "cast(`deficiency_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo",
        "cya_deficiency_photo_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo",
        "cya_deficiency_photo_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo",
        "cya_deficiency_photo_organization_id_uuid",
        "cast(`organization_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo",
        "cya_deficiency_photo_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_photo",
        "cya_deficiency_photo_stored_file_id_uuid",
        "cast(`stored_file_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo_event",
        "cya_deficiency_photo_event_actor_user_id_uuid",
        "`actor_user_id` is null or cast(`actor_user_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo_event",
        "cya_deficiency_photo_event_command_id_uuid",
        "cast(`command_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo_event",
        "cya_deficiency_photo_event_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo_event",
        "cya_deficiency_photo_event_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo_event",
        "cya_deficiency_photo_event_organization_id_uuid",
        "cast(`organization_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo_event",
        "cya_deficiency_photo_event_photo_id_uuid",
        "cast(`photo_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_photo_event",
        "cya_deficiency_photo_event_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_place",
        "cya_deficiency_place_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_place",
        "cya_deficiency_place_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_projection",
        "cya_def_deficiency_projection_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_requirement_map",
        "cya_deficiency_requirement_map_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_requirement_map",
        "cya_deficiency_requirement_map_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "deficiency_scope_expansion",
        "cya_defexp_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "deficiency_severity",
        "cya_def_deficiency_severity_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_delivery",
        "cya_photo_purge_delivery_actor_user_id_uuid",
        "`actor_user_id` is null or cast(`actor_user_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_delivery",
        "cya_photo_purge_delivery_command_id_uuid",
        "cast(`command_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_delivery",
        "cya_photo_purge_delivery_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_delivery",
        "cya_photo_purge_delivery_organization_id_uuid",
        "cast(`organization_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_delivery",
        "cya_photo_purge_delivery_outbox_id_uuid",
        "cast(`outbox_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "photo_purge_delivery",
        "cya_photo_purge_delivery_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "verification_scope_row",
        "cya_verscope_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "verification_scope_row",
        "cya_verscope_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# trigger: statement, in the order MariaDB runs the triggers of one table and event
TRIGGERS = {
    "cya_check_suspension_bd": "CREATE TRIGGER cya_check_suspension_bd BEFORE DELETE ON check_suspension FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_check_suspension_bi": """CREATE TRIGGER cya_check_suspension_bi BEFORE INSERT ON check_suspension
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND ((NEW.action='START' AND r.command_type='DEFICIENCY_CHECKS_SUSPEND')
  OR (NEW.action='END' AND r.command_type IN ('CHECK_CORRECTION','DEFICIENCY_ADMINISTRATOR_CLOSE','DEFICIENCY_EMPTY_SCOPE_CLOSE','CHECK_RECORD','DEFICIENCY_CHECK_SUSPENSION_END'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check suspension receipt attribution mismatch'; END IF;
IF NOT (BINARY NEW.instance_key <=> BINARY COALESCE(NEW.kit_instance_id,(SELECT rv.requirement_id FROM vehicle_item_requirement_version rv WHERE rv.id=NEW.item_requirement_version_id),'00000000-0000-0000-0000-000000000000'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check suspension instance key mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM deficiency d WHERE d.id=NEW.deficiency_id
 AND d.organization_id=NEW.organization_id AND d.vehicle_id=NEW.vehicle_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a check suspension concerns the vehicle of its deficiency'; END IF;
IF NEW.action='START' THEN
 IF NOT EXISTS (SELECT 1 FROM deficiency_event e WHERE e.id=NEW.deficiency_event_id
  AND e.organization_id=NEW.organization_id AND e.deficiency_id=NEW.deficiency_id
  AND e.command_id=NEW.command_id AND e.recorded_at=NEW.recorded_at
  AND e.event_type='CHECKS_SUSPENDED' AND e.to_status IN ('OPEN','IN_PROGRESS','AWAITING_EXTERNAL_DEPENDENCY','PENDING_VERIFICATION')
  AND NOT EXISTS (SELECT 1 FROM deficiency_event n WHERE n.deficiency_id=e.deficiency_id
   AND n.sequence>e.sequence))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a check suspension starts with its own event on an open deficiency'; END IF;
 IF EXISTS (SELECT 1 FROM check_suspension s WHERE s.deficiency_id=NEW.deficiency_id
  AND s.organization_id=NEW.organization_id AND s.action='START' AND s.item_id=NEW.item_id
  AND BINARY s.instance_key=BINARY NEW.instance_key
  AND NOT EXISTS (SELECT 1 FROM check_suspension x WHERE x.prior_suspension_id=s.id))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the check is already suspended for this deficiency'; END IF;
 IF (NEW.kit_instance_id IS NULL AND EXISTS (SELECT 1 FROM checklist_item_def cd
  WHERE cd.id=NEW.definition_id AND cd.kit_id IS NOT NULL)) OR
  (NEW.definition_id IS NOT NULL AND NEW.kit_instance_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM checklist_item_def cd
   JOIN kit_instance ref ON ref.id=cd.kit_id
   LEFT JOIN kit_assignment_event ref_first ON ref_first.kit_id=ref.id AND ref_first.sequence=1
   JOIN compartment ref_slot ON ref_slot.id=COALESCE(ref_first.compartment_id,ref.compartment_id)
   JOIN kit_instance actual ON actual.id=NEW.kit_instance_id
   JOIN compartment actual_slot ON actual_slot.id=actual.compartment_id
   WHERE cd.id=NEW.definition_id AND actual.organization_id=NEW.organization_id
   AND actual.vehicle_id=NEW.vehicle_id AND actual.active
   AND actual_slot.stable_slot_id=ref_slot.stable_slot_id))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check suspension kit instance does not fit the item'; END IF;
 IF NEW.kit_definition_item_id IS NOT NULL AND (NEW.kit_instance_id IS NULL OR NOT EXISTS (
  SELECT 1 FROM kit_definition_item i
  JOIN kit_definition_version kv ON kv.id=i.version_id
  JOIN kit_instance actual ON actual.id=NEW.kit_instance_id
  JOIN kit_instance_definition kd ON kd.kit_id=actual.id AND kd.definition_id=kv.definition_id
  WHERE i.id=NEW.kit_definition_item_id AND i.item_id=NEW.item_id
  AND actual.organization_id=NEW.organization_id AND actual.vehicle_id=NEW.vehicle_id AND actual.active))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check suspension kit instance does not have the content definition'; END IF;
 ELSE
 IF NOT EXISTS (SELECT 1 FROM check_suspension s WHERE s.id=NEW.prior_suspension_id
  AND s.organization_id=NEW.organization_id AND s.action='START'
  AND s.deficiency_id=NEW.deficiency_id AND s.vehicle_id=NEW.vehicle_id
  AND s.item_id=NEW.item_id AND s.definition_id<=>NEW.definition_id AND s.kit_definition_item_id<=>NEW.kit_definition_item_id AND s.kit_requirement_id<=>NEW.kit_requirement_id
  AND s.kit_instance_id <=> NEW.kit_instance_id AND s.item_requirement_version_id <=> NEW.item_requirement_version_id)
  OR NOT EXISTS (SELECT 1 FROM deficiency_event e WHERE e.id=NEW.deficiency_event_id
  AND e.organization_id=NEW.organization_id AND e.deficiency_id=NEW.deficiency_id
  AND e.command_id=NEW.command_id AND e.recorded_at=NEW.recorded_at
  AND e.event_type IN ('REPORTED_IN_ERROR','ADMINISTRATOR_CLOSED','EMPTY_SCOPE_CLOSED','VERIFICATION_CLOSED','SUSPENSION_ENDED')
  AND JSON_CONTAINS(e.suspensions_ended,JSON_QUOTE(NEW.prior_suspension_id)))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a check suspension ends only with the closing event that lists its start'; END IF;
END IF;
IF NEW.kit_requirement_id IS NOT NULL AND (NEW.kit_instance_id IS NOT NULL OR NOT EXISTS (
 SELECT 1 FROM vehicle_kit_requirement l
 JOIN vehicle_kit_list_version v ON v.id=l.version_id
 JOIN kit_definition d ON d.id=l.definition_id
 WHERE l.id=NEW.kit_requirement_id AND l.organization_id=NEW.organization_id AND v.vehicle_id=NEW.vehicle_id
 AND d.presence_item_id=NEW.item_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check suspension presence line does not fit the item'; END IF;

IF NEW.item_requirement_version_id IS NOT NULL AND (NEW.kit_instance_id IS NOT NULL
 OR NEW.definition_id IS NULL OR NOT EXISTS (SELECT 1 FROM vehicle_item_requirement_version v
  WHERE v.id=NEW.item_requirement_version_id AND v.organization_id=NEW.organization_id AND v.vehicle_id=NEW.vehicle_id
  AND v.item_id=NEW.item_id AND v.requirement_id=(SELECT m.requirement_id FROM item_requirement_map m WHERE m.item_def_id=NEW.definition_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'check suspension requirement does not fit the item'; END IF;

IF NEW.kit_instance_id IS NOT NULL AND NEW.definition_id IS NULL
 AND NEW.kit_definition_item_id IS NULL AND NEW.kit_requirement_id IS NULL AND NEW.action<>'END'
 AND NOT EXISTS (
  SELECT 1 FROM kit_instance k
  JOIN kit_instance_definition kd ON kd.organization_id=k.organization_id AND kd.kit_id=k.id
  JOIN kit_definition d ON d.organization_id=kd.organization_id AND d.id=kd.definition_id
  WHERE k.id=NEW.kit_instance_id AND k.organization_id=NEW.organization_id AND k.vehicle_id=NEW.vehicle_id
   AND k.active=1 AND d.presence_item_id=NEW.item_id
 )
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'suspension presence kit does not fit the item'; END IF;
END""",
    "cya_check_suspension_bu": "CREATE TRIGGER cya_check_suspension_bu BEFORE UPDATE ON check_suspension FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_bi": """CREATE TRIGGER cya_deficiency_bi BEFORE INSERT ON deficiency
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id AND r.command_type IN ('CHECK_RECORD','DEFICIENCY_REPORT','SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency receipt attribution mismatch'; END IF;
IF NEW.reporter_id<>NEW.actor_user_id OR NEW.reported_at<>NEW.recorded_at
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency reporter mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM deficiency_category c WHERE c.id=NEW.category_version_id
 AND c.organization_id=NEW.organization_id AND c.effective_at<=NEW.recorded_at
 AND NOT EXISTS (SELECT 1 FROM deficiency_category n WHERE n.organization_id=c.organization_id
  AND n.stable_category_id=c.stable_category_id AND n.revision>c.revision
  AND n.effective_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency category is not the revision in force'; END IF;
IF NOT EXISTS (SELECT 1 FROM deficiency_severity v WHERE v.id=NEW.severity_version_id
 AND v.organization_id=NEW.organization_id AND v.active AND v.effective_at<=NEW.recorded_at
 AND NOT EXISTS (SELECT 1 FROM deficiency_severity n WHERE n.organization_id=v.organization_id
  AND n.code=v.code AND n.revision>v.revision AND n.effective_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency severity is not an active level in force'; END IF;
IF NEW.kit_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM kit_instance k WHERE k.id=NEW.kit_id
 AND k.organization_id=NEW.organization_id AND k.vehicle_id=NEW.vehicle_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency kit is not a kit of the vehicle'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND ((r.command_type IN ('CHECK_RECORD','DEFICIENCY_REPORT') AND NEW.operation_ordinal=0)
 OR (r.command_type='SEAL_RESEAL' AND NEW.operation_ordinal>0 AND
 JSON_CONTAINS(r.response_body, JSON_OBJECT('id', NEW.id, 'ordinal', NEW.operation_ordinal),
 '$.deficiencies'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency receipt ordinal mismatch'; END IF;

IF NEW.item_requirement_version_id IS NOT NULL AND (NEW.item_id IS NULL OR NEW.kit_id IS NOT NULL
 OR NEW.compartment_id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM vehicle_item_requirement_version v
  WHERE v.id=NEW.item_requirement_version_id AND v.organization_id=NEW.organization_id
  AND v.vehicle_id=NEW.vehicle_id AND v.item_id=NEW.item_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency requirement does not fit its item target'; END IF;
END""",
    "cya_deficiency_immutable_bu": "CREATE TRIGGER cya_deficiency_immutable_bu BEFORE UPDATE ON deficiency FOR EACH ROW BEGIN IF NOT (BINARY OLD.id <=> BINARY NEW.id) OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id) OR NOT (BINARY OLD.command_id <=> BINARY NEW.command_id) OR NOT (BINARY OLD.recorded_at <=> BINARY NEW.recorded_at) OR NOT (BINARY OLD.actor_user_id <=> BINARY NEW.actor_user_id) OR NOT (BINARY OLD.actor_roles_at_time <=> BINARY NEW.actor_roles_at_time) OR NOT (BINARY OLD.operation_id <=> BINARY NEW.operation_id) OR NOT (BINARY OLD.reported_at <=> BINARY NEW.reported_at) OR NOT (BINARY OLD.reporter_id <=> BINARY NEW.reporter_id) OR NOT (BINARY OLD.category_version_id <=> BINARY NEW.category_version_id) OR NOT (BINARY OLD.severity_version_id <=> BINARY NEW.severity_version_id) OR NOT (BINARY OLD.summary <=> BINARY NEW.summary) OR NOT (BINARY OLD.description <=> BINARY NEW.description) OR NOT (BINARY OLD.vehicle_id <=> BINARY NEW.vehicle_id) OR NOT (BINARY OLD.item_id <=> BINARY NEW.item_id) OR NOT (BINARY OLD.kit_id <=> BINARY NEW.kit_id) OR NOT (BINARY OLD.compartment_id <=> BINARY NEW.compartment_id) OR NOT (OLD.operation_ordinal <=> NEW.operation_ordinal) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable deficiency header'; END IF; END",
    "cya_deficiency_acknowledgement_rule_bd": "CREATE TRIGGER cya_deficiency_acknowledgement_rule_bd BEFORE DELETE ON deficiency_acknowledgement_rule FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_acknowledgement_rule_bi": """CREATE TRIGGER cya_deficiency_acknowledgement_rule_bi
BEFORE INSERT ON deficiency_acknowledgement_rule FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND r.command_type='DEFICIENCY_ACKNOWLEDGEMENT_MAXIMUM_SET')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'acknowledgement maximum receipt attribution mismatch'; END IF;
IF NEW.maximum_days<1 OR NEW.maximum_days>30 OR NOT JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'acknowledgement maximum needs an administrator and 1 to 30 days'; END IF;
IF NEW.revision<>IFNULL((SELECT MAX(r.revision) FROM deficiency_acknowledgement_rule r
 WHERE r.organization_id=NEW.organization_id),0)+1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'acknowledgement maximum revision is not the next one'; END IF;
END""",
    "cya_deficiency_acknowledgement_rule_bu": "CREATE TRIGGER cya_deficiency_acknowledgement_rule_bu BEFORE UPDATE ON deficiency_acknowledgement_rule FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_affected_item_bd": "CREATE TRIGGER cya_deficiency_affected_item_bd BEFORE DELETE ON deficiency_affected_item FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_affected_item_bi": """CREATE TRIGGER cya_deficiency_affected_item_bi BEFORE INSERT ON deficiency_affected_item
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('CHECK_RECORD','DEFICIENCY_REPORT','SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'affected item receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM deficiency d WHERE d.id=NEW.deficiency_id
 AND d.organization_id=NEW.organization_id AND d.command_id=NEW.command_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'affected scope is fixed by the creating command'; END IF;

IF NEW.item_requirement_version_id IS NOT NULL AND (NEW.definition_id IS NULL OR NOT EXISTS (
 SELECT 1 FROM vehicle_item_requirement_version v WHERE v.id=NEW.item_requirement_version_id
  AND v.organization_id=NEW.organization_id AND v.vehicle_id=(SELECT d.vehicle_id FROM deficiency d WHERE d.id=NEW.deficiency_id) AND v.item_id=NEW.item_id
  AND v.requirement_id=(SELECT m.requirement_id FROM item_requirement_map m WHERE m.item_def_id=NEW.definition_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'affected item requirement does not fit the item row'; END IF;
END""",
    "cya_deficiency_affected_item_bu": "CREATE TRIGGER cya_deficiency_affected_item_bu BEFORE UPDATE ON deficiency_affected_item FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_age_rule_bd": "CREATE TRIGGER cya_deficiency_age_rule_bd BEFORE DELETE ON deficiency_age_rule FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_age_rule_bi": """CREATE TRIGGER cya_deficiency_age_rule_bi BEFORE INSERT ON deficiency_age_rule
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND r.command_type='DEFICIENCY_AGE_RULE_SET')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'age rule receipt attribution mismatch'; END IF;
IF ((JSON_EXTRACT(NEW.age_thresholds_days,'$[0]') IS NOT NULL AND (JSON_TYPE(JSON_EXTRACT(NEW.age_thresholds_days,'$[0]'))<>'INTEGER' OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[0]') AS SIGNED)<1 OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[0]') AS SIGNED)>3650)) OR (JSON_EXTRACT(NEW.age_thresholds_days,'$[1]') IS NOT NULL AND (JSON_TYPE(JSON_EXTRACT(NEW.age_thresholds_days,'$[1]'))<>'INTEGER' OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[1]') AS SIGNED)<1 OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[1]') AS SIGNED)>3650 OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[1]') AS SIGNED)<=CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[0]') AS SIGNED))) OR (JSON_EXTRACT(NEW.age_thresholds_days,'$[2]') IS NOT NULL AND (JSON_TYPE(JSON_EXTRACT(NEW.age_thresholds_days,'$[2]'))<>'INTEGER' OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[2]') AS SIGNED)<1 OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[2]') AS SIGNED)>3650 OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[2]') AS SIGNED)<=CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[1]') AS SIGNED))) OR (JSON_EXTRACT(NEW.age_thresholds_days,'$[3]') IS NOT NULL AND (JSON_TYPE(JSON_EXTRACT(NEW.age_thresholds_days,'$[3]'))<>'INTEGER' OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[3]') AS SIGNED)<1 OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[3]') AS SIGNED)>3650 OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[3]') AS SIGNED)<=CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[2]') AS SIGNED))) OR (JSON_EXTRACT(NEW.age_thresholds_days,'$[4]') IS NOT NULL AND (JSON_TYPE(JSON_EXTRACT(NEW.age_thresholds_days,'$[4]'))<>'INTEGER' OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[4]') AS SIGNED)<1 OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[4]') AS SIGNED)>3650 OR CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[4]') AS SIGNED)<=CAST(JSON_EXTRACT(NEW.age_thresholds_days,'$[3]') AS SIGNED))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'age thresholds must be ascending whole numbers of days'; END IF;
IF NEW.revision <> IFNULL((SELECT MAX(t.revision) FROM deficiency_age_rule t WHERE t.organization_id=NEW.organization_id), 0) + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'age rule revision is not the next one'; END IF;
END""",
    "cya_deficiency_age_rule_bu": "CREATE TRIGGER cya_deficiency_age_rule_bu BEFORE UPDATE ON deficiency_age_rule FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_category_bd": "CREATE TRIGGER cya_deficiency_category_bd BEFORE DELETE ON deficiency_category FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable category revision'",
    "cya_deficiency_category_bu": "CREATE TRIGGER cya_deficiency_category_bu BEFORE UPDATE ON deficiency_category FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable category revision'",
    "cya_deficiency_event_bd": "CREATE TRIGGER cya_deficiency_event_bd BEFORE DELETE ON deficiency_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_event_bi": """CREATE TRIGGER cya_deficiency_event_bi BEFORE INSERT ON deficiency_event
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('CHECK_RECORD','DEFICIENCY_REPORT','SEAL_RESEAL','CHECK_CORRECTION','CHECK_INVALIDATION','PAPER_ENTRY_BATCH_INVALIDATION','DEFICIENCY_REGRADE','DEFICIENCY_ASSIGN','DEFICIENCY_DEADLINE','DEFICIENCY_START_WORK','DEFICIENCY_DEPENDENCY_ENTER','DEFICIENCY_DEPENDENCY_REVISE','DEFICIENCY_DEPENDENCY_END','DEFICIENCY_PROGRESS_NOTE','DEFICIENCY_EXTENSION_REQUEST','DEFICIENCY_EXTENSION_DECIDE','DEFICIENCY_ESCALATION_ACKNOWLEDGE', 'DEFICIENCY_ADMINISTRATOR_CLOSE','DEFICIENCY_ADMINISTRATOR_REOPEN','DEFICIENCY_CORRECTION_RECORDED','DEFICIENCY_EMPTY_SCOPE_CLOSE','DEFICIENCY_SCOPE_EXPAND','DEFICIENCY_VERIFICATION_ADD','DEFICIENCY_CHECKS_SUSPEND','DEFICIENCY_CHECK_SUSPENSION_END'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency event receipt attribution mismatch'; END IF;
IF NEW.event_type='REPORTED' AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.command_type IN ('CHECK_RECORD','DEFICIENCY_REPORT','SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reported event needs a creating command'; END IF;
IF NEW.event_type IN ('REPORTED_IN_ERROR','CORRECTION_NOTICE') AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.command_type IN ('CHECK_CORRECTION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'correction effect needs a correction command'; END IF;
IF NEW.event_type='REOPENED' AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.command_type IN ('CHECK_INVALIDATION','PAPER_ENTRY_BATCH_INVALIDATION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reopening needs an invalidation command'; END IF;
IF NEW.event_type='SEVERITY_CHANGED' AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.command_type IN ('DEFICIENCY_REGRADE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'severity change needs a re-grade command'; END IF;
IF NEW.event_type='SEVERITY_CHANGED' AND (NOT EXISTS (SELECT 1 FROM deficiency_severity v
 WHERE v.id=NEW.severity_version_id AND v.organization_id=NEW.organization_id AND v.active
 AND v.effective_at<=NEW.recorded_at AND NOT EXISTS (SELECT 1 FROM deficiency_severity n
  WHERE n.organization_id=v.organization_id AND n.code=v.code AND n.revision>v.revision
  AND n.effective_at<=NEW.recorded_at))
 OR NOT EXISTS (SELECT 1 FROM deficiency_severity a JOIN deficiency_severity b
  ON b.organization_id=a.organization_id AND b.code<>a.code
  WHERE a.id=NEW.previous_severity_version_id AND b.id=NEW.severity_version_id
  AND a.organization_id=NEW.organization_id)
 OR NOT EXISTS (SELECT 1 FROM deficiency d WHERE d.id=NEW.deficiency_id
  AND d.organization_id=NEW.organization_id
  AND NEW.previous_severity_version_id <=> COALESCE((SELECT e.severity_version_id
   FROM deficiency_event e WHERE e.deficiency_id=d.id AND e.event_type='SEVERITY_CHANGED'
   ORDER BY e.sequence DESC LIMIT 1), d.severity_version_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'severity change must follow the current level and set another active level';
END IF;
IF NEW.event_type NOT IN ('REPORTED','SEVERITY_CHANGED','ASSIGNED','DEADLINE_SET','WORK_STARTED','DEPENDENCY_ENTERED','DEPENDENCY_REVISED','DEPENDENCY_ENDED','PROGRESS_NOTE','EXTENSION_REQUESTED','EXTENSION_DECIDED','ESCALATION_ACKNOWLEDGED','ADMINISTRATOR_CLOSED','ADMINISTRATOR_REOPENED','CORRECTION_RECORDED','EMPTY_SCOPE_CLOSED','VERIFICATION_CLOSED','VERIFICATION_FAILED','VERIFICATION_REOPENED','SCOPE_EXPANDED','VERIFICATION_ADDED','CHECKS_SUSPENDED','SUSPENSION_ENDED') AND NOT EXISTS (
 SELECT 1 FROM deficiency_evidence e
 JOIN check_record c ON c.id=e.check_id WHERE e.deficiency_id=NEW.deficiency_id
 AND e.organization_id=NEW.organization_id AND BINARY c.root_check_id=BINARY NEW.correction_ref)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the check chain does not support the deficiency'; END IF;
IF NEW.event_type IN ('REPORTED_IN_ERROR','CORRECTION_NOTICE') AND NOT EXISTS (
 SELECT 1 FROM check_event ev WHERE ev.organization_id=NEW.organization_id
 AND BINARY ev.root_check_id=BINARY NEW.correction_ref AND ev.event_type='CORRECTION'
 AND ev.command_id=NEW.command_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the chain was not corrected by this command'; END IF;
IF NEW.event_type='REOPENED' AND (NOT EXISTS (
 SELECT 1 FROM check_event ev WHERE ev.organization_id=NEW.organization_id
 AND BINARY ev.root_check_id=BINARY NEW.correction_ref AND ev.event_type='INVALIDATION'
 AND ev.command_id=NEW.command_id)
 OR NOT EXISTS (SELECT 1 FROM deficiency_event x WHERE x.id=NEW.predecessor_event_id
 AND x.deficiency_id=NEW.deficiency_id AND x.event_type='REPORTED_IN_ERROR'
 AND BINARY x.correction_ref=BINARY NEW.correction_ref))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the chain did not just cancel this deficiency or was not invalidated'; END IF;
IF NEW.event_type IN ('ASSIGNED','DEADLINE_SET','WORK_STARTED') AND NOT EXISTS (SELECT 1 FROM command_receipt r
 WHERE r.id=NEW.command_id AND r.command_type=CASE NEW.event_type WHEN 'ASSIGNED'
 THEN 'DEFICIENCY_ASSIGN' WHEN 'DEADLINE_SET' THEN 'DEFICIENCY_DEADLINE'
 ELSE 'DEFICIENCY_START_WORK' END)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event needs its own command'; END IF;
IF NEW.event_type IN ('ASSIGNED','DEADLINE_SET','WORK_STARTED') AND NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')
 OR (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPPLY_OFFICER"') AND EXISTS (SELECT 1 FROM deficiency d
  JOIN deficiency_category c ON c.id=d.category_version_id
  WHERE d.id=NEW.deficiency_id AND d.organization_id=NEW.organization_id AND c.supply_related))
 OR (JSON_CONTAINS(NEW.actor_roles_at_time,'"VEHICLE_OFFICER"') AND EXISTS (SELECT 1 FROM deficiency d
  JOIN deficiency_category c ON c.id=d.category_version_id
  WHERE d.id=NEW.deficiency_id AND d.organization_id=NEW.organization_id AND c.vehicle_related)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the actor may not assign or start work on this deficiency'; END IF;
IF NEW.event_type='DEADLINE_SET' AND NEW.deadline<=NEW.recorded_at
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a deadline must lie after the instant it is set'; END IF;
IF NEW.assignee_id IS NOT NULL AND NEW.event_type IN ('REPORTED','ASSIGNED') AND NOT EXISTS (
 SELECT 1 FROM `user` u JOIN role_grant g ON g.user_id=u.id AND g.organization_id=u.organization_id
 WHERE u.id=NEW.assignee_id AND u.organization_id=NEW.organization_id AND u.active
 AND g.action='GRANT' AND g.role IN ('CREW','EMT','SUPERVISOR','SUPPLY_OFFICER','VEHICLE_OFFICER') AND g.recorded_at<=NEW.recorded_at
 AND NOT EXISTS (SELECT 1 FROM role_grant x WHERE x.prior_grant_id=g.id
  AND x.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the assignee is not an active Crew, Supervisor, Supply Officer or Vehicle Officer'; END IF;
IF NEW.event_type IN ('DEPENDENCY_ENTERED','DEPENDENCY_REVISED','DEPENDENCY_ENDED','PROGRESS_NOTE') AND NOT EXISTS (SELECT 1 FROM command_receipt r
 WHERE r.id=NEW.command_id AND r.command_type=CASE NEW.event_type
 WHEN 'DEPENDENCY_ENTERED' THEN 'DEFICIENCY_DEPENDENCY_ENTER'
 WHEN 'DEPENDENCY_REVISED' THEN 'DEFICIENCY_DEPENDENCY_REVISE'
 WHEN 'DEPENDENCY_ENDED' THEN 'DEFICIENCY_DEPENDENCY_END'
 ELSE 'DEFICIENCY_PROGRESS_NOTE' END)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'dependency or note event needs its own command'; END IF;
IF NEW.event_type IN ('DEPENDENCY_ENTERED','DEPENDENCY_REVISED','DEPENDENCY_ENDED','PROGRESS_NOTE') AND NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"CREW"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time,'"EMT"') OR JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')
 OR (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPPLY_OFFICER"') AND EXISTS (SELECT 1 FROM deficiency d
  JOIN deficiency_category c ON c.id=d.category_version_id
  WHERE d.id=NEW.deficiency_id AND d.organization_id=NEW.organization_id AND c.supply_related))
 OR (JSON_CONTAINS(NEW.actor_roles_at_time,'"VEHICLE_OFFICER"') AND EXISTS (SELECT 1 FROM deficiency d
  JOIN deficiency_category c ON c.id=d.category_version_id
  WHERE d.id=NEW.deficiency_id AND d.organization_id=NEW.organization_id AND c.vehicle_related)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the actor may not update the dependency or add a note on this deficiency';
END IF;
IF NEW.follow_up_at IS NOT NULL AND NEW.follow_up_at<=NEW.recorded_at
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a follow-up date must lie after the instant it is set'; END IF;
IF NEW.event_type IN ('EXTENSION_REQUESTED','EXTENSION_DECIDED') AND NOT EXISTS (SELECT 1 FROM command_receipt r
 WHERE r.id=NEW.command_id AND r.command_type=CASE NEW.event_type
 WHEN 'EXTENSION_REQUESTED' THEN 'DEFICIENCY_EXTENSION_REQUEST'
 ELSE 'DEFICIENCY_EXTENSION_DECIDE' END)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'extension event needs its own command'; END IF;
IF NEW.event_type='EXTENSION_REQUESTED' AND NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"CREW"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time,'"EMT"') OR JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')
 OR (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPPLY_OFFICER"') AND EXISTS (SELECT 1 FROM deficiency_projection p
  WHERE p.deficiency_id=NEW.deficiency_id AND p.organization_id=NEW.organization_id
  AND p.assignee_id=NEW.actor_user_id))
 OR (JSON_CONTAINS(NEW.actor_roles_at_time,'"VEHICLE_OFFICER"') AND EXISTS (SELECT 1 FROM deficiency_projection p
  WHERE p.deficiency_id=NEW.deficiency_id AND p.organization_id=NEW.organization_id
  AND p.assignee_id=NEW.actor_user_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the actor may not request an extension on this deficiency'; END IF;
IF NEW.event_type='EXTENSION_DECIDED' AND NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a supervisor or administrator may decide an extension'; END IF;
IF NEW.event_type='EXTENSION_REQUESTED' AND (NEW.proposed_deadline<=NEW.recorded_at
 OR (SELECT e.deadline FROM deficiency_event e WHERE e.deficiency_id=NEW.deficiency_id AND e.deadline IS NOT NULL ORDER BY e.sequence DESC LIMIT 1) IS NULL OR NEW.proposed_deadline<=(SELECT e.deadline FROM deficiency_event e WHERE e.deficiency_id=NEW.deficiency_id AND e.deadline IS NOT NULL ORDER BY e.sequence DESC LIMIT 1))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an extension asks for a later date than the one governing'; END IF;
IF NEW.event_type='EXTENSION_DECIDED' AND NEW.deadline IS NOT NULL
 AND (NEW.deadline<=NEW.recorded_at OR NEW.deadline<=(SELECT e.deadline FROM deficiency_event e WHERE e.deficiency_id=NEW.deficiency_id AND e.deadline IS NOT NULL ORDER BY e.sequence DESC LIMIT 1))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a decided date must lie after the instant and the governing deadline'; END IF;
IF NEW.event_type='EXTENSION_DECIDED' AND NOT EXISTS (SELECT 1 FROM deficiency_event q
 WHERE q.id=NEW.request_event_id AND q.organization_id=NEW.organization_id
 AND q.deficiency_id=NEW.deficiency_id AND q.event_type='EXTENSION_REQUESTED'
 AND NOT EXISTS (SELECT 1 FROM deficiency_event b WHERE b.deficiency_id=q.deficiency_id
  AND b.sequence>q.sequence AND b.deadline IS NOT NULL AND b.event_type<>'EXTENSION_DECIDED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a decision must answer a request not superseded by a later deadline'; END IF;
IF NEW.event_type='EXTENSION_DECIDED' AND NEW.decision='APPROVED' AND NOT EXISTS (
 SELECT 1 FROM deficiency_event q WHERE q.id=NEW.request_event_id
 AND q.proposed_deadline=NEW.deadline)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an approval carries exactly the requested date'; END IF;
IF NEW.event_type='ESCALATION_ACKNOWLEDGED' AND
 (NEW.acknowledgement_until<=NEW.recorded_at OR NEW.from_status NOT IN
 ('OPEN','IN_PROGRESS','AWAITING_EXTERNAL_DEPENDENCY','PENDING_VERIFICATION')
 OR NEW.to_status<>NEW.from_status OR NEW.explanation IS NULL OR TRIM(NEW.explanation)=''
 OR NEW.action_plan IS NULL OR TRIM(NEW.action_plan)=''
 OR DATEDIFF(NEW.acknowledgement_until,NEW.recorded_at)<1
 OR (DATEDIFF(NEW.acknowledgement_until,NEW.recorded_at)=1
  AND TIME(NEW.acknowledgement_until)<TIME(NEW.recorded_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'acknowledgement fields or status are invalid'; END IF;
IF NEW.event_type='ESCALATION_ACKNOWLEDGED' AND NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id
 AND r.command_type='DEFICIENCY_ESCALATION_ACKNOWLEDGE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'acknowledgement needs its own command'; END IF;
IF NEW.event_type='ESCALATION_ACKNOWLEDGED' AND NOT
 (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a supervisor or administrator may acknowledge escalation'; END IF;
IF NEW.event_type='ESCALATION_ACKNOWLEDGED' AND NOT EXISTS (
 SELECT 1 FROM deficiency_acknowledgement_rule r WHERE r.organization_id=NEW.organization_id
 AND r.recorded_at<=NEW.recorded_at
 AND (
  DATEDIFF(NEW.acknowledgement_until,NEW.recorded_at)<r.maximum_days
  OR (DATEDIFF(NEW.acknowledgement_until,NEW.recorded_at)=r.maximum_days
   AND TIME(NEW.acknowledgement_until)<=TIME(NEW.recorded_at)))
 AND NOT EXISTS (SELECT 1 FROM deficiency_acknowledgement_rule n
  WHERE n.organization_id=r.organization_id AND n.revision>r.revision
  AND n.recorded_at<=NEW.recorded_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'acknowledgement exceeds the configured maximum'; END IF;
IF NEW.event_type IN ('ADMINISTRATOR_CLOSED','ADMINISTRATOR_REOPENED') AND
 NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.command_type=CASE NEW.event_type WHEN 'ADMINISTRATOR_CLOSED'
 THEN 'DEFICIENCY_ADMINISTRATOR_CLOSE' ELSE 'DEFICIENCY_ADMINISTRATOR_REOPEN' END)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'administrator closure needs its own command'; END IF;
IF NEW.event_type IN ('ADMINISTRATOR_CLOSED','ADMINISTRATOR_REOPENED') AND
 NOT JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only an administrator may close or reopen a deficiency'; END IF;
IF NEW.event_type='ADMINISTRATOR_CLOSED' AND
 (NEW.from_status NOT IN ('OPEN','IN_PROGRESS','AWAITING_EXTERNAL_DEPENDENCY','PENDING_VERIFICATION')
 OR NEW.to_status<>'CLOSED_ADMINISTRATOR')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'administrator close must close an active deficiency'; END IF;
IF NEW.event_type='ADMINISTRATOR_REOPENED' AND
 (NEW.from_status NOT IN ('CLOSED_ADMINISTRATOR','CLOSED_UNVERIFIABLE') OR NEW.to_status<>'OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only an administrator-closed deficiency can be reopened'; END IF;
IF JSON_TYPE(NEW.suspensions_ended)<>'ARRAY'
 OR (NEW.event_type NOT IN ('REPORTED_IN_ERROR','ADMINISTRATOR_CLOSED','EMPTY_SCOPE_CLOSED','VERIFICATION_CLOSED','SUSPENSION_ENDED') AND JSON_LENGTH(NEW.suspensions_ended)<>0)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a closing event or an early end ends check suspensions'; END IF;
IF NEW.event_type IN ('REPORTED_IN_ERROR','ADMINISTRATOR_CLOSED','EMPTY_SCOPE_CLOSED','VERIFICATION_CLOSED') AND (
 EXISTS (SELECT 1 FROM JSON_TABLE(NEW.suspensions_ended,'$[*]' COLUMNS(n FOR ORDINALITY, sid VARCHAR(64) PATH '$')) j
  WHERE JSON_TYPE(JSON_EXTRACT(NEW.suspensions_ended,CONCAT('$[',j.n-1,']')))<>'STRING'
  OR NOT EXISTS (SELECT 1 FROM check_suspension s WHERE s.deficiency_id=NEW.deficiency_id
 AND s.organization_id=NEW.organization_id AND s.action='START'
 AND NOT EXISTS (SELECT 1 FROM check_suspension x WHERE x.prior_suspension_id=s.id) AND BINARY s.id=BINARY j.sid))
 OR (SELECT COUNT(DISTINCT CAST(j.sid AS BINARY)) FROM JSON_TABLE(NEW.suspensions_ended,'$[*]' COLUMNS(n FOR ORDINALITY, sid VARCHAR(64) PATH '$')) j)
  <>JSON_LENGTH(NEW.suspensions_ended)
 OR (SELECT COUNT(*) FROM check_suspension s WHERE s.deficiency_id=NEW.deficiency_id
 AND s.organization_id=NEW.organization_id AND s.action='START'
 AND NOT EXISTS (SELECT 1 FROM check_suspension x WHERE x.prior_suspension_id=s.id))<>JSON_LENGTH(NEW.suspensions_ended))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a closing event must list exactly the check suspensions in force'; END IF;
IF NEW.event_type='CORRECTION_RECORDED' AND
 (NEW.from_status<>'IN_PROGRESS' OR NEW.to_status<>'PENDING_VERIFICATION' OR
  NEW.explanation IS NOT NULL OR NEW.correction_ref IS NOT NULL OR NEW.assignee_id IS NOT NULL OR
  NEW.deadline IS NOT NULL OR NEW.proposed_deadline IS NOT NULL OR NEW.follow_up_at IS NOT NULL OR
  NEW.acknowledgement_until IS NOT NULL OR NEW.action_plan IS NOT NULL OR
  NEW.decision IS NOT NULL OR NEW.request_event_id IS NOT NULL OR
  JSON_TYPE(NEW.suspensions_ended)<>'ARRAY' OR JSON_LENGTH(NEW.suspensions_ended)<>0)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'correction event shape is invalid'; END IF;
IF NEW.event_type='CORRECTION_RECORDED' AND NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id
 AND r.command_type='DEFICIENCY_CORRECTION_RECORDED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'correction event needs its own command'; END IF;
IF NEW.event_type='EMPTY_SCOPE_CLOSED' AND NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id
 AND r.command_type='DEFICIENCY_EMPTY_SCOPE_CLOSE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'empty-scope closure needs its own command'; END IF;
IF NEW.event_type='EMPTY_SCOPE_CLOSED' AND NOT (
 JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"') OR
 JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a supervisor or administrator may close an empty-scope deficiency'; END IF;
IF NEW.event_type='EMPTY_SCOPE_CLOSED' AND
 (NEW.from_status NOT IN ('OPEN','IN_PROGRESS','AWAITING_EXTERNAL_DEPENDENCY')
 OR NEW.to_status<>'CLOSED_UNVERIFIABLE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'empty-scope close must close an active deficiency'; END IF;
IF NEW.event_type='ADMINISTRATOR_REOPENED' AND
 (NEW.from_status NOT IN ('CLOSED_ADMINISTRATOR','CLOSED_UNVERIFIABLE') OR NEW.to_status<>'OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only an explicitly closed deficiency can be reopened'; END IF;
IF NEW.event_type IN ('VERIFICATION_CLOSED','VERIFICATION_FAILED') AND (
 NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.command_type='CHECK_RECORD')
 OR NOT EXISTS (SELECT 1 FROM check_record c WHERE c.id=NEW.verification_check_id
  AND c.organization_id=NEW.organization_id AND c.command_id=NEW.command_id
  AND c.recorded_at=NEW.recorded_at AND c.actor_user_id <=> NEW.actor_user_id
  AND c.predecessor_check_id IS NULL AND c.purpose='VERIFICATION'
  AND c.verification_for_deficiency_id=NEW.deficiency_id
  AND c.outcome=IF(NEW.event_type='VERIFICATION_CLOSED','PASSED','FAILED')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification event does not match its check'; END IF;
IF NEW.event_type='VERIFICATION_CLOSED' AND (
 NOT EXISTS (SELECT 1 FROM verification_scope_row s WHERE s.deficiency_id=NEW.deficiency_id
  AND s.organization_id=NEW.organization_id)
 OR EXISTS (SELECT 1 FROM verification_scope_row s WHERE s.deficiency_id=NEW.deficiency_id
  AND s.organization_id=NEW.organization_id
  AND s.scope_revision=(SELECT MAX(x.scope_revision) FROM verification_scope_row x
   WHERE x.deficiency_id=s.deficiency_id)
  AND NOT EXISTS (SELECT 1 FROM check_record q WHERE q.organization_id=NEW.organization_id
   AND q.purpose='VERIFICATION' AND q.verification_for_deficiency_id=NEW.deficiency_id
   AND q.item_id=s.item_id AND (BINARY COALESCE(q.kit_id,(SELECT rv.requirement_id FROM vehicle_item_requirement_version rv WHERE rv.id=q.item_requirement_version_id),'00000000-0000-0000-0000-000000000000')=BINARY s.instance_key OR (q.kit_id IS NULL AND s.item_requirement_version_id IS NULL AND BINARY s.instance_key=BINARY '00000000-0000-0000-0000-000000000000'))
   AND q.verification_scope_revision<=s.scope_revision AND EXISTS (SELECT 1 FROM verification_scope_row l WHERE l.deficiency_id=s.deficiency_id AND l.scope_revision=q.verification_scope_revision AND l.correction_event_id=s.correction_event_id)
   AND q.outcome='PASSED' AND q.recorded_at>s.required_after AND q.recorded_at<=NEW.recorded_at
   AND NOT EXISTS (SELECT 1 FROM check_record n WHERE n.predecessor_check_id=q.id)
   AND NOT EXISTS (SELECT 1 FROM check_event ie WHERE ie.root_check_id=q.root_check_id
    AND ie.event_type='INVALIDATION' AND ie.recorded_at<=NEW.recorded_at)))
 OR EXISTS (SELECT 1 FROM deficiency_evidence de
  JOIN check_record dc ON dc.id=de.check_id
  JOIN check_event ie ON ie.root_check_id=dc.root_check_id AND ie.event_type='INVALIDATION'
  WHERE de.deficiency_id=NEW.deficiency_id AND de.organization_id=NEW.organization_id
  AND ie.recorded_at<=NEW.recorded_at)
  OR EXISTS (SELECT 1 FROM verification_scope_row o
  JOIN verification_scope_row top ON top.deficiency_id=o.deficiency_id
   AND top.correction_event_id=o.correction_event_id
   AND top.scope_revision=(SELECT MAX(x.scope_revision) FROM verification_scope_row x
    WHERE x.deficiency_id=NEW.deficiency_id)
  WHERE o.deficiency_id=NEW.deficiency_id AND o.organization_id=NEW.organization_id
  AND NOT EXISTS (SELECT 1 FROM verification_scope_row y WHERE y.deficiency_id=o.deficiency_id
   AND y.scope_revision=top.scope_revision AND y.item_id=o.item_id
   AND BINARY y.instance_key=BINARY o.instance_key))
 OR NEW.from_status<>'PENDING_VERIFICATION' OR NEW.to_status<>'CLOSED_VERIFIED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification closure needs every scope row satisfied and no invalidated support'; END IF;
IF NEW.event_type='VERIFICATION_FAILED' AND
 (NEW.from_status<>'PENDING_VERIFICATION' OR NEW.to_status<>'IN_PROGRESS')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'failed verification must return a pending deficiency to work'; END IF;
IF NEW.event_type='VERIFICATION_REOPENED' AND (
 NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id
  AND r.command_type IN ('CHECK_INVALIDATION','CHECK_CORRECTION'))
 OR NOT EXISTS (SELECT 1 FROM check_record c WHERE c.id=NEW.verification_check_id
  AND c.organization_id=NEW.organization_id AND c.predecessor_check_id IS NULL
  AND c.purpose='VERIFICATION' AND c.verification_for_deficiency_id=NEW.deficiency_id
  AND EXISTS (SELECT 1 FROM verification_scope_row cr
   WHERE cr.deficiency_id=NEW.deficiency_id AND cr.scope_revision=(SELECT k.verification_scope_revision FROM deficiency_event z
  JOIN check_record k ON k.id=z.verification_check_id
  WHERE z.deficiency_id=NEW.deficiency_id AND z.event_type='VERIFICATION_CLOSED'
  ORDER BY z.sequence DESC LIMIT 1)
   AND c.verification_scope_revision<=cr.scope_revision AND EXISTS (SELECT 1 FROM verification_scope_row l WHERE l.deficiency_id=cr.deficiency_id AND l.scope_revision=c.verification_scope_revision AND l.correction_event_id=cr.correction_event_id))
  AND EXISTS (SELECT 1 FROM check_event ev WHERE ev.root_check_id=c.id
   AND ev.organization_id=NEW.organization_id AND ev.command_id=NEW.command_id
   AND ev.event_type IN ('INVALIDATION','CORRECTION')))
 OR NOT EXISTS (SELECT 1 FROM verification_scope_row s WHERE s.deficiency_id=NEW.deficiency_id
  AND s.organization_id=NEW.organization_id AND s.scope_revision=(SELECT k.verification_scope_revision FROM deficiency_event z
  JOIN check_record k ON k.id=z.verification_check_id
  WHERE z.deficiency_id=NEW.deficiency_id AND z.event_type='VERIFICATION_CLOSED'
  ORDER BY z.sequence DESC LIMIT 1)
  AND NOT EXISTS (SELECT 1 FROM check_record q WHERE q.organization_id=NEW.organization_id
   AND q.purpose='VERIFICATION' AND q.verification_for_deficiency_id=NEW.deficiency_id
   AND q.item_id=s.item_id AND (BINARY COALESCE(q.kit_id,(SELECT rv.requirement_id FROM vehicle_item_requirement_version rv WHERE rv.id=q.item_requirement_version_id),'00000000-0000-0000-0000-000000000000')=BINARY s.instance_key OR (q.kit_id IS NULL AND s.item_requirement_version_id IS NULL AND BINARY s.instance_key=BINARY '00000000-0000-0000-0000-000000000000'))
   AND q.verification_scope_revision<=s.scope_revision AND EXISTS (SELECT 1 FROM verification_scope_row l WHERE l.deficiency_id=s.deficiency_id AND l.scope_revision=q.verification_scope_revision AND l.correction_event_id=s.correction_event_id)
   AND q.outcome='PASSED' AND q.recorded_at>s.required_after AND q.recorded_at<=NEW.recorded_at
   AND NOT EXISTS (SELECT 1 FROM check_record n WHERE n.predecessor_check_id=q.id)
   AND NOT EXISTS (SELECT 1 FROM check_event ie WHERE ie.root_check_id=q.root_check_id
    AND ie.event_type='INVALIDATION' AND ie.recorded_at<=NEW.recorded_at)))
 OR NEW.from_status<>'CLOSED_VERIFIED' OR NEW.to_status<>'OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification reopening needs a lost Pass of the closing revision'; END IF;
IF NEW.event_type IN ('SCOPE_EXPANDED','VERIFICATION_ADDED') AND (
 NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.command_type=IF(NEW.event_type='SCOPE_EXPANDED',
  'DEFICIENCY_SCOPE_EXPAND','DEFICIENCY_VERIFICATION_ADD'))
 OR NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"') OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion needs its own command and a supervisor or administrator'; END IF;
IF NEW.event_type='SCOPE_EXPANDED' AND (NEW.from_status<>'PENDING_VERIFICATION'
 OR NEW.to_status<>'PENDING_VERIFICATION' OR NEW.deadline IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion keeps a pending deficiency pending'; END IF;
IF NEW.event_type='VERIFICATION_ADDED' AND (NEW.from_status<>'CLOSED_VERIFIED'
 OR NEW.to_status<>'OPEN' OR NEW.deadline IS NULL OR NEW.deadline<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'added verification reopens a verified closure with a future deadline'; END IF;
IF NEW.event_type='CHECKS_SUSPENDED' AND (
 NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.command_type='DEFICIENCY_CHECKS_SUSPEND')
 OR NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"') OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')) OR NEW.from_status NOT IN ('OPEN','IN_PROGRESS','AWAITING_EXTERNAL_DEPENDENCY','PENDING_VERIFICATION') OR NEW.to_status<>NEW.from_status)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a check suspension needs its own command, a supervisor or administrator and an active deficiency'; END IF;
IF NEW.event_type='SUSPENSION_ENDED' AND (
 NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.command_type='DEFICIENCY_CHECK_SUSPENSION_END')
 OR NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"') OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"')) OR NEW.from_status NOT IN ('OPEN','IN_PROGRESS','AWAITING_EXTERNAL_DEPENDENCY','PENDING_VERIFICATION') OR NEW.to_status<>NEW.from_status
 OR JSON_TYPE(NEW.suspensions_ended)<>'ARRAY' OR JSON_LENGTH(NEW.suspensions_ended)<>1
 OR JSON_TYPE(JSON_EXTRACT(NEW.suspensions_ended,'$[0]'))<>'STRING'
 OR NOT EXISTS (SELECT 1 FROM check_suspension s WHERE s.deficiency_id=NEW.deficiency_id
 AND s.organization_id=NEW.organization_id AND s.action='START'
 AND NOT EXISTS (SELECT 1 FROM check_suspension x WHERE x.prior_suspension_id=s.id)
  AND BINARY s.id=BINARY JSON_UNQUOTE(JSON_EXTRACT(NEW.suspensions_ended,'$[0]'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an early suspension end needs its own command, a supervisor or administrator, an active deficiency and one suspension in force'; END IF;
IF NEW.sequence=1 THEN
 IF NEW.event_type<>'REPORTED' OR NOT EXISTS (SELECT 1 FROM deficiency d
  WHERE d.id=NEW.deficiency_id AND d.organization_id=NEW.organization_id
  AND d.command_id=NEW.command_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'first deficiency event must report its header'; END IF;
ELSE
 IF NOT EXISTS (SELECT 1 FROM deficiency_event p WHERE p.id=NEW.predecessor_event_id
  AND p.organization_id=NEW.organization_id AND p.deficiency_id=NEW.deficiency_id
  AND p.sequence=NEW.sequence-1 AND p.recorded_at<=NEW.recorded_at
  AND p.to_status<=>NEW.from_status)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency event transition mismatch'; END IF;
END IF;
END""",
    "cya_deficiency_event_bu": "CREATE TRIGGER cya_deficiency_event_bu BEFORE UPDATE ON deficiency_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_evidence_bd": "CREATE TRIGGER cya_deficiency_evidence_bd BEFORE DELETE ON deficiency_evidence FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_evidence_bi": """CREATE TRIGGER cya_deficiency_evidence_bi BEFORE INSERT ON deficiency_evidence
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('CHECK_RECORD','DEFICIENCY_REPORT','SEAL_RESEAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency evidence receipt attribution mismatch'; END IF;
IF NEW.check_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM check_record c
 JOIN deficiency d ON d.id=NEW.deficiency_id AND d.organization_id=NEW.organization_id
 WHERE c.id=NEW.check_id AND c.organization_id=NEW.organization_id
 AND c.recorded_at<=NEW.recorded_at AND c.vehicle_id=d.vehicle_id
 AND c.outcome IN ('FAILED','UNABLE_TO_INSPECT'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'evidence check does not support the deficiency'; END IF;
IF NEW.seal_inspection_item_id IS NOT NULL AND NOT EXISTS
 (SELECT 1 FROM seal_inspection_item i JOIN seal_inspection s ON s.id=i.inspection_id
 JOIN seal_event e ON e.id=s.reseal_id JOIN deficiency d ON d.id=NEW.deficiency_id
 WHERE i.id=NEW.seal_inspection_item_id AND i.organization_id=NEW.organization_id
 AND s.organization_id=NEW.organization_id AND e.organization_id=NEW.organization_id
 AND d.organization_id=NEW.organization_id AND d.command_id=NEW.command_id
 AND i.command_id=NEW.command_id AND i.outcome='FAILED' AND e.vehicle_id=d.vehicle_id
 AND d.item_id=i.item_id AND d.kit_id <=> i.kit_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal item evidence mismatch'; END IF;
IF NEW.seal_kit_count_id IS NOT NULL AND NOT EXISTS
 (SELECT 1 FROM seal_inspection_kit_count c JOIN seal_inspection s ON s.id=c.inspection_id
 JOIN seal_event e ON e.id=s.reseal_id JOIN vehicle_kit_requirement r ON r.id=c.kit_requirement_id
 JOIN kit_definition k ON k.id=r.definition_id JOIN deficiency d ON d.id=NEW.deficiency_id
 WHERE c.id=NEW.seal_kit_count_id AND c.organization_id=NEW.organization_id
 AND s.organization_id=NEW.organization_id AND e.organization_id=NEW.organization_id
 AND r.organization_id=NEW.organization_id AND k.organization_id=NEW.organization_id
 AND d.organization_id=NEW.organization_id AND d.command_id=NEW.command_id
 AND c.command_id=NEW.command_id AND c.count<>r.required_count
 AND e.vehicle_id=d.vehicle_id AND d.item_id=k.presence_item_id AND d.kit_id IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'seal kit count evidence mismatch'; END IF;
END""",
    "cya_deficiency_evidence_bu": "CREATE TRIGGER cya_deficiency_evidence_bu BEFORE UPDATE ON deficiency_evidence FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_link_bd": "CREATE TRIGGER cya_deficiency_link_bd BEFORE DELETE ON deficiency_link FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_link_bi": """CREATE TRIGGER cya_deficiency_link_bi BEFORE INSERT ON deficiency_link
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('DEFICIENCY_REPORT','DEFICIENCY_LINK_ADD','DEFICIENCY_LINK_REMOVE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency link receipt attribution mismatch'; END IF;
IF NEW.link_type='ADD' AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.command_type IN ('DEFICIENCY_REPORT','DEFICIENCY_LINK_ADD'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'link added by a removal command'; END IF;
IF NEW.link_type='REMOVE' AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.command_type='DEFICIENCY_LINK_REMOVE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'link removed by an adding command'; END IF;
IF NEW.prior_link_event_id IS NULL THEN
 IF NEW.link_type<>'ADD' OR EXISTS (SELECT 1 FROM deficiency_link x
  WHERE x.organization_id=NEW.organization_id AND x.lower_id=NEW.lower_id
  AND x.upper_id=NEW.upper_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'first link event must add an unlinked pair'; END IF;
ELSE
 IF NOT EXISTS (SELECT 1 FROM deficiency_link p WHERE p.id=NEW.prior_link_event_id
  AND p.organization_id=NEW.organization_id AND p.lower_id=NEW.lower_id
  AND p.upper_id=NEW.upper_id AND p.link_type<>NEW.link_type)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'link event must alternate on its own pair'; END IF;
END IF;
END""",
    "cya_deficiency_link_bu": "CREATE TRIGGER cya_deficiency_link_bu BEFORE UPDATE ON deficiency_link FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_lock_immutable_bu": "CREATE TRIGGER `cya_deficiency_lock_immutable_bu` BEFORE UPDATE ON `deficiency_lock` FOR EACH ROW BEGIN IF NOT (BINARY OLD.`id` <=> BINARY NEW.`id`) OR NOT (BINARY OLD.`organization_id` <=> BINARY NEW.`organization_id`) OR NOT (BINARY OLD.`deficiency_id` <=> BINARY NEW.`deficiency_id`) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable header fields'; END IF; END",
    "cya_deficiency_photo_bd": "CREATE TRIGGER `cya_deficiency_photo_bd` BEFORE DELETE ON `deficiency_photo` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_photo_bi": """CREATE TRIGGER `cya_deficiency_photo_bi` BEFORE INSERT ON `deficiency_photo` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
        AND r.command_type='DEFICIENCY_PHOTO_ADD')
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo receipt attribution mismatch';
       END IF; END""",
    "cya_deficiency_photo_bu": "CREATE TRIGGER `cya_deficiency_photo_bu` BEFORE UPDATE ON `deficiency_photo` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_photo_event_bd": "CREATE TRIGGER `cya_deficiency_photo_event_bd` BEFORE DELETE ON `deficiency_photo_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_photo_event_bi": """CREATE TRIGGER `cya_deficiency_photo_event_bi` BEFORE INSERT ON `deficiency_photo_event` FOR EACH ROW BEGIN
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
   END IF; END""",
    "cya_deficiency_photo_event_bu": "CREATE TRIGGER `cya_deficiency_photo_event_bu` BEFORE UPDATE ON `deficiency_photo_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_place_bd": "CREATE TRIGGER `cya_deficiency_place_bd` BEFORE DELETE ON `deficiency_place` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_place_bi": """CREATE TRIGGER cya_deficiency_place_bi BEFORE INSERT ON deficiency_place
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='DEFICIENCY_PLACE_ASSIGN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency place receipt attribution mismatch'; END IF;
IF NOT (JSON_CONTAINS(NEW.actor_roles_at_time,'"SUPERVISOR"')
 OR JSON_CONTAINS(NEW.actor_roles_at_time,'"ADMINISTRATOR"'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a Supervisor or Administrator assigns a deficiency place'; END IF;
IF NOT EXISTS (SELECT 1 FROM deficiency d WHERE d.id=NEW.deficiency_id
 AND d.organization_id=NEW.organization_id AND d.vehicle_id=NEW.vehicle_id AND d.item_id=NEW.item_id
 AND d.kit_id IS NULL AND d.compartment_id IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a deficiency place needs a deficiency on that vehicle and item outside a kit';
END IF;
IF (NEW.compartment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM compartment c
  WHERE c.id=NEW.compartment_id AND c.vehicle_id=NEW.vehicle_id
  AND c.stable_slot_id=NEW.place_slot_id))
 OR (NEW.system_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM vehicle_system s
  WHERE s.id=NEW.system_id AND s.vehicle_id=NEW.vehicle_id
  AND s.stable_slot_id=NEW.place_slot_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a deficiency place names a position of another vehicle'; END IF;
END""",
    "cya_deficiency_place_bu": "CREATE TRIGGER `cya_deficiency_place_bu` BEFORE UPDATE ON `deficiency_place` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_projection_immutable_bu": "CREATE TRIGGER cya_deficiency_projection_immutable_bu BEFORE UPDATE ON deficiency_projection FOR EACH ROW BEGIN IF NOT (BINARY OLD.id <=> BINARY NEW.id) OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id) OR NOT (BINARY OLD.deficiency_id <=> BINARY NEW.deficiency_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable projection anchor'; END IF; END",
    "cya_deficiency_requirement_map_bd": "CREATE TRIGGER `cya_deficiency_requirement_map_bd` BEFORE DELETE ON `deficiency_requirement_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_requirement_map_bi": """CREATE TRIGGER cya_deficiency_requirement_map_bi BEFORE INSERT ON deficiency_requirement_map
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='ITEM_REQUIREMENT_CUTOVER')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'deficiency requirement map receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM deficiency d JOIN deficiency_place p ON p.deficiency_id=d.id
 WHERE d.id=NEW.deficiency_id AND d.organization_id=NEW.organization_id AND d.vehicle_id=NEW.vehicle_id
 AND d.item_id=NEW.item_id AND d.kit_id IS NULL AND d.compartment_id IS NULL
 AND d.item_requirement_version_id IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a deficiency requirement map needs a placed loose-item deficiency'; END IF;
IF NOT EXISTS (SELECT 1 FROM vehicle_item_requirement_version v
 WHERE v.id=NEW.requirement_version_id AND v.organization_id=NEW.organization_id
 AND v.requirement_id=NEW.requirement_id AND v.vehicle_id=NEW.vehicle_id
 AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a deficiency requirement map names a requirement of its vehicle and item';
END IF;
END""",
    "cya_deficiency_requirement_map_bu": "CREATE TRIGGER `cya_deficiency_requirement_map_bu` BEFORE UPDATE ON `deficiency_requirement_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_scope_expansion_bd": "CREATE TRIGGER cya_deficiency_scope_expansion_bd BEFORE DELETE ON deficiency_scope_expansion FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_scope_expansion_bi": """CREATE TRIGGER cya_deficiency_scope_expansion_bi BEFORE INSERT ON deficiency_scope_expansion
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND r.command_type IN ('DEFICIENCY_SCOPE_EXPAND','DEFICIENCY_VERIFICATION_ADD'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM deficiency_event e WHERE e.id=NEW.event_id
 AND e.organization_id=NEW.organization_id AND e.deficiency_id=NEW.deficiency_id
 AND e.command_id=NEW.command_id AND e.recorded_at=NEW.recorded_at
 AND e.event_type IN ('SCOPE_EXPANDED','VERIFICATION_ADDED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion must belong to the event of this command'; END IF;
IF NOT (BINARY NEW.instance_key <=> BINARY COALESCE(NEW.kit_instance_id,(SELECT rv.requirement_id FROM vehicle_item_requirement_version rv WHERE rv.id=NEW.item_requirement_version_id),'00000000-0000-0000-0000-000000000000'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion instance key mismatch'; END IF;
IF (NEW.kit_instance_id IS NULL AND EXISTS (SELECT 1 FROM checklist_item_def cd
 WHERE cd.id=NEW.definition_id AND cd.kit_id IS NOT NULL)) OR
 (NEW.definition_id IS NOT NULL AND NEW.kit_instance_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM checklist_item_def cd
  JOIN kit_instance ref ON ref.id=cd.kit_id
  LEFT JOIN kit_assignment_event ref_first ON ref_first.kit_id=ref.id AND ref_first.sequence=1
  JOIN compartment ref_slot ON ref_slot.id=COALESCE(ref_first.compartment_id,ref.compartment_id)
  JOIN kit_instance actual ON actual.id=NEW.kit_instance_id
  JOIN compartment actual_slot ON actual_slot.id=actual.compartment_id
  JOIN deficiency d ON d.id=NEW.deficiency_id
  WHERE cd.id=NEW.definition_id AND actual.organization_id=NEW.organization_id
  AND actual.vehicle_id=d.vehicle_id AND actual.active
  AND actual_slot.stable_slot_id=ref_slot.stable_slot_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion kit instance does not fit the item'; END IF;
IF NEW.kit_definition_item_id IS NOT NULL AND (NEW.kit_instance_id IS NULL OR NOT EXISTS (
 SELECT 1 FROM kit_definition_item i
 JOIN kit_definition_version kv ON kv.id=i.version_id
 JOIN kit_instance actual ON actual.id=NEW.kit_instance_id
 JOIN kit_instance_definition kd ON kd.kit_id=actual.id AND kd.definition_id=kv.definition_id
 WHERE i.id=NEW.kit_definition_item_id AND i.item_id=NEW.item_id
 AND actual.organization_id=NEW.organization_id AND actual.vehicle_id=(SELECT d.vehicle_id FROM deficiency d WHERE d.id=NEW.deficiency_id) AND actual.active))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion kit instance does not have the content definition'; END IF;
IF NEW.kit_requirement_id IS NOT NULL AND (NEW.kit_instance_id IS NOT NULL OR NOT EXISTS (
 SELECT 1 FROM vehicle_kit_requirement l
 JOIN vehicle_kit_list_version v ON v.id=l.version_id
 JOIN kit_definition d ON d.id=l.definition_id
 WHERE l.id=NEW.kit_requirement_id AND l.organization_id=NEW.organization_id AND v.vehicle_id=(SELECT d.vehicle_id FROM deficiency d WHERE d.id=NEW.deficiency_id)
 AND d.presence_item_id=NEW.item_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion presence line does not fit the item'; END IF;

IF NEW.item_requirement_version_id IS NOT NULL AND (NEW.kit_instance_id IS NOT NULL
 OR NEW.definition_id IS NULL OR NOT EXISTS (SELECT 1 FROM vehicle_item_requirement_version v
  WHERE v.id=NEW.item_requirement_version_id AND v.organization_id=NEW.organization_id AND v.vehicle_id=(SELECT d.vehicle_id FROM deficiency d WHERE d.id=NEW.deficiency_id)
  AND v.item_id=NEW.item_id AND v.requirement_id=(SELECT m.requirement_id FROM item_requirement_map m WHERE m.item_def_id=NEW.definition_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion requirement does not fit the item'; END IF;

IF NEW.kit_instance_id IS NOT NULL AND NEW.definition_id IS NULL
 AND NEW.kit_definition_item_id IS NULL AND NEW.kit_requirement_id IS NULL
 AND NOT EXISTS (
  SELECT 1 FROM kit_instance k
  JOIN kit_instance_definition kd ON kd.organization_id=k.organization_id AND kd.kit_id=k.id
  JOIN kit_definition d ON d.organization_id=kd.organization_id AND d.id=kd.definition_id
  WHERE k.id=NEW.kit_instance_id AND k.organization_id=NEW.organization_id AND k.vehicle_id=(SELECT d.vehicle_id FROM deficiency d WHERE d.id=NEW.deficiency_id)
   AND k.active=1 AND d.presence_item_id=NEW.item_id
 )
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scope expansion presence kit does not fit the item'; END IF;
END""",
    "cya_deficiency_scope_expansion_bu": "CREATE TRIGGER cya_deficiency_scope_expansion_bu BEFORE UPDATE ON deficiency_scope_expansion FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_deficiency_severity_bd": "CREATE TRIGGER cya_deficiency_severity_bd BEFORE DELETE ON deficiency_severity FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable severity revision'",
    "cya_deficiency_severity_bu": "CREATE TRIGGER cya_deficiency_severity_bu BEFORE UPDATE ON deficiency_severity FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable severity revision'",
    "cya_photo_purge_delivery_bd": "CREATE TRIGGER `cya_photo_purge_delivery_bd` BEFORE DELETE ON `photo_purge_delivery` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_photo_purge_delivery_bi": """CREATE TRIGGER `cya_photo_purge_delivery_bi` BEFORE INSERT ON `photo_purge_delivery` FOR EACH ROW BEGIN
       IF NOT EXISTS (SELECT 1 FROM `command_receipt` r WHERE r.id=NEW.command_id
        AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
        AND r.recorded_at=NEW.recorded_at AND EXISTS (SELECT 1 FROM `photo_purge_outbox` o WHERE o.id=NEW.outbox_id AND o.organization_id=NEW.organization_id
         AND ((o.photo_id IS NOT NULL AND r.command_type='DEFICIENCY_PHOTO_PURGE') OR (o.incident_file_id IS NOT NULL AND r.command_type='PROPERTY_INCIDENT_FILE_PURGE'))))
       THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo purge delivery receipt attribution mismatch';
       END IF; END""",
    "cya_photo_purge_delivery_bu": "CREATE TRIGGER `cya_photo_purge_delivery_bu` BEFORE UPDATE ON `photo_purge_delivery` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_verification_scope_row_bd": "CREATE TRIGGER cya_verification_scope_row_bd BEFORE DELETE ON verification_scope_row FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_verification_scope_row_bi": """CREATE TRIGGER cya_verification_scope_row_bi BEFORE INSERT ON verification_scope_row
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id <=> NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('DEFICIENCY_CORRECTION_RECORDED','DEFICIENCY_SCOPE_EXPAND'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification scope receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM deficiency_event e WHERE e.id=NEW.correction_event_id
 AND e.organization_id=NEW.organization_id AND e.deficiency_id=NEW.deficiency_id
 AND e.command_id=NEW.command_id AND e.event_type='CORRECTION_RECORDED'
 AND e.recorded_at=NEW.recorded_at) AND NOT (EXISTS (SELECT 1 FROM deficiency_event x
  WHERE x.deficiency_id=NEW.deficiency_id AND x.organization_id=NEW.organization_id
  AND x.command_id=NEW.command_id AND x.event_type='SCOPE_EXPANDED'
  AND x.recorded_at=NEW.recorded_at)
 AND NEW.correction_event_id<=>(SELECT p.correction_event_id FROM verification_scope_row p
  WHERE p.deficiency_id=NEW.deficiency_id AND p.command_id<>NEW.command_id
  ORDER BY p.scope_revision DESC LIMIT 1))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification scope must belong to this correction'; END IF;
IF NEW.scope_revision<1 OR (NEW.required_after<>NEW.recorded_at AND NOT EXISTS (
 SELECT 1 FROM verification_scope_row p WHERE p.deficiency_id=NEW.deficiency_id
 AND p.correction_event_id=NEW.correction_event_id AND p.command_id<>NEW.command_id
 AND p.scope_revision=NEW.scope_revision-1 AND p.item_id=NEW.item_id
 AND BINARY p.instance_key=BINARY NEW.instance_key AND p.required_after=NEW.required_after))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification scope time or revision is invalid'; END IF;
IF NOT EXISTS (SELECT 1 FROM verification_scope_row x
 WHERE x.deficiency_id=NEW.deficiency_id AND x.correction_event_id=NEW.correction_event_id
 AND x.scope_revision=NEW.scope_revision)
 AND NEW.scope_revision<>(SELECT IFNULL(MAX(x.scope_revision),0)+1 FROM verification_scope_row x
  WHERE x.deficiency_id=NEW.deficiency_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification scope revision is not the next revision'; END IF;
IF NOT (BINARY NEW.instance_key <=> BINARY COALESCE(NEW.kit_instance_id,(SELECT rv.requirement_id FROM vehicle_item_requirement_version rv WHERE rv.id=NEW.item_requirement_version_id),'00000000-0000-0000-0000-000000000000'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification scope instance key mismatch'; END IF;
IF NEW.definition_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM checklist_item_def cd WHERE cd.id=NEW.definition_id
 AND cd.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification definition does not define this item'; END IF;
IF (NEW.kit_instance_id IS NULL AND EXISTS (SELECT 1 FROM checklist_item_def cd
 WHERE cd.id=NEW.definition_id AND cd.kit_id IS NOT NULL)) OR
 (NEW.definition_id IS NOT NULL AND NEW.kit_instance_id IS NOT NULL AND NOT EXISTS (
  SELECT 1 FROM checklist_item_def cd
  JOIN kit_instance ref ON ref.id=cd.kit_id
  LEFT JOIN kit_assignment_event ref_first ON ref_first.kit_id=ref.id AND ref_first.sequence=1
  JOIN compartment ref_slot ON ref_slot.id=COALESCE(ref_first.compartment_id,ref.compartment_id)
  JOIN kit_instance actual ON actual.id=NEW.kit_instance_id
  JOIN compartment actual_slot ON actual_slot.id=actual.compartment_id
  JOIN deficiency d ON d.id=NEW.deficiency_id
  WHERE cd.id=NEW.definition_id AND actual.organization_id=NEW.organization_id
  AND actual.vehicle_id=d.vehicle_id AND actual.active
  AND actual_slot.stable_slot_id=ref_slot.stable_slot_id))
 AND NOT EXISTS (SELECT 1 FROM verification_scope_row rp
  WHERE rp.deficiency_id=NEW.deficiency_id AND rp.correction_event_id=NEW.correction_event_id
  AND rp.command_id<>NEW.command_id AND rp.scope_revision=NEW.scope_revision-1
  AND rp.item_id=NEW.item_id AND rp.definition_id<=>NEW.definition_id AND rp.kit_definition_item_id<=>NEW.kit_definition_item_id AND rp.kit_requirement_id<=>NEW.kit_requirement_id
  AND rp.kit_instance_id<=>NEW.kit_instance_id AND rp.required_after=NEW.required_after)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification kit instance does not match the definition slot'; END IF;
IF NOT EXISTS (SELECT 1 FROM deficiency d WHERE d.id=NEW.deficiency_id
 AND d.organization_id=NEW.organization_id AND (
  (d.kit_id IS NOT NULL AND NEW.kit_instance_id=d.kit_id) OR
  (d.item_id IS NOT NULL AND d.kit_id IS NULL AND NEW.item_id=d.item_id) OR
  (d.compartment_id IS NOT NULL AND EXISTS (SELECT 1 FROM compartment target
   LEFT JOIN checklist_item_def cd ON cd.id=NEW.definition_id
   LEFT JOIN compartment def_slot ON def_slot.id=cd.compartment_id
   WHERE target.id=d.compartment_id AND target.vehicle_id=d.vehicle_id AND
   (def_slot.stable_slot_id=target.stable_slot_id OR EXISTS (
    SELECT 1 FROM kit_instance actual JOIN compartment actual_slot ON actual_slot.id=actual.compartment_id
    WHERE actual.id=NEW.kit_instance_id AND actual_slot.stable_slot_id=target.stable_slot_id)))) OR
  (d.item_id IS NULL AND d.kit_id IS NULL AND d.compartment_id IS NULL AND EXISTS (
   SELECT 1 FROM deficiency_affected_item a WHERE a.deficiency_id=d.id
   AND a.item_id=NEW.item_id AND a.definition_id<=>NEW.definition_id AND a.kit_definition_item_id<=>NEW.kit_definition_item_id AND a.kit_requirement_id<=>NEW.kit_requirement_id))))
 AND NOT EXISTS (SELECT 1 FROM deficiency_scope_expansion se
  WHERE se.deficiency_id=NEW.deficiency_id AND se.organization_id=NEW.organization_id
  AND se.item_id=NEW.item_id AND BINARY se.instance_key=BINARY NEW.instance_key)
 AND NOT EXISTS (SELECT 1 FROM verification_scope_row rp
  WHERE rp.deficiency_id=NEW.deficiency_id AND rp.correction_event_id=NEW.correction_event_id
  AND rp.command_id<>NEW.command_id AND rp.scope_revision=NEW.scope_revision-1
  AND rp.item_id=NEW.item_id AND rp.definition_id<=>NEW.definition_id AND rp.kit_definition_item_id<=>NEW.kit_definition_item_id AND rp.kit_requirement_id<=>NEW.kit_requirement_id
  AND rp.kit_instance_id<=>NEW.kit_instance_id AND rp.required_after=NEW.required_after)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification item is outside the deficiency target'; END IF;
IF NEW.kit_definition_item_id IS NOT NULL AND (NEW.kit_instance_id IS NULL OR NOT EXISTS (
 SELECT 1 FROM kit_definition_item i
 JOIN kit_definition_version kv ON kv.id=i.version_id
 JOIN kit_instance actual ON actual.id=NEW.kit_instance_id
 JOIN kit_instance_definition kd ON kd.kit_id=actual.id AND kd.definition_id=kv.definition_id
 WHERE i.id=NEW.kit_definition_item_id AND i.item_id=NEW.item_id
 AND actual.organization_id=NEW.organization_id AND actual.vehicle_id=(SELECT d.vehicle_id FROM deficiency d WHERE d.id=NEW.deficiency_id) AND actual.active))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification kit instance does not have the content definition'; END IF;
IF NEW.kit_requirement_id IS NOT NULL AND (NEW.kit_instance_id IS NOT NULL OR NOT EXISTS (
 SELECT 1 FROM vehicle_kit_requirement l
 JOIN vehicle_kit_list_version v ON v.id=l.version_id
 JOIN kit_definition d ON d.id=l.definition_id
 WHERE l.id=NEW.kit_requirement_id AND l.organization_id=NEW.organization_id AND v.vehicle_id=(SELECT d.vehicle_id FROM deficiency d WHERE d.id=NEW.deficiency_id)
 AND d.presence_item_id=NEW.item_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification presence line does not fit the item'; END IF;

IF NEW.item_requirement_version_id IS NOT NULL AND (NEW.kit_instance_id IS NOT NULL
 OR NEW.definition_id IS NULL OR NOT EXISTS (SELECT 1 FROM vehicle_item_requirement_version v
  WHERE v.id=NEW.item_requirement_version_id AND v.organization_id=NEW.organization_id AND v.vehicle_id=(SELECT d.vehicle_id FROM deficiency d WHERE d.id=NEW.deficiency_id)
  AND v.item_id=NEW.item_id AND v.requirement_id=(SELECT m.requirement_id FROM item_requirement_map m WHERE m.item_def_id=NEW.definition_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification scope requirement does not fit the item'; END IF;

IF NEW.kit_instance_id IS NOT NULL AND NEW.definition_id IS NULL
 AND NEW.kit_definition_item_id IS NULL AND NEW.kit_requirement_id IS NULL
 AND NOT EXISTS (
  SELECT 1 FROM kit_instance k
  JOIN kit_instance_definition kd ON kd.organization_id=k.organization_id AND kd.kit_id=k.id
  JOIN kit_definition d ON d.organization_id=kd.organization_id AND d.id=kd.definition_id
  WHERE k.id=NEW.kit_instance_id AND k.organization_id=NEW.organization_id AND k.vehicle_id=(SELECT d.vehicle_id FROM deficiency d WHERE d.id=NEW.deficiency_id)
   AND k.active=1 AND d.presence_item_id=NEW.item_id
 )
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'verification presence kit does not fit the item'; END IF;
END""",
    "cya_verification_scope_row_bu": "CREATE TRIGGER cya_verification_scope_row_bu BEFORE UPDATE ON verification_scope_row FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_deficiencies's tables holds a row, as after issue #501."""
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_deficiencies").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_deficiencies while {model._meta.db_table} holds rows (issue #720); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_checks", "0002_initial"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_deficiencies", "0001_initial_reset"),
        ("cya_kits", "0001_initial"),
        ("cya_seals", "0001_initial"),
        ("cya_stored_files", "0002_database_rules"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in KEY_INDEXES],
            reverse_sql=[
                f"DROP INDEX `{name}` ON `{table}`" for table, name, _sql in reversed(KEY_INDEXES)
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
        SyncAuditTargetGuard(),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
