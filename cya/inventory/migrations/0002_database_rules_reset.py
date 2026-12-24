"""Database rules the inventory models cannot express, after the reset of issue #720.

Copied from a database built by the old chain of 70 migrations, as issue #501 did. The keys to a
vehicle, an inspection item and a problem are in cya_module_links. The withdrawal triggers here
refuse any linked problem; cya_module_links replaces them with the full text, which checks it.
The old seed steps (receipt types, disposition reasons, property conditions) are not repeated: a
new database has no organization yet, and provisioning seeds each one.
"""

from django.db import migrations

from cya.core.audit_guard_operation import SyncAuditTargetGuard

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "catalog_barcode",
        "cya_catalog_barcode_item_org_fk",
        "ALTER TABLE `catalog_barcode` ADD CONSTRAINT `cya_catalog_barcode_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_barcode",
        "cya_catalog_barcode_unit_org_fk",
        "ALTER TABLE `catalog_barcode` ADD CONSTRAINT `cya_catalog_barcode_unit_org_fk` FOREIGN KEY (`organization_id`,`unit_conversion_id`) REFERENCES `unit_conversion` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_barcode",
        "cya_catalog_barcode_variant_org_fk",
        "ALTER TABLE `catalog_barcode` ADD CONSTRAINT `cya_catalog_barcode_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_event",
        "cya_catalog_evt_actor_org_fk",
        "ALTER TABLE `catalog_event` ADD CONSTRAINT `cya_catalog_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_event",
        "cya_catalog_evt_barcode_org_fk",
        "ALTER TABLE `catalog_event` ADD CONSTRAINT `cya_catalog_evt_barcode_org_fk` FOREIGN KEY (`organization_id`,`barcode_id`) REFERENCES `catalog_barcode` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_event",
        "cya_catalog_evt_command_org_fk",
        "ALTER TABLE `catalog_event` ADD CONSTRAINT `cya_catalog_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_event",
        "cya_catalog_evt_item_org_fk",
        "ALTER TABLE `catalog_event` ADD CONSTRAINT `cya_catalog_evt_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_event",
        "cya_catalog_evt_source_org_fk",
        "ALTER TABLE `catalog_event` ADD CONSTRAINT `cya_catalog_evt_source_org_fk` FOREIGN KEY (`organization_id`,`supplier_item_id`) REFERENCES `catalog_supplier_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_event",
        "cya_catalog_evt_unit_org_fk",
        "ALTER TABLE `catalog_event` ADD CONSTRAINT `cya_catalog_evt_unit_org_fk` FOREIGN KEY (`organization_id`,`unit_conversion_id`) REFERENCES `unit_conversion` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_event",
        "cya_catalog_evt_variant_org_fk",
        "ALTER TABLE `catalog_event` ADD CONSTRAINT `cya_catalog_evt_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_supplier_item",
        "cya_catalog_source_item_org_fk",
        "ALTER TABLE `catalog_supplier_item` ADD CONSTRAINT `cya_catalog_source_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_supplier_item",
        "cya_catalog_source_supplier_org_fk",
        "ALTER TABLE `catalog_supplier_item` ADD CONSTRAINT `cya_catalog_source_supplier_org_fk` FOREIGN KEY (`organization_id`,`supplier_id`) REFERENCES `supplier` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_supplier_item",
        "cya_catalog_source_variant_org_fk",
        "ALTER TABLE `catalog_supplier_item` ADD CONSTRAINT `cya_catalog_source_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_supplier_quote",
        "cya_supplier_quote_actor_org_fk",
        "ALTER TABLE `catalog_supplier_quote` ADD CONSTRAINT `cya_supplier_quote_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_supplier_quote",
        "cya_supplier_quote_command_org_fk",
        "ALTER TABLE `catalog_supplier_quote` ADD CONSTRAINT `cya_supplier_quote_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_supplier_quote",
        "cya_supplier_quote_link_org_fk",
        "ALTER TABLE `catalog_supplier_quote` ADD CONSTRAINT `cya_supplier_quote_link_org_fk` FOREIGN KEY (`organization_id`,`supplier_item_id`) REFERENCES `catalog_supplier_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "catalog_variant",
        "cya_catalog_variant_item_org_fk",
        "ALTER TABLE `catalog_variant` ADD CONSTRAINT `cya_catalog_variant_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "cost_correction",
        "cya_cost_corr_actor_org_fk",
        "ALTER TABLE `cost_correction` ADD CONSTRAINT `cya_cost_corr_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "cost_correction",
        "cya_cost_corr_command_org_fk",
        "ALTER TABLE `cost_correction` ADD CONSTRAINT `cya_cost_corr_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "cost_correction",
        "cya_cost_corr_layer_org_fk",
        "ALTER TABLE `cost_correction` ADD CONSTRAINT `cya_cost_corr_layer_org_fk` FOREIGN KEY (`organization_id`,`layer_id`) REFERENCES `cost_layer` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "cost_layer",
        "cya_cost_layer_balance_org_fk",
        "ALTER TABLE `cost_layer` ADD CONSTRAINT `cya_cost_layer_balance_org_fk` FOREIGN KEY (`organization_id`,`balance_id`) REFERENCES `stock_balance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "cost_layer",
        "cya_cost_layer_line_org_fk",
        "ALTER TABLE `cost_layer` ADD CONSTRAINT `cya_cost_layer_line_org_fk` FOREIGN KEY (`organization_id`,`ledger_line_id`) REFERENCES `ledger_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_actor_org_fk",
        "ALTER TABLE `inspection_item_catalog_map` ADD CONSTRAINT `cya_item_catalog_map_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_cat_org_fk",
        "ALTER TABLE `inspection_item_catalog_map` ADD CONSTRAINT `cya_item_catalog_map_cat_org_fk` FOREIGN KEY (`organization_id`,`catalog_item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_cmd_org_fk",
        "ALTER TABLE `inspection_item_catalog_map` ADD CONSTRAINT `cya_item_catalog_map_cmd_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_prior_org_fk",
        "ALTER TABLE `inspection_item_catalog_map` ADD CONSTRAINT `cya_item_catalog_map_prior_org_fk` FOREIGN KEY (`organization_id`,`prior_map_id`) REFERENCES `inspection_item_catalog_map` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_var_org_fk",
        "ALTER TABLE `inspection_item_catalog_map` ADD CONSTRAINT `cya_item_catalog_map_var_org_fk` FOREIGN KEY (`organization_id`,`catalog_variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_backdating_window",
        "inv_bdw_actor_org_fk",
        "ALTER TABLE `inventory_backdating_window` ADD CONSTRAINT `inv_bdw_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_backdating_window",
        "inv_bdw_command_org_fk",
        "ALTER TABLE `inventory_backdating_window` ADD CONSTRAINT `inv_bdw_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count",
        "cya_inv_count_canceller_org_fk",
        "ALTER TABLE `inventory_count` ADD CONSTRAINT `cya_inv_count_canceller_org_fk` FOREIGN KEY (`organization_id`,`cancelled_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count",
        "cya_inv_count_finisher_org_fk",
        "ALTER TABLE `inventory_count` ADD CONSTRAINT `cya_inv_count_finisher_org_fk` FOREIGN KEY (`organization_id`,`finished_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count",
        "cya_inv_count_item_org_fk",
        "ALTER TABLE `inventory_count` ADD CONSTRAINT `cya_inv_count_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count",
        "cya_inv_count_loc_org_fk",
        "ALTER TABLE `inventory_count` ADD CONSTRAINT `cya_inv_count_loc_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count",
        "cya_inv_count_opener_org_fk",
        "ALTER TABLE `inventory_count` ADD CONSTRAINT `cya_inv_count_opener_org_fk` FOREIGN KEY (`organization_id`,`opened_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count",
        "cya_inv_count_variant_org_fk",
        "ALTER TABLE `inventory_count` ADD CONSTRAINT `cya_inv_count_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_event",
        "cya_inv_count_evt_actor_org_fk",
        "ALTER TABLE `inventory_count_event` ADD CONSTRAINT `cya_inv_count_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_event",
        "cya_inv_count_evt_command_org_fk",
        "ALTER TABLE `inventory_count_event` ADD CONSTRAINT `cya_inv_count_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_event",
        "cya_inv_count_evt_count_org_fk",
        "ALTER TABLE `inventory_count_event` ADD CONSTRAINT `cya_inv_count_evt_count_org_fk` FOREIGN KEY (`organization_id`,`count_id`) REFERENCES `inventory_count` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_group",
        "cya_inv_count_group_bal_org_fk",
        "ALTER TABLE `inventory_count_group` ADD CONSTRAINT `cya_inv_count_group_bal_org_fk` FOREIGN KEY (`organization_id`,`balance_id`) REFERENCES `stock_balance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_group",
        "cya_inv_count_group_count_org_fk",
        "ALTER TABLE `inventory_count_group` ADD CONSTRAINT `cya_inv_count_group_count_org_fk` FOREIGN KEY (`organization_id`,`count_id`) REFERENCES `inventory_count` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_group",
        "cya_inv_count_group_item_org_fk",
        "ALTER TABLE `inventory_count_group` ADD CONSTRAINT `cya_inv_count_group_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_group",
        "cya_inv_count_group_loc_org_fk",
        "ALTER TABLE `inventory_count_group` ADD CONSTRAINT `cya_inv_count_group_loc_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_group",
        "cya_inv_count_group_var_org_fk",
        "ALTER TABLE `inventory_count_group` ADD CONSTRAINT `cya_inv_count_group_var_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_bal_org_fk",
        "ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_bal_org_fk` FOREIGN KEY (`organization_id`,`balance_id`) REFERENCES `stock_balance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_cmd_org_fk",
        "ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_cmd_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_count_org_fk",
        "ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_count_org_fk` FOREIGN KEY (`organization_id`,`count_id`) REFERENCES `inventory_count` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_counter_org_fk",
        "ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_counter_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_group_org_fk",
        "ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_group_org_fk` FOREIGN KEY (`organization_id`,`group_id`) REFERENCES `inventory_count_group` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_item_org_fk",
        "ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_loc_org_fk",
        "ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_loc_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_repl_org_fk",
        "ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_repl_org_fk` FOREIGN KEY (`organization_id`,`replaces_id`) REFERENCES `inventory_count_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_var_org_fk",
        "ALTER TABLE `inventory_count_line` ADD CONSTRAINT `cya_inv_count_line_var_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line_result",
        "cya_inv_count_res_count_fk",
        "ALTER TABLE `inventory_count_line_result` ADD CONSTRAINT `cya_inv_count_res_count_fk` FOREIGN KEY (`organization_id`,`count_id`) REFERENCES `inventory_count` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line_result",
        "cya_inv_count_res_disc_fk",
        "ALTER TABLE `inventory_count_line_result` ADD CONSTRAINT `cya_inv_count_res_disc_fk` FOREIGN KEY (`organization_id`,`discrepancy_id`) REFERENCES `inventory_discrepancy` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line_result",
        "cya_inv_count_res_line_fk",
        "ALTER TABLE `inventory_count_line_result` ADD CONSTRAINT `cya_inv_count_res_line_fk` FOREIGN KEY (`organization_id`,`line_id`) REFERENCES `inventory_count_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_line_result",
        "cya_inv_count_res_rec_fk",
        "ALTER TABLE `inventory_count_line_result` ADD CONSTRAINT `cya_inv_count_res_rec_fk` FOREIGN KEY (`organization_id`,`reconciliation_id`) REFERENCES `inventory_count_reconciliation` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_reconciliation",
        "cya_inv_count_rec_actor_fk",
        "ALTER TABLE `inventory_count_reconciliation` ADD CONSTRAINT `cya_inv_count_rec_actor_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_reconciliation",
        "cya_inv_count_rec_cmd_fk",
        "ALTER TABLE `inventory_count_reconciliation` ADD CONSTRAINT `cya_inv_count_rec_cmd_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_reconciliation",
        "cya_inv_count_rec_count_fk",
        "ALTER TABLE `inventory_count_reconciliation` ADD CONSTRAINT `cya_inv_count_rec_count_fk` FOREIGN KEY (`organization_id`,`count_id`) REFERENCES `inventory_count` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_recount_request",
        "cya_inv_count_rcr_actor_fk",
        "ALTER TABLE `inventory_count_recount_request` ADD CONSTRAINT `cya_inv_count_rcr_actor_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_recount_request",
        "cya_inv_count_rcr_cmd_fk",
        "ALTER TABLE `inventory_count_recount_request` ADD CONSTRAINT `cya_inv_count_rcr_cmd_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_recount_request",
        "cya_inv_count_rcr_count_fk",
        "ALTER TABLE `inventory_count_recount_request` ADD CONSTRAINT `cya_inv_count_rcr_count_fk` FOREIGN KEY (`organization_id`,`count_id`) REFERENCES `inventory_count` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_count_recount_request",
        "cya_inv_count_rcr_line_fk",
        "ALTER TABLE `inventory_count_recount_request` ADD CONSTRAINT `cya_inv_count_rcr_line_fk` FOREIGN KEY (`organization_id`,`line_id`) REFERENCES `inventory_count_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_destination_event",
        "cya_inv_destination_evt_actor_org_fk",
        "ALTER TABLE `inventory_destination_event` ADD CONSTRAINT `cya_inv_destination_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_destination_event",
        "cya_inv_destination_evt_command_org_fk",
        "ALTER TABLE `inventory_destination_event` ADD CONSTRAINT `cya_inv_destination_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_destination_event",
        "cya_inv_destination_evt_destination_org_fk",
        "ALTER TABLE `inventory_destination_event` ADD CONSTRAINT `cya_inv_destination_evt_destination_org_fk` FOREIGN KEY (`organization_id`,`destination_id`) REFERENCES `inventory_destination` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy",
        "cya_inv_disc_assignee_org_fk",
        "ALTER TABLE `inventory_discrepancy` ADD CONSTRAINT `cya_inv_disc_assignee_org_fk` FOREIGN KEY (`organization_id`,`assignee_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy",
        "cya_inv_disc_item_org_fk",
        "ALTER TABLE `inventory_discrepancy` ADD CONSTRAINT `cya_inv_disc_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy",
        "cya_inv_disc_location_org_fk",
        "ALTER TABLE `inventory_discrepancy` ADD CONSTRAINT `cya_inv_disc_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy",
        "cya_inv_disc_source_org_fk",
        "ALTER TABLE `inventory_discrepancy` ADD CONSTRAINT `cya_inv_disc_source_org_fk` FOREIGN KEY (`organization_id`,`source_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy",
        "cya_inv_disc_variant_org_fk",
        "ALTER TABLE `inventory_discrepancy` ADD CONSTRAINT `cya_inv_disc_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy",
        "cya_inv_discrepancy_audit_fnd_fk",
        "ALTER TABLE `inventory_discrepancy` ADD CONSTRAINT `cya_inv_discrepancy_audit_fnd_fk` FOREIGN KEY (`organization_id`,`source_audit_finding_id`) REFERENCES `property_audit_finding` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy",
        "cya_inv_discrepancy_count_line_fk",
        "ALTER TABLE `inventory_discrepancy` ADD CONSTRAINT `cya_inv_discrepancy_count_line_fk` FOREIGN KEY (`organization_id`,`source_count_line_id`) REFERENCES `inventory_count_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy_event",
        "cya_inv_disc_evt_actor_org_fk",
        "ALTER TABLE `inventory_discrepancy_event` ADD CONSTRAINT `cya_inv_disc_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy_event",
        "cya_inv_disc_evt_assignee_org_fk",
        "ALTER TABLE `inventory_discrepancy_event` ADD CONSTRAINT `cya_inv_disc_evt_assignee_org_fk` FOREIGN KEY (`organization_id`,`assignee_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy_event",
        "cya_inv_disc_evt_command_org_fk",
        "ALTER TABLE `inventory_discrepancy_event` ADD CONSTRAINT `cya_inv_disc_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy_event",
        "cya_inv_disc_evt_correction_org_fk",
        "ALTER TABLE `inventory_discrepancy_event` ADD CONSTRAINT `cya_inv_disc_evt_correction_org_fk` FOREIGN KEY (`organization_id`,`correction_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_discrepancy_event",
        "cya_inv_disc_evt_disc_org_fk",
        "ALTER TABLE `inventory_discrepancy_event` ADD CONSTRAINT `cya_inv_disc_evt_disc_org_fk` FOREIGN KEY (`organization_id`,`discrepancy_id`) REFERENCES `inventory_discrepancy` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition",
        "cya_inv_disposition_creator_org_fk",
        "ALTER TABLE `inventory_disposition` ADD CONSTRAINT `cya_inv_disposition_creator_org_fk` FOREIGN KEY (`organization_id`,`created_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition",
        "cya_inv_disposition_reason_org_fk",
        "ALTER TABLE `inventory_disposition` ADD CONSTRAINT `cya_inv_disposition_reason_org_fk` FOREIGN KEY (`organization_id`,`reason_id`) REFERENCES `inventory_disposition_reason` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition",
        "cya_inv_disposition_supplier_org_fk",
        "ALTER TABLE `inventory_disposition` ADD CONSTRAINT `cya_inv_disposition_supplier_org_fk` FOREIGN KEY (`organization_id`,`supplier_id`) REFERENCES `supplier` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition",
        "cya_inv_disposition_txn_org_fk",
        "ALTER TABLE `inventory_disposition` ADD CONSTRAINT `cya_inv_disposition_txn_org_fk` FOREIGN KEY (`organization_id`,`posted_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_event",
        "cya_inv_disposition_evt_actor_org_fk",
        "ALTER TABLE `inventory_disposition_event` ADD CONSTRAINT `cya_inv_disposition_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_event",
        "cya_inv_disposition_evt_command_org_fk",
        "ALTER TABLE `inventory_disposition_event` ADD CONSTRAINT `cya_inv_disposition_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_event",
        "cya_inv_disposition_evt_doc_org_fk",
        "ALTER TABLE `inventory_disposition_event` ADD CONSTRAINT `cya_inv_disposition_evt_doc_org_fk` FOREIGN KEY (`organization_id`,`disposition_id`) REFERENCES `inventory_disposition` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_line",
        "cya_inv_disposition_line_doc_org_fk",
        "ALTER TABLE `inventory_disposition_line` ADD CONSTRAINT `cya_inv_disposition_line_doc_org_fk` FOREIGN KEY (`organization_id`,`disposition_id`) REFERENCES `inventory_disposition` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_line",
        "cya_inv_disposition_line_item_org_fk",
        "ALTER TABLE `inventory_disposition_line` ADD CONSTRAINT `cya_inv_disposition_line_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_line",
        "cya_inv_disposition_line_location_org_fk",
        "ALTER TABLE `inventory_disposition_line` ADD CONSTRAINT `cya_inv_disposition_line_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_line",
        "cya_inv_disposition_line_unit_org_fk",
        "ALTER TABLE `inventory_disposition_line` ADD CONSTRAINT `cya_inv_disposition_line_unit_org_fk` FOREIGN KEY (`organization_id`,`unit_conversion_id`) REFERENCES `unit_conversion` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_line",
        "cya_inv_disposition_line_variant_org_fk",
        "ALTER TABLE `inventory_disposition_line` ADD CONSTRAINT `cya_inv_disposition_line_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_pick",
        "cya_inv_disposition_pick_balance_org_fk",
        "ALTER TABLE `inventory_disposition_pick` ADD CONSTRAINT `cya_inv_disposition_pick_balance_org_fk` FOREIGN KEY (`organization_id`,`balance_id`) REFERENCES `stock_balance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_pick",
        "cya_inv_disposition_pick_line_org_fk",
        "ALTER TABLE `inventory_disposition_pick` ADD CONSTRAINT `cya_inv_disposition_pick_line_org_fk` FOREIGN KEY (`organization_id`,`line_id`) REFERENCES `inventory_disposition_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_reason_event",
        "cya_inv_disp_reason_evt_reason_org_fk",
        "ALTER TABLE `inventory_disposition_reason_event` ADD CONSTRAINT `cya_inv_disp_reason_evt_reason_org_fk` FOREIGN KEY (`organization_id`,`reason_id`) REFERENCES `inventory_disposition_reason` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_reason_event",
        "cya_inv_disposition_reason_evt_actor_org_fk",
        "ALTER TABLE `inventory_disposition_reason_event` ADD CONSTRAINT `cya_inv_disposition_reason_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_disposition_reason_event",
        "cya_inv_disposition_reason_evt_command_org_fk",
        "ALTER TABLE `inventory_disposition_reason_event` ADD CONSTRAINT `cya_inv_disposition_reason_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_grant",
        "inv_grant_actor_org_fk",
        "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_grant",
        "inv_grant_command_org_fk",
        "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_grant",
        "inv_grant_location_org_fk",
        "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_grant",
        "inv_grant_prior_org_fk",
        "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_prior_org_fk` FOREIGN KEY (`organization_id`,`prior_grant_id`) REFERENCES `inventory_grant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_grant",
        "inv_grant_role_org_fk",
        "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_role_org_fk` FOREIGN KEY (`organization_id`,`custom_role_id`) REFERENCES `custom_role` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_import_record",
        "inv_import_record_actor_org_fk",
        "ALTER TABLE `inventory_import_record` ADD CONSTRAINT `inv_import_record_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_import_record",
        "inv_import_record_command_org_fk",
        "ALTER TABLE `inventory_import_record` ADD CONSTRAINT `inv_import_record_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_import_record",
        "inv_import_record_txn_org_fk",
        "ALTER TABLE `inventory_import_record` ADD CONSTRAINT `inv_import_record_txn_org_fk` FOREIGN KEY (`organization_id`,`ledger_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt",
        "cya_inv_receipt_creator_org_fk",
        "ALTER TABLE `inventory_receipt` ADD CONSTRAINT `cya_inv_receipt_creator_org_fk` FOREIGN KEY (`organization_id`,`created_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt",
        "cya_inv_receipt_receiver_org_fk",
        "ALTER TABLE `inventory_receipt` ADD CONSTRAINT `cya_inv_receipt_receiver_org_fk` FOREIGN KEY (`organization_id`,`receiver_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt",
        "cya_inv_receipt_supplier_org_fk",
        "ALTER TABLE `inventory_receipt` ADD CONSTRAINT `cya_inv_receipt_supplier_org_fk` FOREIGN KEY (`organization_id`,`supplier_id`) REFERENCES `supplier` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt",
        "cya_inv_receipt_txn_org_fk",
        "ALTER TABLE `inventory_receipt` ADD CONSTRAINT `cya_inv_receipt_txn_org_fk` FOREIGN KEY (`organization_id`,`posted_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt",
        "cya_inv_receipt_type_org_fk",
        "ALTER TABLE `inventory_receipt` ADD CONSTRAINT `cya_inv_receipt_type_org_fk` FOREIGN KEY (`organization_id`,`receipt_type_id`) REFERENCES `receipt_type` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt_event",
        "cya_inv_receipt_evt_actor_org_fk",
        "ALTER TABLE `inventory_receipt_event` ADD CONSTRAINT `cya_inv_receipt_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt_event",
        "cya_inv_receipt_evt_command_org_fk",
        "ALTER TABLE `inventory_receipt_event` ADD CONSTRAINT `cya_inv_receipt_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt_event",
        "cya_inv_receipt_evt_receipt_org_fk",
        "ALTER TABLE `inventory_receipt_event` ADD CONSTRAINT `cya_inv_receipt_evt_receipt_org_fk` FOREIGN KEY (`organization_id`,`receipt_id`) REFERENCES `inventory_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt_line",
        "cya_inv_receipt_line_author_org_fk",
        "ALTER TABLE `inventory_receipt_line` ADD CONSTRAINT `cya_inv_receipt_line_author_org_fk` FOREIGN KEY (`organization_id`,`cost_author_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt_line",
        "cya_inv_receipt_line_item_org_fk",
        "ALTER TABLE `inventory_receipt_line` ADD CONSTRAINT `cya_inv_receipt_line_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt_line",
        "cya_inv_receipt_line_location_org_fk",
        "ALTER TABLE `inventory_receipt_line` ADD CONSTRAINT `cya_inv_receipt_line_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt_line",
        "cya_inv_receipt_line_receipt_org_fk",
        "ALTER TABLE `inventory_receipt_line` ADD CONSTRAINT `cya_inv_receipt_line_receipt_org_fk` FOREIGN KEY (`organization_id`,`receipt_id`) REFERENCES `inventory_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt_line",
        "cya_inv_receipt_line_unit_org_fk",
        "ALTER TABLE `inventory_receipt_line` ADD CONSTRAINT `cya_inv_receipt_line_unit_org_fk` FOREIGN KEY (`organization_id`,`unit_conversion_id`) REFERENCES `unit_conversion` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_receipt_line",
        "cya_inv_receipt_line_variant_org_fk",
        "ALTER TABLE `inventory_receipt_line` ADD CONSTRAINT `cya_inv_receipt_line_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return",
        "cya_inv_return_destination_org_fk",
        "ALTER TABLE `inventory_return` ADD CONSTRAINT `cya_inv_return_destination_org_fk` FOREIGN KEY (`organization_id`,`custom_destination_id`) REFERENCES `inventory_destination` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return",
        "cya_inv_return_poster_org_fk",
        "ALTER TABLE `inventory_return` ADD CONSTRAINT `cya_inv_return_poster_org_fk` FOREIGN KEY (`organization_id`,`posted_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return",
        "cya_inv_return_txn_org_fk",
        "ALTER TABLE `inventory_return` ADD CONSTRAINT `cya_inv_return_txn_org_fk` FOREIGN KEY (`organization_id`,`posted_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return",
        "cya_inv_return_wd_org_fk",
        "ALTER TABLE `inventory_return` ADD CONSTRAINT `cya_inv_return_wd_org_fk` FOREIGN KEY (`organization_id`,`withdrawal_id`) REFERENCES `inventory_withdrawal` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_event",
        "cya_inv_return_evt_actor_org_fk",
        "ALTER TABLE `inventory_return_event` ADD CONSTRAINT `cya_inv_return_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_event",
        "cya_inv_return_evt_command_org_fk",
        "ALTER TABLE `inventory_return_event` ADD CONSTRAINT `cya_inv_return_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_event",
        "cya_inv_return_evt_doc_org_fk",
        "ALTER TABLE `inventory_return_event` ADD CONSTRAINT `cya_inv_return_evt_doc_org_fk` FOREIGN KEY (`organization_id`,`inventory_return_id`) REFERENCES `inventory_return` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_doc_org_fk",
        "ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_doc_org_fk` FOREIGN KEY (`organization_id`,`inventory_return_id`) REFERENCES `inventory_return` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_item_org_fk",
        "ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_ledger_org_fk",
        "ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_ledger_org_fk` FOREIGN KEY (`organization_id`,`ledger_line_id`) REFERENCES `ledger_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_location_org_fk",
        "ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_short_org_fk",
        "ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_short_org_fk` FOREIGN KEY (`organization_id`,`transfer_shortfall_id`) REFERENCES `inventory_transfer_shortfall` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_unit_org_fk",
        "ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_unit_org_fk` FOREIGN KEY (`organization_id`,`unit_conversion_id`) REFERENCES `unit_conversion` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_variant_org_fk",
        "ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_wd_line_org_fk",
        "ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_wd_line_org_fk` FOREIGN KEY (`organization_id`,`withdrawal_line_id`) REFERENCES `inventory_withdrawal_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_wd_pick_org_fk",
        "ALTER TABLE `inventory_return_line` ADD CONSTRAINT `cya_inv_return_line_wd_pick_org_fk` FOREIGN KEY (`organization_id`,`withdrawal_pick_id`) REFERENCES `inventory_withdrawal_pick` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer",
        "cya_inv_transfer_creator_org_fk",
        "ALTER TABLE `inventory_transfer` ADD CONSTRAINT `cya_inv_transfer_creator_org_fk` FOREIGN KEY (`organization_id`,`created_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer",
        "cya_inv_transfer_destination_org_fk",
        "ALTER TABLE `inventory_transfer` ADD CONSTRAINT `cya_inv_transfer_destination_org_fk` FOREIGN KEY (`organization_id`,`destination_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer",
        "cya_inv_transfer_dispatch_org_fk",
        "ALTER TABLE `inventory_transfer` ADD CONSTRAINT `cya_inv_transfer_dispatch_org_fk` FOREIGN KEY (`organization_id`,`dispatch_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer",
        "cya_inv_transfer_source_org_fk",
        "ALTER TABLE `inventory_transfer` ADD CONSTRAINT `cya_inv_transfer_source_org_fk` FOREIGN KEY (`organization_id`,`source_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer",
        "cya_inv_transfer_transit_org_fk",
        "ALTER TABLE `inventory_transfer` ADD CONSTRAINT `cya_inv_transfer_transit_org_fk` FOREIGN KEY (`organization_id`,`transit_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer",
        "cya_inv_transfer_txn_org_fk",
        "ALTER TABLE `inventory_transfer` ADD CONSTRAINT `cya_inv_transfer_txn_org_fk` FOREIGN KEY (`organization_id`,`posted_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_event",
        "cya_inv_transfer_evt_actor_org_fk",
        "ALTER TABLE `inventory_transfer_event` ADD CONSTRAINT `cya_inv_transfer_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_event",
        "cya_inv_transfer_evt_command_org_fk",
        "ALTER TABLE `inventory_transfer_event` ADD CONSTRAINT `cya_inv_transfer_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_event",
        "cya_inv_transfer_evt_doc_org_fk",
        "ALTER TABLE `inventory_transfer_event` ADD CONSTRAINT `cya_inv_transfer_evt_doc_org_fk` FOREIGN KEY (`organization_id`,`transfer_id`) REFERENCES `inventory_transfer` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_line",
        "cya_inv_transfer_line_doc_org_fk",
        "ALTER TABLE `inventory_transfer_line` ADD CONSTRAINT `cya_inv_transfer_line_doc_org_fk` FOREIGN KEY (`organization_id`,`transfer_id`) REFERENCES `inventory_transfer` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_line",
        "cya_inv_transfer_line_item_org_fk",
        "ALTER TABLE `inventory_transfer_line` ADD CONSTRAINT `cya_inv_transfer_line_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_line",
        "cya_inv_transfer_line_unit_org_fk",
        "ALTER TABLE `inventory_transfer_line` ADD CONSTRAINT `cya_inv_transfer_line_unit_org_fk` FOREIGN KEY (`organization_id`,`unit_conversion_id`) REFERENCES `unit_conversion` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_line",
        "cya_inv_transfer_line_variant_org_fk",
        "ALTER TABLE `inventory_transfer_line` ADD CONSTRAINT `cya_inv_transfer_line_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_pick",
        "cya_inv_transfer_pick_balance_org_fk",
        "ALTER TABLE `inventory_transfer_pick` ADD CONSTRAINT `cya_inv_transfer_pick_balance_org_fk` FOREIGN KEY (`organization_id`,`balance_id`) REFERENCES `stock_balance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_pick",
        "cya_inv_transfer_pick_line_org_fk",
        "ALTER TABLE `inventory_transfer_pick` ADD CONSTRAINT `cya_inv_transfer_pick_line_org_fk` FOREIGN KEY (`organization_id`,`line_id`) REFERENCES `inventory_transfer_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_receipt",
        "cya_inv_transfer_rcpt_doc_org_fk",
        "ALTER TABLE `inventory_transfer_receipt` ADD CONSTRAINT `cya_inv_transfer_rcpt_doc_org_fk` FOREIGN KEY (`organization_id`,`transfer_id`) REFERENCES `inventory_transfer` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_receipt",
        "cya_inv_transfer_rcpt_txn_org_fk",
        "ALTER TABLE `inventory_transfer_receipt` ADD CONSTRAINT `cya_inv_transfer_rcpt_txn_org_fk` FOREIGN KEY (`organization_id`,`ledger_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_receipt_line",
        "cya_inv_transfer_rcpt_line_pick_org_fk",
        "ALTER TABLE `inventory_transfer_receipt_line` ADD CONSTRAINT `cya_inv_transfer_rcpt_line_pick_org_fk` FOREIGN KEY (`organization_id`,`pick_id`) REFERENCES `inventory_transfer_pick` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_receipt_line",
        "cya_inv_transfer_rcpt_line_rcpt_org_fk",
        "ALTER TABLE `inventory_transfer_receipt_line` ADD CONSTRAINT `cya_inv_transfer_rcpt_line_rcpt_org_fk` FOREIGN KEY (`organization_id`,`receipt_id`) REFERENCES `inventory_transfer_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_shortfall",
        "cya_inv_transfer_short_disc_org_fk",
        "ALTER TABLE `inventory_transfer_shortfall` ADD CONSTRAINT `cya_inv_transfer_short_disc_org_fk` FOREIGN KEY (`organization_id`,`discrepancy_id`) REFERENCES `inventory_discrepancy` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_shortfall",
        "cya_inv_transfer_short_doc_org_fk",
        "ALTER TABLE `inventory_transfer_shortfall` ADD CONSTRAINT `cya_inv_transfer_short_doc_org_fk` FOREIGN KEY (`organization_id`,`transfer_id`) REFERENCES `inventory_transfer` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_shortfall",
        "cya_inv_transfer_short_line_org_fk",
        "ALTER TABLE `inventory_transfer_shortfall` ADD CONSTRAINT `cya_inv_transfer_short_line_org_fk` FOREIGN KEY (`organization_id`,`ledger_line_id`) REFERENCES `ledger_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_transfer_shortfall",
        "cya_inv_transfer_short_pick_org_fk",
        "ALTER TABLE `inventory_transfer_shortfall` ADD CONSTRAINT `cya_inv_transfer_short_pick_org_fk` FOREIGN KEY (`organization_id`,`pick_id`) REFERENCES `inventory_transfer_pick` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal",
        "cya_inv_withdrawal_creator_org_fk",
        "ALTER TABLE `inventory_withdrawal` ADD CONSTRAINT `cya_inv_withdrawal_creator_org_fk` FOREIGN KEY (`organization_id`,`created_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal",
        "cya_inv_withdrawal_destination_org_fk",
        "ALTER TABLE `inventory_withdrawal` ADD CONSTRAINT `cya_inv_withdrawal_destination_org_fk` FOREIGN KEY (`organization_id`,`custom_destination_id`) REFERENCES `inventory_destination` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal",
        "cya_inv_withdrawal_txn_org_fk",
        "ALTER TABLE `inventory_withdrawal` ADD CONSTRAINT `cya_inv_withdrawal_txn_org_fk` FOREIGN KEY (`organization_id`,`posted_transaction_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_event",
        "cya_inv_withdrawal_evt_actor_org_fk",
        "ALTER TABLE `inventory_withdrawal_event` ADD CONSTRAINT `cya_inv_withdrawal_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_event",
        "cya_inv_withdrawal_evt_command_org_fk",
        "ALTER TABLE `inventory_withdrawal_event` ADD CONSTRAINT `cya_inv_withdrawal_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_event",
        "cya_inv_withdrawal_evt_doc_org_fk",
        "ALTER TABLE `inventory_withdrawal_event` ADD CONSTRAINT `cya_inv_withdrawal_evt_doc_org_fk` FOREIGN KEY (`organization_id`,`withdrawal_id`) REFERENCES `inventory_withdrawal` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_line",
        "cya_inv_withdrawal_line_disc_org_fk",
        "ALTER TABLE `inventory_withdrawal_line` ADD CONSTRAINT `cya_inv_withdrawal_line_disc_org_fk` FOREIGN KEY (`organization_id`,`overdraw_discrepancy_id`) REFERENCES `inventory_discrepancy` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_line",
        "cya_inv_withdrawal_line_doc_org_fk",
        "ALTER TABLE `inventory_withdrawal_line` ADD CONSTRAINT `cya_inv_withdrawal_line_doc_org_fk` FOREIGN KEY (`organization_id`,`withdrawal_id`) REFERENCES `inventory_withdrawal` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_line",
        "cya_inv_withdrawal_line_item_org_fk",
        "ALTER TABLE `inventory_withdrawal_line` ADD CONSTRAINT `cya_inv_withdrawal_line_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_line",
        "cya_inv_withdrawal_line_location_org_fk",
        "ALTER TABLE `inventory_withdrawal_line` ADD CONSTRAINT `cya_inv_withdrawal_line_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_line",
        "cya_inv_withdrawal_line_unit_org_fk",
        "ALTER TABLE `inventory_withdrawal_line` ADD CONSTRAINT `cya_inv_withdrawal_line_unit_org_fk` FOREIGN KEY (`organization_id`,`unit_conversion_id`) REFERENCES `unit_conversion` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_line",
        "cya_inv_withdrawal_line_variant_org_fk",
        "ALTER TABLE `inventory_withdrawal_line` ADD CONSTRAINT `cya_inv_withdrawal_line_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_pick",
        "cya_inv_withdrawal_pick_balance_org_fk",
        "ALTER TABLE `inventory_withdrawal_pick` ADD CONSTRAINT `cya_inv_withdrawal_pick_balance_org_fk` FOREIGN KEY (`organization_id`,`balance_id`) REFERENCES `stock_balance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "inventory_withdrawal_pick",
        "cya_inv_withdrawal_pick_line_org_fk",
        "ALTER TABLE `inventory_withdrawal_pick` ADD CONSTRAINT `cya_inv_withdrawal_pick_line_org_fk` FOREIGN KEY (`organization_id`,`line_id`) REFERENCES `inventory_withdrawal_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_line",
        "cya_ledger_line_assignment_org_fk",
        "ALTER TABLE `ledger_line` ADD CONSTRAINT `cya_ledger_line_assignment_org_fk` FOREIGN KEY (`organization_id`,`property_assignment_id`) REFERENCES `property_assignment` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_line",
        "cya_ledger_line_balance_org_fk",
        "ALTER TABLE `ledger_line` ADD CONSTRAINT `cya_ledger_line_balance_org_fk` FOREIGN KEY (`organization_id`,`balance_id`) REFERENCES `stock_balance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_line",
        "cya_ledger_line_counterpart_org_fk",
        "ALTER TABLE `ledger_line` ADD CONSTRAINT `cya_ledger_line_counterpart_org_fk` FOREIGN KEY (`organization_id`,`counterpart_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_line",
        "cya_ledger_line_item_org_fk",
        "ALTER TABLE `ledger_line` ADD CONSTRAINT `cya_ledger_line_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_line",
        "cya_ledger_line_location_org_fk",
        "ALTER TABLE `ledger_line` ADD CONSTRAINT `cya_ledger_line_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_line",
        "cya_ledger_line_unit_org_fk",
        "ALTER TABLE `ledger_line` ADD CONSTRAINT `cya_ledger_line_unit_org_fk` FOREIGN KEY (`organization_id`,`unit_conversion_id`) REFERENCES `unit_conversion` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_line",
        "cya_ledger_line_variant_org_fk",
        "ALTER TABLE `ledger_line` ADD CONSTRAINT `cya_ledger_line_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_line",
        "ledger_line_reverses_org_fk",
        "ALTER TABLE `ledger_line` ADD CONSTRAINT `ledger_line_reverses_org_fk` FOREIGN KEY (`organization_id`,`reverses_line_id`) REFERENCES `ledger_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_transaction",
        "cya_ledger_txn_actor_org_fk",
        "ALTER TABLE `ledger_transaction` ADD CONSTRAINT `cya_ledger_txn_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_transaction",
        "cya_ledger_txn_command_org_fk",
        "ALTER TABLE `ledger_transaction` ADD CONSTRAINT `cya_ledger_txn_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_transaction",
        "cya_ledger_txn_corrects_org_fk",
        "ALTER TABLE `ledger_transaction` ADD CONSTRAINT `cya_ledger_txn_corrects_org_fk` FOREIGN KEY (`organization_id`,`corrects_id`) REFERENCES `ledger_transaction` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "ledger_transaction",
        "ledger_txn_count_line_org_fk",
        "ALTER TABLE `ledger_transaction` ADD CONSTRAINT `ledger_txn_count_line_org_fk` FOREIGN KEY (`organization_id`,`count_line_id`) REFERENCES `inventory_count_line` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset",
        "cya_property_asset_cond_org_fk",
        "ALTER TABLE `property_asset` ADD CONSTRAINT `cya_property_asset_cond_org_fk` FOREIGN KEY (`organization_id`,`condition_id`) REFERENCES `property_condition` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset",
        "cya_property_asset_custodian_org_fk",
        "ALTER TABLE `property_asset` ADD CONSTRAINT `cya_property_asset_custodian_org_fk` FOREIGN KEY (`organization_id`,`custodian_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset",
        "cya_property_asset_home_org_fk",
        "ALTER TABLE `property_asset` ADD CONSTRAINT `cya_property_asset_home_org_fk` FOREIGN KEY (`organization_id`,`home_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset",
        "cya_property_asset_item_org_fk",
        "ALTER TABLE `property_asset` ADD CONSTRAINT `cya_property_asset_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset",
        "cya_property_asset_location_org_fk",
        "ALTER TABLE `property_asset` ADD CONSTRAINT `cya_property_asset_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset",
        "cya_property_asset_parent_org_fk",
        "ALTER TABLE `property_asset` ADD CONSTRAINT `cya_property_asset_parent_org_fk` FOREIGN KEY (`organization_id`,`parent_id`) REFERENCES `property_asset` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset",
        "cya_property_asset_responsible_org_fk",
        "ALTER TABLE `property_asset` ADD CONSTRAINT `cya_property_asset_responsible_org_fk` FOREIGN KEY (`organization_id`,`responsible_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset",
        "cya_property_asset_variant_org_fk",
        "ALTER TABLE `property_asset` ADD CONSTRAINT `cya_property_asset_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_actor_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_asset_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_asset_org_fk` FOREIGN KEY (`organization_id`,`asset_id`) REFERENCES `property_asset` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_command_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_cond_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_cond_org_fk` FOREIGN KEY (`organization_id`,`condition_id`) REFERENCES `property_condition` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_cust_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_cust_org_fk` FOREIGN KEY (`organization_id`,`custodian_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_home_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_home_org_fk` FOREIGN KEY (`organization_id`,`home_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_location_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_parent_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_parent_org_fk` FOREIGN KEY (`organization_id`,`parent_id`) REFERENCES `property_asset` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_resp_org_fk",
        "ALTER TABLE `property_asset_event` ADD CONSTRAINT `cya_property_asset_evt_resp_org_fk` FOREIGN KEY (`organization_id`,`responsible_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment",
        "cya_property_assignment_asset_org_fk",
        "ALTER TABLE `property_assignment` ADD CONSTRAINT `cya_property_assignment_asset_org_fk` FOREIGN KEY (`organization_id`,`asset_id`) REFERENCES `property_asset` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment",
        "cya_property_assignment_home_org_fk",
        "ALTER TABLE `property_assignment` ADD CONSTRAINT `cya_property_assignment_home_org_fk` FOREIGN KEY (`organization_id`,`home_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment",
        "cya_property_assignment_item_org_fk",
        "ALTER TABLE `property_assignment` ADD CONSTRAINT `cya_property_assignment_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment",
        "cya_property_assignment_location_org_fk",
        "ALTER TABLE `property_assignment` ADD CONSTRAINT `cya_property_assignment_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment",
        "cya_property_assignment_rcpt_org_fk",
        "ALTER TABLE `property_assignment` ADD CONSTRAINT `cya_property_assignment_rcpt_org_fk` FOREIGN KEY (`organization_id`,`recipient_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment",
        "cya_property_assignment_target_org_fk",
        "ALTER TABLE `property_assignment` ADD CONSTRAINT `cya_property_assignment_target_org_fk` FOREIGN KEY (`organization_id`,`target_asset_id`) REFERENCES `property_asset` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment",
        "cya_property_assignment_variant_org_fk",
        "ALTER TABLE `property_assignment` ADD CONSTRAINT `cya_property_assignment_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment_event",
        "cya_property_assignment_evt_actor_org_fk",
        "ALTER TABLE `property_assignment_event` ADD CONSTRAINT `cya_property_assignment_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment_event",
        "cya_property_assignment_evt_command_org_fk",
        "ALTER TABLE `property_assignment_event` ADD CONSTRAINT `cya_property_assignment_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_assignment_event",
        "cya_property_assignment_evt_doc_org_fk",
        "ALTER TABLE `property_assignment_event` ADD CONSTRAINT `cya_property_assignment_evt_doc_org_fk` FOREIGN KEY (`organization_id`,`assignment_id`) REFERENCES `property_assignment` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "cya_prop_audit_canceller_fk",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `cya_prop_audit_canceller_fk` FOREIGN KEY (`organization_id`,`cancelled_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "cya_prop_audit_cust_fk",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `cya_prop_audit_cust_fk` FOREIGN KEY (`organization_id`,`custodian_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "cya_prop_audit_finisher_fk",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `cya_prop_audit_finisher_fk` FOREIGN KEY (`organization_id`,`finished_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "cya_prop_audit_home_fk",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `cya_prop_audit_home_fk` FOREIGN KEY (`organization_id`,`home_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "cya_prop_audit_loc_fk",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `cya_prop_audit_loc_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "cya_prop_audit_opener_fk",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `cya_prop_audit_opener_fk` FOREIGN KEY (`organization_id`,`opened_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "cya_prop_audit_resp_fk",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `cya_prop_audit_resp_fk` FOREIGN KEY (`organization_id`,`responsible_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit",
        "cya_prop_audit_sched_fk",
        "ALTER TABLE `property_audit` ADD CONSTRAINT `cya_prop_audit_sched_fk` FOREIGN KEY (`organization_id`,`schedule_id`) REFERENCES `property_audit_schedule` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_event",
        "cya_prop_audit_evt_actor_fk",
        "ALTER TABLE `property_audit_event` ADD CONSTRAINT `cya_prop_audit_evt_actor_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_event",
        "cya_prop_audit_evt_audit_fk",
        "ALTER TABLE `property_audit_event` ADD CONSTRAINT `cya_prop_audit_evt_audit_fk` FOREIGN KEY (`organization_id`,`audit_id`) REFERENCES `property_audit` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_event",
        "cya_prop_audit_evt_cmd_fk",
        "ALTER TABLE `property_audit_event` ADD CONSTRAINT `cya_prop_audit_evt_cmd_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_asg_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_asg_fk` FOREIGN KEY (`organization_id`,`assignment_id`) REFERENCES `property_assignment` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_asset_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_asset_fk` FOREIGN KEY (`organization_id`,`asset_id`) REFERENCES `property_asset` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_audit_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_audit_fk` FOREIGN KEY (`organization_id`,`audit_id`) REFERENCES `property_audit` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_cust_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_cust_fk` FOREIGN KEY (`organization_id`,`custodian_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_home_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_home_fk` FOREIGN KEY (`organization_id`,`home_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_item_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_item_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_loc_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_loc_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_open_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_open_fk` FOREIGN KEY (`organization_id`,`open_assignment_id`) REFERENCES `property_assignment` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_resp_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_resp_fk` FOREIGN KEY (`organization_id`,`responsible_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_var_fk",
        "ALTER TABLE `property_audit_expected` ADD CONSTRAINT `cya_prop_audit_exp_var_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_actor_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_actor_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_asg_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_asg_fk` FOREIGN KEY (`organization_id`,`assignment_id`) REFERENCES `property_assignment` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_asset_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_asset_fk` FOREIGN KEY (`organization_id`,`asset_id`) REFERENCES `property_asset` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_audit_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_audit_fk` FOREIGN KEY (`organization_id`,`audit_id`) REFERENCES `property_audit` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_cevt_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_cevt_fk` FOREIGN KEY (`organization_id`,`condition_event_id`) REFERENCES `property_asset_event` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_cmd_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_cmd_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_cond_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_cond_fk` FOREIGN KEY (`organization_id`,`condition_id`) REFERENCES `property_condition` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_exp_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_exp_fk` FOREIGN KEY (`organization_id`,`expected_id`) REFERENCES `property_audit_expected` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_home_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_home_fk` FOREIGN KEY (`organization_id`,`home_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_loc_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_loc_fk` FOREIGN KEY (`organization_id`,`found_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_rcp_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_rcp_fk` FOREIGN KEY (`organization_id`,`found_recipient_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_repl_fk",
        "ALTER TABLE `property_audit_finding` ADD CONSTRAINT `cya_prop_audit_fnd_repl_fk` FOREIGN KEY (`organization_id`,`replaces_id`) REFERENCES `property_audit_finding` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_actor_fk",
        "ALTER TABLE `property_audit_resolution` ADD CONSTRAINT `cya_prop_audit_res_actor_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_aevt_fk",
        "ALTER TABLE `property_audit_resolution` ADD CONSTRAINT `cya_prop_audit_res_aevt_fk` FOREIGN KEY (`organization_id`,`asset_event_id`) REFERENCES `property_asset_event` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_audit_fk",
        "ALTER TABLE `property_audit_resolution` ADD CONSTRAINT `cya_prop_audit_res_audit_fk` FOREIGN KEY (`organization_id`,`audit_id`) REFERENCES `property_audit` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_cmd_fk",
        "ALTER TABLE `property_audit_resolution` ADD CONSTRAINT `cya_prop_audit_res_cmd_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_fnd_fk",
        "ALTER TABLE `property_audit_resolution` ADD CONSTRAINT `cya_prop_audit_res_fnd_fk` FOREIGN KEY (`organization_id`,`finding_id`) REFERENCES `property_audit_finding` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_gevt_fk",
        "ALTER TABLE `property_audit_resolution` ADD CONSTRAINT `cya_prop_audit_res_gevt_fk` FOREIGN KEY (`organization_id`,`assignment_event_id`) REFERENCES `property_assignment_event` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_inc_fk",
        "ALTER TABLE `property_audit_resolution` ADD CONSTRAINT `cya_prop_audit_res_inc_fk` FOREIGN KEY (`organization_id`,`incident_id`) REFERENCES `property_incident` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule",
        "cya_prop_audit_sched_creator_fk",
        "ALTER TABLE `property_audit_schedule` ADD CONSTRAINT `cya_prop_audit_sched_creator_fk` FOREIGN KEY (`organization_id`,`created_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule",
        "cya_prop_audit_sched_cust_fk",
        "ALTER TABLE `property_audit_schedule` ADD CONSTRAINT `cya_prop_audit_sched_cust_fk` FOREIGN KEY (`organization_id`,`custodian_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule",
        "cya_prop_audit_sched_home_fk",
        "ALTER TABLE `property_audit_schedule` ADD CONSTRAINT `cya_prop_audit_sched_home_fk` FOREIGN KEY (`organization_id`,`home_location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule",
        "cya_prop_audit_sched_loc_fk",
        "ALTER TABLE `property_audit_schedule` ADD CONSTRAINT `cya_prop_audit_sched_loc_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule",
        "cya_prop_audit_sched_resp_fk",
        "ALTER TABLE `property_audit_schedule` ADD CONSTRAINT `cya_prop_audit_sched_resp_fk` FOREIGN KEY (`organization_id`,`responsible_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule_event",
        "cya_prop_audit_sevt_actor_fk",
        "ALTER TABLE `property_audit_schedule_event` ADD CONSTRAINT `cya_prop_audit_sevt_actor_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule_event",
        "cya_prop_audit_sevt_cmd_fk",
        "ALTER TABLE `property_audit_schedule_event` ADD CONSTRAINT `cya_prop_audit_sevt_cmd_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_audit_schedule_event",
        "cya_prop_audit_sevt_sched_fk",
        "ALTER TABLE `property_audit_schedule_event` ADD CONSTRAINT `cya_prop_audit_sevt_sched_fk` FOREIGN KEY (`organization_id`,`schedule_id`) REFERENCES `property_audit_schedule` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_condition_event",
        "cya_property_cond_evt_cond_org_fk",
        "ALTER TABLE `property_condition_event` ADD CONSTRAINT `cya_property_cond_evt_cond_org_fk` FOREIGN KEY (`organization_id`,`condition_id`) REFERENCES `property_condition` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_condition_event",
        "cya_property_condition_evt_actor_org_fk",
        "ALTER TABLE `property_condition_event` ADD CONSTRAINT `cya_property_condition_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_condition_event",
        "cya_property_condition_evt_command_org_fk",
        "ALTER TABLE `property_condition_event` ADD CONSTRAINT `cya_property_condition_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident",
        "cya_property_incident_asgn_org_fk",
        "ALTER TABLE `property_incident` ADD CONSTRAINT `cya_property_incident_asgn_org_fk` FOREIGN KEY (`organization_id`,`assignment_id`) REFERENCES `property_assignment` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident",
        "cya_property_incident_asset_org_fk",
        "ALTER TABLE `property_incident` ADD CONSTRAINT `cya_property_incident_asset_org_fk` FOREIGN KEY (`organization_id`,`asset_id`) REFERENCES `property_asset` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident",
        "cya_property_incident_cond_org_fk",
        "ALTER TABLE `property_incident` ADD CONSTRAINT `cya_property_incident_cond_org_fk` FOREIGN KEY (`organization_id`,`reported_condition_id`) REFERENCES `property_condition` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident",
        "cya_property_incident_rep_org_fk",
        "ALTER TABLE `property_incident` ADD CONSTRAINT `cya_property_incident_rep_org_fk` FOREIGN KEY (`organization_id`,`reported_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident",
        "cya_property_incident_res_org_fk",
        "ALTER TABLE `property_incident` ADD CONSTRAINT `cya_property_incident_res_org_fk` FOREIGN KEY (`organization_id`,`resolved_by_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_event",
        "cya_property_incident_evt_actor_org_fk",
        "ALTER TABLE `property_incident_event` ADD CONSTRAINT `cya_property_incident_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_event",
        "cya_property_incident_evt_command_org_fk",
        "ALTER TABLE `property_incident_event` ADD CONSTRAINT `cya_property_incident_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_event",
        "cya_property_incident_evt_doc_org_fk",
        "ALTER TABLE `property_incident_event` ADD CONSTRAINT `cya_property_incident_evt_doc_org_fk` FOREIGN KEY (`organization_id`,`incident_id`) REFERENCES `property_incident` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_file",
        "cya_property_incident_file_actor_org_fk",
        "ALTER TABLE `property_incident_file` ADD CONSTRAINT `cya_property_incident_file_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_file",
        "cya_property_incident_file_command_org_fk",
        "ALTER TABLE `property_incident_file` ADD CONSTRAINT `cya_property_incident_file_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_file",
        "cya_property_incident_file_inc_org_fk",
        "ALTER TABLE `property_incident_file` ADD CONSTRAINT `cya_property_incident_file_inc_org_fk` FOREIGN KEY (`organization_id`,`incident_id`) REFERENCES `property_incident` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_file",
        "cya_property_incident_file_sf_org_fk",
        "ALTER TABLE `property_incident_file` ADD CONSTRAINT `cya_property_incident_file_sf_org_fk` FOREIGN KEY (`organization_id`,`stored_file_id`) REFERENCES `stored_file` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_file_event",
        "cya_property_incident_fevt_actor_org_fk",
        "ALTER TABLE `property_incident_file_event` ADD CONSTRAINT `cya_property_incident_fevt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_file_event",
        "cya_property_incident_fevt_command_org_fk",
        "ALTER TABLE `property_incident_file_event` ADD CONSTRAINT `cya_property_incident_fevt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_incident_file_event",
        "cya_property_incident_fevt_file_org_fk",
        "ALTER TABLE `property_incident_file_event` ADD CONSTRAINT `cya_property_incident_fevt_file_org_fk` FOREIGN KEY (`organization_id`,`file_id`) REFERENCES `property_incident_file` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_return_policy",
        "cya_property_return_policy_actor_org_fk",
        "ALTER TABLE `property_return_policy` ADD CONSTRAINT `cya_property_return_policy_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_return_policy",
        "cya_property_return_policy_command_org_fk",
        "ALTER TABLE `property_return_policy` ADD CONSTRAINT `cya_property_return_policy_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "property_return_policy",
        "cya_property_return_policy_item_org_fk",
        "ALTER TABLE `property_return_policy` ADD CONSTRAINT `cya_property_return_policy_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "receipt_type_event",
        "cya_receipt_type_evt_actor_org_fk",
        "ALTER TABLE `receipt_type_event` ADD CONSTRAINT `cya_receipt_type_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "receipt_type_event",
        "cya_receipt_type_evt_command_org_fk",
        "ALTER TABLE `receipt_type_event` ADD CONSTRAINT `cya_receipt_type_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "receipt_type_event",
        "cya_receipt_type_evt_type_org_fk",
        "ALTER TABLE `receipt_type_event` ADD CONSTRAINT `cya_receipt_type_evt_type_org_fk` FOREIGN KEY (`organization_id`,`receipt_type_id`) REFERENCES `receipt_type` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "recipient",
        "cya_recipient_user_org_fk",
        "ALTER TABLE `recipient` ADD CONSTRAINT `cya_recipient_user_org_fk` FOREIGN KEY (`organization_id`,`user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "recipient_event",
        "cya_recipient_evt_actor_org_fk",
        "ALTER TABLE `recipient_event` ADD CONSTRAINT `cya_recipient_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "recipient_event",
        "cya_recipient_evt_command_org_fk",
        "ALTER TABLE `recipient_event` ADD CONSTRAINT `cya_recipient_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "recipient_event",
        "cya_recipient_evt_recipient_org_fk",
        "ALTER TABLE `recipient_event` ADD CONSTRAINT `cya_recipient_evt_recipient_org_fk` FOREIGN KEY (`organization_id`,`recipient_id`) REFERENCES `recipient` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "scan_label",
        "cya_scan_label_actor_org_fk",
        "ALTER TABLE `scan_label` ADD CONSTRAINT `cya_scan_label_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "scan_label",
        "cya_scan_label_command_org_fk",
        "ALTER TABLE `scan_label` ADD CONSTRAINT `cya_scan_label_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "scan_label",
        "cya_scan_label_item_org_fk",
        "ALTER TABLE `scan_label` ADD CONSTRAINT `cya_scan_label_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "scan_label",
        "cya_scan_label_location_org_fk",
        "ALTER TABLE `scan_label` ADD CONSTRAINT `cya_scan_label_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "scan_label",
        "cya_scan_label_unit_org_fk",
        "ALTER TABLE `scan_label` ADD CONSTRAINT `cya_scan_label_unit_org_fk` FOREIGN KEY (`organization_id`,`unit_conversion_id`) REFERENCES `unit_conversion` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "scan_label",
        "cya_scan_label_variant_org_fk",
        "ALTER TABLE `scan_label` ADD CONSTRAINT `cya_scan_label_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_balance",
        "cya_stock_balance_item_org_fk",
        "ALTER TABLE `stock_balance` ADD CONSTRAINT `cya_stock_balance_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_balance",
        "cya_stock_balance_location_org_fk",
        "ALTER TABLE `stock_balance` ADD CONSTRAINT `cya_stock_balance_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_balance",
        "cya_stock_balance_variant_org_fk",
        "ALTER TABLE `stock_balance` ADD CONSTRAINT `cya_stock_balance_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold",
        "stock_hold_actor_org_fk",
        "ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold",
        "stock_hold_balance_org_fk",
        "ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_balance_org_fk` FOREIGN KEY (`organization_id`,`balance_id`) REFERENCES `stock_balance` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold",
        "stock_hold_command_org_fk",
        "ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold",
        "stock_hold_item_org_fk",
        "ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold",
        "stock_hold_location_org_fk",
        "ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold",
        "stock_hold_variant_org_fk",
        "ALTER TABLE `stock_hold` ADD CONSTRAINT `stock_hold_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold_event",
        "stock_hold_evt_actor_org_fk",
        "ALTER TABLE `stock_hold_event` ADD CONSTRAINT `stock_hold_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold_event",
        "stock_hold_evt_command_org_fk",
        "ALTER TABLE `stock_hold_event` ADD CONSTRAINT `stock_hold_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold_event",
        "stock_hold_evt_hold_org_fk",
        "ALTER TABLE `stock_hold_event` ADD CONSTRAINT `stock_hold_evt_hold_org_fk` FOREIGN KEY (`organization_id`,`hold_id`) REFERENCES `stock_hold` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_hold_event",
        "stock_hold_evt_restores_org_fk",
        "ALTER TABLE `stock_hold_event` ADD CONSTRAINT `stock_hold_evt_restores_org_fk` FOREIGN KEY (`organization_id`,`restores_event_id`) REFERENCES `stock_hold_event` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_threshold",
        "stock_thr_actor_org_fk",
        "ALTER TABLE `stock_threshold` ADD CONSTRAINT `stock_thr_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_threshold",
        "stock_thr_command_org_fk",
        "ALTER TABLE `stock_threshold` ADD CONSTRAINT `stock_thr_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_threshold",
        "stock_thr_item_org_fk",
        "ALTER TABLE `stock_threshold` ADD CONSTRAINT `stock_thr_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_threshold",
        "stock_thr_location_org_fk",
        "ALTER TABLE `stock_threshold` ADD CONSTRAINT `stock_thr_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_threshold",
        "stock_thr_variant_org_fk",
        "ALTER TABLE `stock_threshold` ADD CONSTRAINT `stock_thr_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_threshold_event",
        "stock_thr_evt_actor_org_fk",
        "ALTER TABLE `stock_threshold_event` ADD CONSTRAINT `stock_thr_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_threshold_event",
        "stock_thr_evt_command_org_fk",
        "ALTER TABLE `stock_threshold_event` ADD CONSTRAINT `stock_thr_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "stock_threshold_event",
        "stock_thr_evt_thr_org_fk",
        "ALTER TABLE `stock_threshold_event` ADD CONSTRAINT `stock_thr_evt_thr_org_fk` FOREIGN KEY (`organization_id`,`threshold_id`) REFERENCES `stock_threshold` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "storage_location",
        "cya_storage_loc_parent_org_fk",
        "ALTER TABLE `storage_location` ADD CONSTRAINT `cya_storage_loc_parent_org_fk` FOREIGN KEY (`organization_id`,`parent_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "storage_location",
        "cya_storage_loc_transfer_org_fk",
        "ALTER TABLE `storage_location` ADD CONSTRAINT `cya_storage_loc_transfer_org_fk` FOREIGN KEY (`organization_id`,`transfer_id`) REFERENCES `inventory_transfer` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "storage_location_event",
        "cya_storage_evt_actor_org_fk",
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "storage_location_event",
        "cya_storage_evt_command_org_fk",
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "storage_location_event",
        "cya_storage_evt_location_org_fk",
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_location_org_fk` FOREIGN KEY (`organization_id`,`location_id`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "storage_location_event",
        "cya_storage_evt_parent_org_fk",
        "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_parent_org_fk` FOREIGN KEY (`organization_id`,`parent_id_at_time`) REFERENCES `storage_location` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "supplier_event",
        "cya_supplier_evt_actor_org_fk",
        "ALTER TABLE `supplier_event` ADD CONSTRAINT `cya_supplier_evt_actor_org_fk` FOREIGN KEY (`organization_id`,`actor_user_id`) REFERENCES `user` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "supplier_event",
        "cya_supplier_evt_command_org_fk",
        "ALTER TABLE `supplier_event` ADD CONSTRAINT `cya_supplier_evt_command_org_fk` FOREIGN KEY (`organization_id`,`command_id`) REFERENCES `command_receipt` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "supplier_event",
        "cya_supplier_evt_supplier_org_fk",
        "ALTER TABLE `supplier_event` ADD CONSTRAINT `cya_supplier_evt_supplier_org_fk` FOREIGN KEY (`organization_id`,`supplier_id`) REFERENCES `supplier` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "unit_conversion",
        "cya_unit_conversion_item_org_fk",
        "ALTER TABLE `unit_conversion` ADD CONSTRAINT `cya_unit_conversion_item_org_fk` FOREIGN KEY (`organization_id`,`item_id`) REFERENCES `catalog_item` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "unit_conversion",
        "cya_unit_conversion_variant_org_fk",
        "ALTER TABLE `unit_conversion` ADD CONSTRAINT `cya_unit_conversion_variant_org_fk` FOREIGN KEY (`organization_id`,`variant_id`) REFERENCES `catalog_variant` (`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "catalog_barcode",
        "cya_catalog_barcode_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "catalog_event",
        "cya_catalog_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("catalog_event", "cya_catalog_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "catalog_event",
        "cya_catalog_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "catalog_item",
        "cya_catalog_item_names",
        "json_type(`alternate_names`) = 'ARRAY' and json_length(`alternate_names`) <= 20",
    ),
    (
        "catalog_item",
        "cya_catalog_item_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "catalog_item",
        "cya_catalog_item_warning_days",
        "`expiry_warning_days` is null or json_type(`expiry_warning_days`) = 'ARRAY' and json_length(`expiry_warning_days`) <= 5 and (json_length(`expiry_warning_days`) <= 0 or json_type(json_extract(`expiry_warning_days`,'$[0]')) = 'INTEGER' and cast(json_value(`expiry_warning_days`,'$[0]') as signed) between 1 and 365) and (json_length(`expiry_warning_days`) <= 1 or json_type(json_extract(`expiry_warning_days`,'$[1]')) = 'INTEGER' and cast(json_value(`expiry_warning_days`,'$[1]') as signed) between 1 and 365 and cast(json_value(`expiry_warning_days`,'$[1]') as signed) < cast(json_value(`expiry_warning_days`,'$[0]') as signed)) and (json_length(`expiry_warning_days`) <= 2 or json_type(json_extract(`expiry_warning_days`,'$[2]')) = 'INTEGER' and cast(json_value(`expiry_warning_days`,'$[2]') as signed) between 1 and 365 and cast(json_value(`expiry_warning_days`,'$[2]') as signed) < cast(json_value(`expiry_warning_days`,'$[1]') as signed)) and (json_length(`expiry_warning_days`) <= 3 or json_type(json_extract(`expiry_warning_days`,'$[3]')) = 'INTEGER' and cast(json_value(`expiry_warning_days`,'$[3]') as signed) between 1 and 365 and cast(json_value(`expiry_warning_days`,'$[3]') as signed) < cast(json_value(`expiry_warning_days`,'$[2]') as signed)) and (json_length(`expiry_warning_days`) <= 4 or json_type(json_extract(`expiry_warning_days`,'$[4]')) = 'INTEGER' and cast(json_value(`expiry_warning_days`,'$[4]') as signed) between 1 and 365 and cast(json_value(`expiry_warning_days`,'$[4]') as signed) < cast(json_value(`expiry_warning_days`,'$[3]') as signed))",
    ),
    (
        "catalog_supplier_item",
        "cya_catalog_source_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "catalog_supplier_item",
        "cya_catalog_source_variant_key",
        "`variant_id` is null and `variant_key` = '' or `variant_id` is not null and `variant_key` = convert(`variant_id` using utf8mb4)",
    ),
    (
        "catalog_supplier_quote",
        "cya_supplier_quote_custom_roles",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "catalog_supplier_quote",
        "cya_supplier_quote_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "catalog_supplier_quote",
        "cya_supplier_quote_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "catalog_variant",
        "cya_catalog_variant_attributes",
        "json_type(`attributes`) = 'OBJECT' and json_length(`attributes`) between 1 and 10",
    ),
    (
        "catalog_variant",
        "cya_catalog_variant_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "cost_correction",
        "cya_cost_corr_custom_roles",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "cost_correction",
        "cya_cost_corr_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "cost_correction",
        "cya_cost_corr_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "cost_layer",
        "cya_cost_layer_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inspection_item_catalog_map",
        "cya_item_catalog_map_variant_key",
        "`catalog_variant_id` is null and `variant_key` = '' or `catalog_variant_id` is not null and `variant_key` = convert(`catalog_variant_id` using utf8mb4)",
    ),
    (
        "inventory_backdating_window",
        "inv_backdating_window_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_backdating_window",
        "inv_backdating_window_names",
        "json_type(`actor_custom_role_names_at_time`) = 'ARRAY' and json_length(`actor_custom_role_names_at_time`) = json_length(`actor_custom_roles_at_time`)",
    ),
    (
        "inventory_backdating_window",
        "inv_backdating_window_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_backdating_window",
        "inv_backdating_window_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_count",
        "cya_inv_count_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_count_event",
        "cya_inv_count_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_count_event",
        "cya_inv_count_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("inventory_count_event", "cya_inv_count_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "inventory_count_event",
        "cya_inv_count_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_count_group",
        "cya_inv_count_group_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_count_line",
        "cya_inv_count_line_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_count_line_result",
        "cya_inv_count_res_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_count_reconciliation",
        "cya_inv_count_rec_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_count_reconciliation",
        "cya_inv_count_rec_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_count_reconciliation",
        "cya_inv_count_rec_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_count_recount_request",
        "cya_inv_count_rcr_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_count_recount_request",
        "cya_inv_count_rcr_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_count_recount_request",
        "cya_inv_count_rcr_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_destination",
        "cya_inv_destination_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_destination_event",
        "cya_inv_destination_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_destination_event",
        "cya_inv_destination_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_destination_event",
        "cya_inv_destination_evt_snapshot",
        "json_type(`snapshot`) = 'OBJECT'",
    ),
    (
        "inventory_destination_event",
        "cya_inv_destination_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_discrepancy",
        "cya_inv_discrepancy_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_discrepancy_event",
        "cya_inv_disc_evt_custom_roles",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_discrepancy_event",
        "cya_inv_disc_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_discrepancy_event",
        "cya_inv_disc_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_disposition",
        "cya_inv_disposition_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_disposition_event",
        "cya_inv_disposition_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_disposition_event",
        "cya_inv_disposition_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_disposition_event",
        "cya_inv_disposition_evt_snapshot",
        "json_type(`snapshot`) = 'OBJECT'",
    ),
    (
        "inventory_disposition_event",
        "cya_inv_disposition_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_disposition_line",
        "cya_inv_disposition_line_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_disposition_pick",
        "cya_inv_disposition_pick_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_disposition_reason",
        "cya_inv_disposition_reason_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_disposition_reason_event",
        "cya_inv_disposition_reason_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_disposition_reason_event",
        "cya_inv_disposition_reason_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_disposition_reason_event",
        "cya_inv_disposition_reason_evt_snapshot",
        "json_type(`snapshot`) = 'OBJECT'",
    ),
    (
        "inventory_disposition_reason_event",
        "cya_inv_disposition_reason_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_grant",
        "cya_inventory_grant_custom_roles",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_grant",
        "cya_inventory_grant_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_grant",
        "cya_inventory_grant_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_import_record",
        "inv_import_record_target_uuid",
        "cast(`target_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_import_record",
        "inv_import_record_txn_uuid",
        "`ledger_transaction_id` is null or cast(`ledger_transaction_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_import_record",
        "inv_import_record_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_receipt",
        "cya_inv_receipt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_receipt_event",
        "cya_inv_receipt_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_receipt_event",
        "cya_inv_receipt_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("inventory_receipt_event", "cya_inv_receipt_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "inventory_receipt_event",
        "cya_inv_receipt_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_receipt_line",
        "cya_inv_receipt_line_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_return",
        "cya_inv_return_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_return_event",
        "cya_inv_return_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_return_event",
        "cya_inv_return_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("inventory_return_event", "cya_inv_return_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "inventory_return_event",
        "cya_inv_return_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_return_line",
        "cya_inv_return_line_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_transfer",
        "cya_inv_transfer_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_transfer_event",
        "cya_inv_transfer_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_transfer_event",
        "cya_inv_transfer_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_transfer_event",
        "cya_inv_transfer_evt_snapshot",
        "json_type(`snapshot`) = 'OBJECT'",
    ),
    (
        "inventory_transfer_event",
        "cya_inv_transfer_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_transfer_line",
        "cya_inv_transfer_line_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_transfer_pick",
        "cya_inv_transfer_pick_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_transfer_receipt",
        "cya_inv_transfer_rcpt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_transfer_receipt_line",
        "cya_inv_transfer_rcpt_line_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_transfer_shortfall",
        "cya_inv_transfer_short_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_withdrawal",
        "cya_inv_withdrawal_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_withdrawal_event",
        "cya_inv_withdrawal_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "inventory_withdrawal_event",
        "cya_inv_withdrawal_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "inventory_withdrawal_event",
        "cya_inv_withdrawal_evt_snapshot",
        "json_type(`snapshot`) = 'OBJECT'",
    ),
    (
        "inventory_withdrawal_event",
        "cya_inv_withdrawal_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_withdrawal_line",
        "cya_inv_withdrawal_line_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "inventory_withdrawal_pick",
        "cya_inv_withdrawal_pick_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "ledger_line",
        "cya_ledger_line_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "ledger_transaction",
        "cya_ledger_txn_custom_roles",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "ledger_transaction",
        "cya_ledger_txn_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "ledger_transaction",
        "cya_ledger_txn_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_asset",
        "cya_property_asset_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_custom_roles",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_asset_event",
        "cya_property_asset_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("property_asset_event", "cya_property_asset_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "property_asset_event",
        "cya_property_asset_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_assignment",
        "cya_property_assignment_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_assignment_event",
        "cya_property_assignment_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_assignment_event",
        "cya_property_assignment_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_assignment_event",
        "cya_property_assignment_evt_snapshot",
        "json_type(`snapshot`) = 'OBJECT'",
    ),
    (
        "property_assignment_event",
        "cya_property_assignment_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_audit",
        "cya_prop_audit_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_audit_event",
        "cya_prop_audit_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_audit_event",
        "cya_prop_audit_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_audit_event",
        "cya_prop_audit_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_audit_expected",
        "cya_prop_audit_exp_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_audit_finding",
        "cya_prop_audit_fnd_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_audit_resolution",
        "cya_prop_audit_res_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_audit_schedule",
        "cya_prop_audit_sched_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_audit_schedule_event",
        "cya_prop_audit_sevt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_audit_schedule_event",
        "cya_prop_audit_sevt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_audit_schedule_event",
        "cya_prop_audit_sevt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_condition",
        "cya_property_condition_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_condition_event",
        "cya_property_condition_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_condition_event",
        "cya_property_condition_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_condition_event",
        "cya_property_condition_evt_snapshot",
        "json_type(`snapshot`) = 'OBJECT'",
    ),
    (
        "property_condition_event",
        "cya_property_condition_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_incident",
        "cya_property_incident_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_incident_event",
        "cya_property_incident_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_incident_event",
        "cya_property_incident_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_incident_event",
        "cya_property_incident_evt_snapshot",
        "json_type(`snapshot`) = 'OBJECT'",
    ),
    (
        "property_incident_event",
        "cya_property_incident_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_incident_file",
        "cya_property_incident_file_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_incident_file",
        "cya_property_incident_file_op_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_incident_file",
        "cya_property_incident_file_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_incident_file",
        "cya_property_incident_file_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_incident_file_event",
        "cya_property_incident_fevt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_incident_file_event",
        "cya_property_incident_fevt_op_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_incident_file_event",
        "cya_property_incident_fevt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_incident_file_event",
        "cya_property_incident_fevt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "property_return_policy",
        "cya_property_return_policy_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "property_return_policy",
        "cya_property_return_policy_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "property_return_policy",
        "cya_property_return_policy_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "receipt_type",
        "cya_receipt_type_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "receipt_type_event",
        "cya_receipt_type_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "receipt_type_event",
        "cya_receipt_type_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("receipt_type_event", "cya_receipt_type_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "receipt_type_event",
        "cya_receipt_type_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "recipient",
        "cya_recipient_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "recipient_event",
        "cya_recipient_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("recipient_event", "cya_recipient_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "recipient_event",
        "cya_recipient_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "scan_label",
        "cya_scan_label_custom_roles",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "scan_label",
        "cya_scan_label_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "scan_label",
        "cya_scan_label_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stock_balance",
        "cya_stock_balance_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stock_hold",
        "stock_hold_batch_uuid",
        "cast(`batch_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    ("stock_hold", "stock_hold_custom", "json_type(`actor_custom_roles_at_time`) = 'ARRAY'"),
    (
        "stock_hold",
        "stock_hold_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "stock_hold",
        "stock_hold_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stock_hold_event",
        "stock_hold_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "stock_hold_event",
        "stock_hold_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("stock_hold_event", "stock_hold_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "stock_hold_event",
        "stock_hold_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stock_threshold",
        "stock_threshold_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "stock_threshold",
        "stock_threshold_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "stock_threshold",
        "stock_threshold_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "stock_threshold_event",
        "stock_thr_evt_custom",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "stock_threshold_event",
        "stock_thr_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("stock_threshold_event", "stock_thr_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "stock_threshold_event",
        "stock_thr_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "storage_location",
        "cya_storage_loc_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "storage_location_event",
        "cya_storage_evt_custom_roles",
        "json_type(`actor_custom_roles_at_time`) = 'ARRAY'",
    ),
    (
        "storage_location_event",
        "cya_storage_evt_parent_uuid",
        "`parent_id_at_time` is null or cast(`parent_id_at_time` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "storage_location_event",
        "cya_storage_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    (
        "storage_location_event",
        "cya_storage_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "supplier",
        "cya_supplier_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "supplier_event",
        "cya_supplier_evt_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("supplier_event", "cya_supplier_evt_snapshot", "json_type(`snapshot`) = 'OBJECT'"),
    (
        "supplier_event",
        "cya_supplier_evt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    ("unit_conversion", "cya_unit_conversion_base_unit", "`base_unit` regexp '[^[:space:]]'"),
    (
        "unit_conversion",
        "cya_unit_conversion_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "unit_conversion",
        "cya_unit_conversion_variant_key",
        "`variant_id` is null and `variant_key` = '' or `variant_id` is not null and `variant_key` = convert(`variant_id` using utf8mb4)",
    ),
]

# A generated column has no Django field; it lets one active schedule cover one scope.
SCOPE_KEY = (
    "ALTER TABLE `property_audit_schedule` ADD COLUMN `scope_key` CHAR(64) CHARACTER SET ascii COLLATE ascii_bin AS (SHA2(CONCAT_WS('|', IFNULL(RTRIM(`home_location_id`),'-'), HEX(`category`), IFNULL(RTRIM(`location_id`),'-'), IFNULL(RTRIM(`vehicle_id`),'-'), HEX(`vehicle_text`), IFNULL(RTRIM(`custodian_id`),'-'), IFNULL(RTRIM(`responsible_id`),'-')), 256)) STORED",
    "ALTER TABLE `property_audit_schedule` ADD CONSTRAINT `prop_audit_sched_scope_key` UNIQUE (`organization_id`, `scope_key`)",
)
SCOPE_KEY_REVERSE = (
    "ALTER TABLE `property_audit_schedule` DROP INDEX `prop_audit_sched_scope_key`",
    "ALTER TABLE `property_audit_schedule` DROP COLUMN `scope_key`",
)

# trigger: statement, in the order MariaDB runs the triggers of one table and event
TRIGGERS = {
    "cya_catalog_barcode_bd": "CREATE TRIGGER `cya_catalog_barcode_bd` BEFORE DELETE ON `catalog_barcode` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog records are never deleted'",
    "cya_catalog_barcode_bi": """CREATE TRIGGER `cya_catalog_barcode_bi` BEFORE INSERT ON `catalog_barcode`
FOR EACH ROW BEGIN
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id AND v.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog barcode variant mismatch'; END IF;
IF NEW.unit_conversion_id IS NOT NULL THEN BEGIN
DECLARE n INT DEFAULT 0;
DECLARE replaced INT DEFAULT 0;
SELECT COUNT(*) INTO n FROM catalog_item i WHERE i.id=NEW.item_id FOR UPDATE;
SELECT COUNT(*) INTO n FROM unit_conversion u WHERE u.id=NEW.unit_conversion_id
 AND u.item_id=NEW.item_id AND u.state='ACTIVE'
 AND (u.variant_id <=> NEW.variant_id OR u.variant_id IS NULL) LOCK IN SHARE MODE;
IF NEW.variant_id IS NOT NULL THEN
 SELECT COUNT(*) INTO replaced FROM unit_conversion u JOIN unit_conversion o
  ON o.item_id=u.item_id AND o.active_unit_key=u.unit_key
  WHERE u.id=NEW.unit_conversion_id AND u.variant_id IS NULL AND o.variant_id=NEW.variant_id
  LOCK IN SHARE MODE;
END IF;
IF n = 0 OR replaced > 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog barcode packaging unit mismatch'; END IF;
END; END IF;
END""",
    "cya_catalog_barcode_bu": """CREATE TRIGGER `cya_catalog_barcode_bu` BEFORE UPDATE ON `catalog_barcode`
FOR EACH ROW BEGIN
IF NOT (NEW.item_id <=> OLD.item_id) OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (NEW.unit_conversion_id <=> OLD.unit_conversion_id)
 OR NOT (BINARY NEW.code <=> BINARY OLD.code) OR OLD.state <> 'ACTIVE' OR NEW.state <> 'RETIRED'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog barcode is retired, never edited'; END IF;
END""",
    "cya_catalog_evt_delete": "CREATE TRIGGER `cya_catalog_evt_delete` BEFORE DELETE ON `catalog_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_catalog_evt_bi": "CREATE TRIGGER `cya_catalog_evt_bi` BEFORE INSERT ON `catalog_event`\nFOR EACH ROW BEGIN\nIF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id\n AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id\n AND r.recorded_at=NEW.recorded_at AND (\n  (NEW.event_type='ITEM_CREATED' AND r.command_type='CATALOG_ITEM_CREATE') OR\n  (NEW.event_type='ITEM_UPDATED' AND r.command_type='CATALOG_ITEM_UPDATE') OR\n  (NEW.event_type='ITEM_DEACTIVATED' AND r.command_type='CATALOG_ITEM_SET_ACTIVE') OR\n  (NEW.event_type='ITEM_REACTIVATED' AND r.command_type='CATALOG_ITEM_SET_ACTIVE') OR\n  (NEW.event_type='VARIANT_CREATED' AND r.command_type='CATALOG_VARIANT_CREATE') OR\n  (NEW.event_type='VARIANT_UPDATED' AND r.command_type='CATALOG_VARIANT_UPDATE') OR\n  (NEW.event_type='VARIANT_DEACTIVATED' AND r.command_type='CATALOG_VARIANT_SET_ACTIVE') OR\n  (NEW.event_type='VARIANT_REACTIVATED' AND r.command_type='CATALOG_VARIANT_SET_ACTIVE') OR\n  (NEW.event_type='BARCODE_ADDED' AND r.command_type='CATALOG_BARCODE_ADD') OR\n  (NEW.event_type='BARCODE_RETIRED' AND r.command_type='CATALOG_BARCODE_RETIRE') OR\n  (NEW.event_type='SOURCE_ADDED' AND r.command_type='CATALOG_SOURCE_ADD') OR\n  (NEW.event_type='SOURCE_UPDATED' AND r.command_type='CATALOG_SOURCE_UPDATE') OR\n  (NEW.event_type IN ('SOURCE_DEACTIVATED','SOURCE_REACTIVATED') AND r.command_type='CATALOG_SOURCE_SET_ACTIVE') OR\n  (NEW.event_type='UNIT_ADDED' AND r.command_type='CATALOG_UNIT_ADD') OR\n  (NEW.event_type IN ('UNIT_RETIRED','BARCODE_RETIRED') AND r.command_type='CATALOG_UNIT_RETIRE')))\nAND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.catalog_item_ids'), JSON_QUOTE(NEW.item_id)) AND NEW.event_type IN ('ITEM_CREATED','ITEM_UPDATED','ITEM_DEACTIVATED','ITEM_REACTIVATED','VARIANT_CREATED','VARIANT_UPDATED','VARIANT_DEACTIVATED','VARIANT_REACTIVATED','BARCODE_ADDED','BARCODE_RETIRED','SOURCE_ADDED','SOURCE_UPDATED','SOURCE_DEACTIVATED','SOURCE_REACTIVATED','UNIT_ADDED','UNIT_RETIRED') AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event receipt attribution mismatch'; END IF;\nIF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM catalog_event e\n WHERE e.item_id=NEW.item_id)\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event sequence mismatch'; END IF;\nIF (NEW.event_type LIKE 'VARIANT\\_%' AND (NEW.variant_id IS NULL OR NEW.barcode_id IS NOT NULL))\n OR (NEW.event_type LIKE 'BARCODE\\_%' AND NEW.barcode_id IS NULL)\n OR (NEW.event_type LIKE 'ITEM\\_%' AND (NEW.variant_id IS NOT NULL OR NEW.barcode_id IS NOT NULL))\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event subject mismatch'; END IF;\nIF (NEW.event_type LIKE 'SOURCE\\_%') <> (NEW.supplier_item_id IS NOT NULL)\n OR (NEW.event_type LIKE 'SOURCE\\_%' AND NEW.barcode_id IS NOT NULL)\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event subject mismatch'; END IF;\nIF NEW.supplier_item_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_supplier_item s\n WHERE s.id=NEW.supplier_item_id AND s.item_id=NEW.item_id AND s.variant_id <=> NEW.variant_id)\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event supplier item mismatch'; END IF;\nIF (NEW.event_type LIKE 'UNIT\\_%') <> (NEW.unit_conversion_id IS NOT NULL)\n OR (NEW.event_type LIKE 'UNIT\\_%' AND (NEW.barcode_id IS NOT NULL\n  OR NEW.supplier_item_id IS NOT NULL))\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event subject mismatch'; END IF;\nIF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u\n WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id AND u.variant_id <=> NEW.variant_id)\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event packaging unit mismatch'; END IF;\nIF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v\n WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event variant mismatch'; END IF;\nIF NEW.barcode_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_barcode b\n WHERE b.id=NEW.barcode_id AND b.item_id=NEW.item_id AND b.variant_id <=> NEW.variant_id)\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog event barcode mismatch'; END IF;\nEND",
    "cya_catalog_evt_update": "CREATE TRIGGER `cya_catalog_evt_update` BEFORE UPDATE ON `catalog_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_catalog_item_bd": "CREATE TRIGGER `cya_catalog_item_bd` BEFORE DELETE ON `catalog_item` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog records are never deleted'",
    "cya_catalog_item_id_bi": """CREATE TRIGGER `cya_catalog_item_id_bi` BEFORE INSERT ON `catalog_item`
FOR EACH ROW BEGIN
DECLARE held INT DEFAULT 0;
DECLARE clash INT DEFAULT 0;
SELECT 1 INTO held FROM `organization` g WHERE g.id=NEW.organization_id FOR UPDATE;
SELECT COUNT(*) INTO clash FROM `catalog_variant` o WHERE o.organization_id=NEW.organization_id
 AND o.internal_id=NEW.internal_id LOCK IN SHARE MODE;
IF clash > 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog internal id already used'; END IF;
END""",
    "cya_catalog_item_count_bi": """CREATE TRIGGER `cya_catalog_item_count_bi` BEFORE INSERT ON `catalog_item`
FOR EACH ROW BEGIN
IF NEW.kind = 'INVENTORY' AND NOT (NEW.tracking_mode <=> 'INDIVIDUAL')
 AND EXISTS (SELECT 1 FROM inventory_count c
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND c.item_id IS NULL AND (c.category='' OR c.category=BINARY NEW.category))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no countable item joins an open count scope';
END IF;
END""",
    "cya_catalog_item_id_bu": """CREATE TRIGGER `cya_catalog_item_id_bu` BEFORE UPDATE ON `catalog_item`
FOR EACH ROW BEGIN
DECLARE held INT DEFAULT 0;
DECLARE clash INT DEFAULT 0;
SELECT 1 INTO held FROM `organization` g WHERE g.id=NEW.organization_id FOR UPDATE;
SELECT COUNT(*) INTO clash FROM `catalog_variant` o WHERE o.organization_id=NEW.organization_id
 AND o.internal_id=NEW.internal_id LOCK IN SHARE MODE;
IF clash > 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog internal id already used'; END IF;
END""",
    "cya_catalog_item_unit_bu": """CREATE TRIGGER `cya_catalog_item_unit_bu` BEFORE UPDATE ON `catalog_item`
FOR EACH ROW BEGIN
DECLARE n INT DEFAULT 0;
IF NOT (BINARY NEW.base_unit <=> BINARY OLD.base_unit) THEN
 SELECT COUNT(*) INTO n FROM unit_conversion u
  WHERE u.item_id=OLD.id AND u.state='ACTIVE' LOCK IN SHARE MODE;
 IF n > 0 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'base unit has active packaging units';
 END IF;
END IF;
END""",
    "cya_catalog_item_count_bu": """CREATE TRIGGER `cya_catalog_item_count_bu` BEFORE UPDATE ON `catalog_item`
FOR EACH ROW BEGIN
IF NOT (BINARY OLD.category <=> BINARY NEW.category) AND EXISTS (SELECT 1 FROM inventory_count c
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND c.category <> '' AND (c.category=BINARY OLD.category OR c.category=BINARY NEW.category))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an open count scopes this category';
END IF;
IF (NOT (OLD.kind <=> NEW.kind) OR NOT (OLD.tracking_mode <=> NEW.tracking_mode))
 AND EXISTS (SELECT 1 FROM inventory_count c
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND (c.item_id=NEW.id OR (c.item_id IS NULL AND (c.category='' OR c.category=BINARY OLD.category
  OR c.category=BINARY NEW.category))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an open count covers this item';
END IF;
END""",
    "cya_catalog_source_bd": "CREATE TRIGGER `cya_catalog_source_bd` BEFORE DELETE ON `catalog_supplier_item` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier items are never deleted'",
    "cya_catalog_source_bi": """CREATE TRIGGER `cya_catalog_source_bi` BEFORE INSERT ON `catalog_supplier_item`
FOR EACH ROW BEGIN
DECLARE supplier_active BOOL DEFAULT NULL;
SELECT s.active INTO supplier_active FROM supplier s
 WHERE s.id=NEW.supplier_id AND s.organization_id=NEW.organization_id LOCK IN SHARE MODE;
IF supplier_active IS NULL OR NOT supplier_active
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier item needs an active supplier'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier item variant mismatch'; END IF;
END""",
    "cya_catalog_source_bu": """CREATE TRIGGER `cya_catalog_source_bu` BEFORE UPDATE ON `catalog_supplier_item`
FOR EACH ROW BEGIN
DECLARE supplier_active BOOL DEFAULT NULL;
IF NOT (NEW.item_id <=> OLD.item_id) OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (NEW.variant_key <=> OLD.variant_key) OR NOT (NEW.supplier_id <=> OLD.supplier_id)
 OR NOT (NEW.organization_id <=> OLD.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier item subject is fixed'; END IF;
IF NEW.active AND NOT OLD.active THEN
 SELECT s.active INTO supplier_active FROM supplier s WHERE s.id=NEW.supplier_id LOCK IN SHARE MODE;
 IF supplier_active IS NULL OR NOT supplier_active
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier item needs an active supplier'; END IF;
END IF;
END""",
    "cya_supplier_quote_delete": "CREATE TRIGGER `cya_supplier_quote_delete` BEFORE DELETE ON `catalog_supplier_quote` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_supplier_quote_bi": """CREATE TRIGGER `cya_supplier_quote_bi` BEFORE INSERT ON `catalog_supplier_quote`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='CATALOG_QUOTE_ADD')
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.quote_ids'), JSON_QUOTE(NEW.id)) AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'quoted price receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(q.sequence),0)+1 FROM catalog_supplier_quote q
 WHERE q.supplier_item_id=NEW.supplier_item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'quoted price sequence mismatch'; END IF;
END""",
    "cya_supplier_quote_update": "CREATE TRIGGER `cya_supplier_quote_update` BEFORE UPDATE ON `catalog_supplier_quote` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_catalog_variant_bd": "CREATE TRIGGER `cya_catalog_variant_bd` BEFORE DELETE ON `catalog_variant` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog records are never deleted'",
    "cya_catalog_variant_id_bi": """CREATE TRIGGER `cya_catalog_variant_id_bi` BEFORE INSERT ON `catalog_variant`
FOR EACH ROW BEGIN
DECLARE held INT DEFAULT 0;
DECLARE clash INT DEFAULT 0;
SELECT 1 INTO held FROM `organization` g WHERE g.id=NEW.organization_id FOR UPDATE;
SELECT COUNT(*) INTO clash FROM `catalog_item` o WHERE o.organization_id=NEW.organization_id
 AND o.internal_id=NEW.internal_id LOCK IN SHARE MODE;
IF clash > 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog internal id already used'; END IF;
END""",
    "cya_catalog_variant_count_bi": """CREATE TRIGGER `cya_catalog_variant_count_bi` BEFORE INSERT ON `catalog_variant`
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM inventory_count c JOIN catalog_item i ON i.id=NEW.item_id
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND (c.item_id=NEW.item_id OR (c.item_id IS NULL
  AND (c.category='' OR c.category=BINARY i.category))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no variant joins an open count scope';
END IF;
END""",
    "cya_catalog_variant_id_bu": """CREATE TRIGGER `cya_catalog_variant_id_bu` BEFORE UPDATE ON `catalog_variant`
FOR EACH ROW BEGIN
DECLARE held INT DEFAULT 0;
DECLARE clash INT DEFAULT 0;
SELECT 1 INTO held FROM `organization` g WHERE g.id=NEW.organization_id FOR UPDATE;
SELECT COUNT(*) INTO clash FROM `catalog_item` o WHERE o.organization_id=NEW.organization_id
 AND o.internal_id=NEW.internal_id LOCK IN SHARE MODE;
IF clash > 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog internal id already used'; END IF;
END""",
    "cya_cost_corr_delete": "CREATE TRIGGER `cya_cost_corr_delete` BEFORE DELETE ON `cost_correction` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_cost_corr_bi": """CREATE TRIGGER `cya_cost_corr_bi` BEFORE INSERT ON `cost_correction`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='COST_CORRECT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cost correction receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(c.sequence),0)+1 FROM cost_correction c
 WHERE c.layer_id=NEW.layer_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cost correction sequence mismatch'; END IF;
END""",
    "cya_cost_corr_update": "CREATE TRIGGER `cya_cost_corr_update` BEFORE UPDATE ON `cost_correction` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_cost_layer_delete": "CREATE TRIGGER `cya_cost_layer_delete` BEFORE DELETE ON `cost_layer` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_cost_layer_bi": """CREATE TRIGGER `cya_cost_layer_bi` BEFORE INSERT ON `cost_layer`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM ledger_line l JOIN ledger_transaction t
  ON t.id=l.ledger_transaction_id
 WHERE l.id=NEW.ledger_line_id AND l.organization_id=NEW.organization_id
 AND l.balance_id=NEW.balance_id AND l.base_quantity=NEW.quantity
 AND t.transaction_type=NEW.origin)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cost layer must be its incoming line';
END IF;
END""",
    "cya_cost_layer_update": "CREATE TRIGGER `cya_cost_layer_update` BEFORE UPDATE ON `cost_layer` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_item_catalog_map_bd": "CREATE TRIGGER `cya_item_catalog_map_bd` BEFORE DELETE ON `inspection_item_catalog_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_item_catalog_map_bi": """CREATE TRIGGER `cya_item_catalog_map_bi` BEFORE INSERT ON `inspection_item_catalog_map`
FOR EACH ROW BEGIN
DECLARE expected INT;
DECLARE prior_effect VARCHAR(8);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INSPECTION_ITEM_CATALOG_MAP_SET')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.map_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inspection_item_catalog_map e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a catalog mapping is written only by its command'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='INSPECTION_ITEM_CATALOG_MAP_SET'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.map_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog mapping receipt attribution mismatch';
END IF;
IF NEW.catalog_variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.catalog_variant_id AND v.organization_id=NEW.organization_id
 AND v.item_id=NEW.catalog_item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a mapped variant belongs to the catalog item';
END IF;
IF NEW.effect='MAPPED' AND NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.catalog_item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode='CONSUMABLE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an inspection item maps only to consumable stock';
END IF;
IF NEW.effect='MAPPED' AND (NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.catalog_item_id
 AND i.active=1) OR (NEW.catalog_variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.catalog_variant_id AND v.active=1)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new mapping names an active catalog item and variant';
END IF;
SELECT COALESCE(MAX(g.revision),0)+1 INTO expected FROM inspection_item_catalog_map g
 WHERE g.organization_id=NEW.organization_id AND g.inspection_item_id=NEW.inspection_item_id AND g.catalog_item_id=NEW.catalog_item_id AND BINARY g.variant_key=BINARY NEW.variant_key;
IF NEW.revision <> expected
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog mapping revision mismatch'; END IF;
IF NEW.revision=1 AND NEW.prior_map_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a first catalog mapping has no prior'; END IF;
IF NEW.revision>1 AND NOT EXISTS (SELECT 1 FROM inspection_item_catalog_map p WHERE p.id=NEW.prior_map_id
 AND p.revision=NEW.revision-1 AND p.organization_id=NEW.organization_id AND p.inspection_item_id=NEW.inspection_item_id AND p.catalog_item_id=NEW.catalog_item_id AND BINARY p.variant_key=BINARY NEW.variant_key)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog mapping prior revision mismatch';
END IF;
SET prior_effect = (SELECT p.effect FROM inspection_item_catalog_map p WHERE p.id=NEW.prior_map_id);
IF (NEW.effect='MAPPED' AND NOT (prior_effect IS NULL OR prior_effect='UNMAPPED'))
 OR (NEW.effect='UNMAPPED' AND NOT (prior_effect <=> 'MAPPED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a catalog mapping alternates mapped and unmapped';
END IF;
END""",
    "cya_item_catalog_map_bu": "CREATE TRIGGER `cya_item_catalog_map_bu` BEFORE UPDATE ON `inspection_item_catalog_map` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_backdating_window_delete": "CREATE TRIGGER `cya_inv_backdating_window_delete` BEFORE DELETE ON `inventory_backdating_window` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_backdating_window_bi": """CREATE TRIGGER `cya_inv_backdating_window_bi`
BEFORE INSERT ON `inventory_backdating_window`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_BACKDATING_WINDOW_SET'
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.window_id'))=NEW.id
  AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a backdating window is set by its command';
END IF;
IF NEW.revision <> (
 SELECT IFNULL(MAX(w.revision),0)+1 FROM inventory_backdating_window w
  WHERE w.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'backdating window revision mismatch'; END IF;
END""",
    "cya_inv_backdating_window_update": "CREATE TRIGGER `cya_inv_backdating_window_update` BEFORE UPDATE ON `inventory_backdating_window` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_bd": "CREATE TRIGGER `cya_inv_count_bd` BEFORE DELETE ON `inventory_count` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'counts are never deleted'",
    "cya_inv_count_bi": """CREATE TRIGGER `cya_inv_count_bi` BEFORE INSERT ON `inventory_count`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_COUNT_OPEN','INVENTORY_SPOT_COUNT')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id)
 AND r.actor_user_id=NEW.opened_by_id AND r.recorded_at=NEW.opened_at
 AND r.command_type=IF(NEW.kind='SPOT','INVENTORY_SPOT_COUNT','INVENTORY_COUNT_OPEN'))
AND NOT (NEW.revision=1 AND EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'), JSON_QUOTE(NEW.id)) AND r.actor_user_id=NEW.opened_by_id AND r.recorded_at=NEW.opened_at AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id AND e.count_id=NEW.id) AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count is opened only by its command'; END IF;
IF NEW.revision <> 1 OR NEW.status <> IF(NEW.kind='SPOT','FINISHED','OPEN')
 OR (NEW.kind='SPOT' AND (NOT (NEW.finished_by_id <=> NEW.opened_by_id)
  OR NOT (NEW.finished_at <=> NEW.opened_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count starts open, a spot count finished';
END IF;
IF NOT EXISTS (SELECT 1 FROM storage_location l WHERE l.id=NEW.location_id
 AND l.state='ACTIVE' AND l.kind <> 'IN_TRANSIT')
 OR (NEW.item_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
  AND i.kind='INVENTORY' AND i.tracking_mode <> 'INDIVIDUAL'))
 OR (NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
  WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count scope is countable stock'; END IF;
END""",
    "cya_inv_count_bu": """CREATE TRIGGER `cya_inv_count_bu` BEFORE UPDATE ON `inventory_count`
FOR EACH ROW BEGIN
IF OLD.status = 'FINISHED' THEN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_COUNT_RECONCILE','INVENTORY_COUNT_LINE_ADJUST','INVENTORY_COUNT_LINE_RECOUNT')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finished count changes only by its review'; END IF;
IF NEW.status <> 'FINISHED' OR NOT (NEW.finished_by_id <=> OLD.finished_by_id)
 OR NOT (NEW.finished_at <=> OLD.finished_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finished count stays finished';
END IF;
ELSE
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_COUNT_FINISH','INVENTORY_COUNT_CANCEL')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id)
 AND ((NEW.status='FINISHED' AND r.command_type='INVENTORY_COUNT_FINISH'
  AND r.actor_user_id <=> NEW.finished_by_id AND r.recorded_at <=> NEW.finished_at)
 OR (NEW.status='CANCELLED' AND r.command_type='INVENTORY_COUNT_CANCEL'
  AND r.actor_user_id <=> NEW.cancelled_by_id AND r.recorded_at <=> NEW.cancelled_at)))
AND NOT (NEW.status='FINISHED' AND EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.finished_by_id AND r.recorded_at=NEW.finished_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'), JSON_QUOTE(NEW.id)) AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count changes only by its command'; END IF;
IF OLD.status <> 'OPEN' OR OLD.kind <> 'SESSION' OR NEW.status = 'OPEN'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only an open session is finished or cancelled';
END IF;
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.kind <=> OLD.kind)
 OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (BINARY NEW.category <=> BINARY OLD.category)
 OR NOT (NEW.item_id <=> OLD.item_id) OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (BINARY NEW.title <=> BINARY OLD.title) OR NOT (BINARY NEW.note <=> BINARY OLD.note)
 OR NOT (NEW.opened_by_id <=> OLD.opened_by_id) OR NOT (NEW.opened_at <=> OLD.opened_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count scope and opening are fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count revision mismatch'; END IF;
END""",
    "cya_inv_count_evt_bd": "CREATE TRIGGER `cya_inv_count_evt_bd` BEFORE DELETE ON `inventory_count_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_evt_bi": """CREATE TRIGGER `cya_inv_count_evt_bi` BEFORE INSERT ON `inventory_count_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE prev_number INT DEFAULT 0;
DECLARE k VARCHAR(7);
DECLARE p VARCHAR(32);
SET k = (SELECT c.kind FROM inventory_count c WHERE c.id=NEW.count_id
 AND c.organization_id=NEW.organization_id);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND k IS NOT NULL
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.count_id AND (
  (NEW.event_type='OPENED' AND k='SESSION' AND r.command_type='INVENTORY_COUNT_OPEN') OR
  (NEW.event_type='LINES_RECORDED' AND k='SESSION'
   AND r.command_type='INVENTORY_COUNT_RECORD') OR
  (NEW.event_type='FINISHED' AND k='SESSION' AND r.command_type='INVENTORY_COUNT_FINISH') OR
  (NEW.event_type='FINISHED' AND k='SPOT' AND r.command_type='INVENTORY_SPOT_COUNT') OR
  (NEW.event_type='CANCELLED' AND k='SESSION' AND r.command_type='INVENTORY_COUNT_CANCEL') OR
  (NEW.event_type='RECONCILED' AND r.command_type='INVENTORY_COUNT_RECONCILE') OR
  (NEW.event_type='ADJUSTED' AND r.command_type='INVENTORY_COUNT_LINE_ADJUST') OR
  (NEW.event_type='RECOUNT_REQUESTED' AND r.command_type='INVENTORY_COUNT_LINE_RECOUNT')))
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'), JSON_QUOTE(NEW.count_id)) AND NEW.event_type IN ('OPENED','FINISHED') AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_count_event e
 WHERE e.count_id=NEW.count_id)
 OR (NEW.sequence = 1) <> (NEW.event_type = IF(k='SPOT','FINISHED','OPENED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count h WHERE h.id=NEW.count_id
 AND h.organization_id=NEW.organization_id
 AND h.status=(CASE NEW.event_type WHEN 'FINISHED' THEN 'FINISHED'
  WHEN 'CANCELLED' THEN 'CANCELLED'
  WHEN 'RECONCILED' THEN 'FINISHED' WHEN 'ADJUSTED' THEN 'FINISHED'
  WHEN 'RECOUNT_REQUESTED' THEN 'FINISHED' ELSE 'OPEN' END)
 AND IFNULL(json_length(NEW.snapshot) =
  IF(NEW.event_type IN ('RECONCILED','ADJUSTED','RECOUNT_REQUESTED'), 20, 18), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.kind'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.kind')) = BINARY h.kind, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.status'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.status')) = BINARY h.status, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = h.revision, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.location_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.location_id')) = BINARY h.location_id, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.category'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.category')) = BINARY h.category, FALSE)
 AND IFNULL(IF(h.item_id IS NULL, json_type(json_extract(NEW.snapshot,'$.item_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.item_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.item_id')) = BINARY h.item_id), FALSE)
 AND IFNULL(IF(h.variant_id IS NULL, json_type(json_extract(NEW.snapshot,'$.variant_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.variant_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.variant_id')) = BINARY h.variant_id), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.title'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.title')) = BINARY h.title, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.note'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.note')) = BINARY h.note, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.opened_by_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.opened_by_id')) = BINARY h.opened_by_id, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.opened_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.opened_at')) = BINARY DATE_FORMAT(h.opened_at,'%Y-%m-%dT%H:%i:%s.%fZ'), FALSE)
 AND IFNULL(IF(h.finished_by_id IS NULL, json_type(json_extract(NEW.snapshot,'$.finished_by_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.finished_by_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.finished_by_id')) = BINARY h.finished_by_id), FALSE)
 AND IFNULL(IF(DATE_FORMAT(h.finished_at,'%Y-%m-%dT%H:%i:%s.%fZ') IS NULL, json_type(json_extract(NEW.snapshot,'$.finished_at'))='NULL', json_type(json_extract(NEW.snapshot,'$.finished_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.finished_at')) = BINARY DATE_FORMAT(h.finished_at,'%Y-%m-%dT%H:%i:%s.%fZ')), FALSE)
 AND IFNULL(IF(h.cancelled_by_id IS NULL, json_type(json_extract(NEW.snapshot,'$.cancelled_by_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.cancelled_by_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.cancelled_by_id')) = BINARY h.cancelled_by_id), FALSE)
 AND IFNULL(IF(DATE_FORMAT(h.cancelled_at,'%Y-%m-%dT%H:%i:%s.%fZ') IS NULL, json_type(json_extract(NEW.snapshot,'$.cancelled_at'))='NULL', json_type(json_extract(NEW.snapshot,'$.cancelled_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.cancelled_at')) = BINARY DATE_FORMAT(h.cancelled_at,'%Y-%m-%dT%H:%i:%s.%fZ')), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.cancel_reason'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.cancel_reason')) = BINARY h.cancel_reason, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event does not match its count';
END IF;
SET n = IF(NEW.event_type = 'OPENED',
 (SELECT COUNT(*) FROM inventory_count_group g WHERE g.count_id=NEW.count_id), 0);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.groups'))='ARRAY'
 AND json_length(NEW.snapshot,'$.groups') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event worklist does not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.groups[', i, ']');
 IF NOT EXISTS (SELECT 1 FROM inventory_count_group g WHERE g.count_id=NEW.count_id
  AND g.group_number = i + 1 AND IFNULL(json_length(NEW.snapshot,p) = 8, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.group_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.group_number')) = g.group_number, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.group_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.group_id'))) = BINARY g.id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.balance_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.balance_id'))) = BINARY g.balance_id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.location_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.location_id'))) = BINARY g.location_id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.item_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.item_id'))) = BINARY g.item_id, FALSE)
  AND IFNULL(IF(g.variant_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.variant_id'))) = BINARY g.variant_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.lot')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.lot'))) = BINARY g.lot, FALSE)
  AND IFNULL(IF(DATE_FORMAT(g.expiry,'%Y-%m-%d') IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.expiry')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.expiry')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.expiry'))) = BINARY DATE_FORMAT(g.expiry,'%Y-%m-%d')), FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event worklist does not match';
 END IF;
 SET i = i + 1;
END WHILE;
SET n = (SELECT COUNT(*) FROM inventory_count_line x WHERE x.count_id=NEW.count_id
 AND x.command_id=NEW.command_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
 OR ((NEW.event_type = 'LINES_RECORDED' OR (k = 'SPOT' AND NEW.event_type = 'FINISHED')) AND n = 0)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event lines do not match';
END IF;
SET i = 0;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 IF NOT EXISTS (SELECT 1 FROM inventory_count_line x WHERE x.count_id=NEW.count_id
  AND x.command_id=NEW.command_id AND x.line_number > prev_number
  AND IFNULL(json_length(NEW.snapshot,p) = 14, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.line_id'))) = BINARY x.id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.line_number')) = x.line_number, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.location_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.location_id'))) = BINARY x.location_id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.item_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.item_id'))) = BINARY x.item_id, FALSE)
  AND IFNULL(IF(x.variant_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.variant_id'))) = BINARY x.variant_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.lot')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.lot'))) = BINARY x.lot, FALSE)
  AND IFNULL(IF(DATE_FORMAT(x.expiry,'%Y-%m-%d') IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.expiry')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.expiry')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.expiry'))) = BINARY DATE_FORMAT(x.expiry,'%Y-%m-%d')), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.counted_quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.counted_quantity')) = x.counted_quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.finding')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.finding'))) = BINARY x.finding, FALSE)
  AND IFNULL(IF(x.group_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.group_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.group_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.group_id'))) = BINARY x.group_id), FALSE)
  AND IFNULL(IF(x.balance_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.balance_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.balance_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.balance_id'))) = BINARY x.balance_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.counter_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.counter_id'))) = BINARY x.actor_user_id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.counted_at')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.counted_at'))) = BINARY DATE_FORMAT(x.recorded_at,'%Y-%m-%dT%H:%i:%s.%fZ'), FALSE)
  AND IFNULL(IF(x.replaces_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.replaces_line_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.replaces_line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.replaces_line_id'))) = BINARY x.replaces_id), FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event lines do not match';
 END IF;
 SET prev_number = json_extract(NEW.snapshot, CONCAT(p, '.line_number'));
 SET i = i + 1;
END WHILE;
IF NEW.event_type IN ('RECONCILED','ADJUSTED','RECOUNT_REQUESTED') THEN
 SET n = (SELECT COUNT(*) FROM inventory_count_line_result x
  JOIN inventory_count_reconciliation q ON q.id=x.reconciliation_id
  WHERE q.command_id=NEW.command_id AND q.count_id=NEW.count_id);
 IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.results'))='ARRAY'
   AND json_length(NEW.snapshot,'$.results') = n, FALSE)
  OR (NEW.event_type = 'RECONCILED' AND n <> (SELECT COUNT(*)
   FROM inventory_count_line y WHERE y.count_id=NEW.count_id AND NOT EXISTS (SELECT 1 FROM inventory_count_line z WHERE z.replaces_id=y.id)))
  OR (NEW.event_type <> 'RECONCILED' AND n <> 0)
  OR (NEW.event_type = 'RECONCILED') <>
   IFNULL(json_type(json_extract(NEW.snapshot,'$.line_id'))='NULL', FALSE)
  OR NOT IFNULL(IF((CASE NEW.event_type WHEN 'ADJUSTED' THEN (SELECT t.count_line_id FROM ledger_transaction t JOIN inventory_count_line y ON y.id=t.count_line_id WHERE t.command_id=NEW.command_id AND t.transaction_type='COUNT_ADJUSTMENT' AND y.count_id=NEW.count_id) WHEN 'RECOUNT_REQUESTED' THEN (SELECT q.line_id FROM inventory_count_recount_request q WHERE q.command_id=NEW.command_id AND q.count_id=NEW.count_id) ELSE NULL END) IS NULL, json_type(json_extract(NEW.snapshot,'$.line_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.line_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.line_id')) = BINARY (CASE NEW.event_type WHEN 'ADJUSTED' THEN (SELECT t.count_line_id FROM ledger_transaction t JOIN inventory_count_line y ON y.id=t.count_line_id WHERE t.command_id=NEW.command_id AND t.transaction_type='COUNT_ADJUSTMENT' AND y.count_id=NEW.count_id) WHEN 'RECOUNT_REQUESTED' THEN (SELECT q.line_id FROM inventory_count_recount_request q WHERE q.command_id=NEW.command_id AND q.count_id=NEW.count_id) ELSE NULL END)), FALSE)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event results do not match';
 END IF;
 SET i = 0;
 SET prev_number = 0;
 WHILE i < n DO
  SET p = CONCAT('$.results[', i, ']');
  IF NOT EXISTS (SELECT 1 FROM inventory_count_line_result x
   JOIN inventory_count_reconciliation q ON q.id=x.reconciliation_id
   JOIN inventory_count_line y ON y.id=x.line_id
   WHERE q.command_id=NEW.command_id AND y.line_number > prev_number
   AND IFNULL(json_length(NEW.snapshot,p) = 6, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.line_id'))) = BINARY x.line_id, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.line_number')) = y.line_number, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.location_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.location_id'))) = BINARY y.location_id, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.expected_quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.expected_quantity')) = x.expected_quantity, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.difference')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.difference')) = x.difference, FALSE)
   AND IFNULL(IF(x.discrepancy_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.discrepancy_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.discrepancy_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.discrepancy_id'))) = BINARY x.discrepancy_id), FALSE))
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count event results do not match';
  END IF;
  SET prev_number = json_extract(NEW.snapshot, CONCAT(p, '.line_number'));
  SET i = i + 1;
 END WHILE;
END IF;
END""",
    "cya_inv_count_evt_bu": "CREATE TRIGGER `cya_inv_count_evt_bu` BEFORE UPDATE ON `inventory_count_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_group_bd": "CREATE TRIGGER `cya_inv_count_group_bd` BEFORE DELETE ON `inventory_count_group` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_group_bi": """CREATE TRIGGER `cya_inv_count_group_bi` BEFORE INSERT ON `inventory_count_group`
FOR EACH ROW BEGIN
DECLARE cur CHAR(36);
DECLARE scope CHAR(36);
DECLARE depth INT DEFAULT 0;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_COUNT_OPEN')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.count_id
 AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id))
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'), JSON_QUOTE(NEW.count_id)) AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count worklist is written only when its session opens'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count c WHERE c.id=NEW.count_id
 AND c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN'
 AND (c.item_id IS NULL OR c.item_id=NEW.item_id) AND (c.variant_id IS NULL OR c.variant_id <=> NEW.variant_id) AND (c.category = '' OR EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id AND BINARY i.category = BINARY c.category)))
 OR NEW.group_number <> (SELECT COALESCE(MAX(g.group_number),0)+1 FROM inventory_count_group g
  WHERE g.count_id=NEW.count_id)
 OR NOT EXISTS (SELECT 1 FROM stock_balance b WHERE b.id=NEW.balance_id
  AND b.organization_id=NEW.organization_id AND b.item_id=NEW.item_id AND b.variant_id <=> NEW.variant_id AND b.location_id=NEW.location_id AND BINARY b.lot = BINARY NEW.lot AND b.expiry <=> NEW.expiry)
 OR NOT (EXISTS (SELECT 1 FROM storage_location l WHERE l.id=NEW.location_id AND l.state='ACTIVE' AND l.kind <> 'IN_TRANSIT') AND EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id AND i.kind='INVENTORY' AND i.tracking_mode <> 'INDIVIDUAL') AND IF(NEW.variant_id IS NULL, NOT EXISTS (SELECT 1 FROM catalog_variant v WHERE v.item_id=NEW.item_id), EXISTS (SELECT 1 FROM catalog_variant v WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a worklist row is a stock group in scope';
END IF;
SET scope = (SELECT c.location_id FROM inventory_count c WHERE c.id=NEW.count_id);
SET cur = NEW.location_id;
SET depth = 0;
WHILE cur IS NOT NULL AND cur <> scope AND depth < 1000 DO
 SET cur = (SELECT l.parent_id FROM storage_location l WHERE l.id=cur);
 SET depth = depth + 1;
END WHILE;
IF cur IS NULL OR cur <> scope
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a worklist row is a stock group in scope'; END IF;
END""",
    "cya_inv_count_group_bu": "CREATE TRIGGER `cya_inv_count_group_bu` BEFORE UPDATE ON `inventory_count_group` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_line_bd": "CREATE TRIGGER `cya_inv_count_line_bd` BEFORE DELETE ON `inventory_count_line` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_line_bi": """CREATE TRIGGER `cya_inv_count_line_bi` BEFORE INSERT ON `inventory_count_line`
FOR EACH ROW BEGIN
DECLARE cur CHAR(36);
DECLARE scope CHAR(36);
DECLARE depth INT DEFAULT 0;
DECLARE k VARCHAR(7);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_COUNT_RECORD','INVENTORY_SPOT_COUNT')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.count_id
 AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at
 AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id))
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'), JSON_QUOTE(NEW.count_id)) AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count line is written only by its command';
END IF;
SET k = (SELECT c.kind FROM inventory_count c WHERE c.id=NEW.count_id
 AND c.organization_id=NEW.organization_id
 AND ((c.kind='SESSION' AND c.status='OPEN') OR (c.kind='SPOT' AND NOT EXISTS (
  SELECT 1 FROM inventory_count_line y WHERE y.count_id=NEW.count_id))));
IF k IS NULL OR NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND (r.command_type=IF(k='SPOT','INVENTORY_SPOT_COUNT','INVENTORY_COUNT_RECORD') OR r.command_type='INVENTORY_IMPORT'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count lines are recorded only while open';
END IF;
IF NEW.line_number <> (SELECT COALESCE(MAX(y.line_number),0)+1 FROM inventory_count_line y
 WHERE y.count_id=NEW.count_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'count line number mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count c WHERE c.id=NEW.count_id AND (c.item_id IS NULL OR c.item_id=NEW.item_id) AND (c.variant_id IS NULL OR c.variant_id <=> NEW.variant_id) AND (c.category = '' OR EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id AND BINARY i.category = BINARY c.category)))
 OR NOT (EXISTS (SELECT 1 FROM storage_location l WHERE l.id=NEW.location_id AND l.state='ACTIVE' AND l.kind <> 'IN_TRANSIT') AND EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id AND i.kind='INVENTORY' AND i.tracking_mode <> 'INDIVIDUAL') AND IF(NEW.variant_id IS NULL, NOT EXISTS (SELECT 1 FROM catalog_variant v WHERE v.item_id=NEW.item_id), EXISTS (SELECT 1 FROM catalog_variant v WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count line is countable stock in scope';
END IF;
SET scope = (SELECT c.location_id FROM inventory_count c WHERE c.id=NEW.count_id);
SET cur = NEW.location_id;
SET depth = 0;
WHILE cur IS NOT NULL AND cur <> scope AND depth < 1000 DO
 SET cur = (SELECT l.parent_id FROM storage_location l WHERE l.id=cur);
 SET depth = depth + 1;
END WHILE;
IF cur IS NULL OR cur <> scope
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count line is countable stock in scope'; END IF;
IF (NEW.group_id IS NOT NULL AND (k = 'SPOT' OR NOT EXISTS (
  SELECT 1 FROM inventory_count_group b WHERE b.id=NEW.group_id AND b.count_id=NEW.count_id
  AND b.item_id=NEW.item_id AND b.variant_id <=> NEW.variant_id AND b.location_id=NEW.location_id AND BINARY b.lot = BINARY NEW.lot AND b.expiry <=> NEW.expiry)))
 OR (NEW.group_id IS NULL AND k = 'SESSION' AND EXISTS (
  SELECT 1 FROM inventory_count_group b WHERE b.count_id=NEW.count_id AND b.item_id=NEW.item_id AND b.variant_id <=> NEW.variant_id AND b.location_id=NEW.location_id AND BINARY b.lot = BINARY NEW.lot AND b.expiry <=> NEW.expiry))
 OR (k = 'SESSION' AND (NEW.group_id IS NULL) <> (NEW.finding = 'UNEXPECTED'))
 OR (k = 'SPOT' AND (NEW.finding = 'COUNTED') <> (NEW.balance_id IS NOT NULL))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count line finding does not match';
END IF;
IF NEW.balance_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM stock_balance b
 WHERE b.id=NEW.balance_id AND b.organization_id=NEW.organization_id AND b.item_id=NEW.item_id AND b.variant_id <=> NEW.variant_id AND b.location_id=NEW.location_id AND BINARY b.lot = BINARY NEW.lot AND b.expiry <=> NEW.expiry)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a count line group does not match'; END IF;
IF NEW.replaces_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_count_line y
 WHERE y.id=NEW.replaces_id AND y.count_id=NEW.count_id AND y.line_number < NEW.line_number)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a correction replaces a line of its count';
END IF;
IF NEW.replaces_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_count_line y
 WHERE y.id=NEW.replaces_id AND y.location_id=NEW.location_id AND y.item_id=NEW.item_id
 AND y.variant_id <=> NEW.variant_id AND BINARY y.lot <=> BINARY NEW.lot
 AND y.expiry <=> NEW.expiry AND y.group_id <=> NEW.group_id
 AND y.balance_id <=> NEW.balance_id)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a correction keeps the stock group of the line it replaces';
END IF;
END""",
    "cya_inv_count_line_bu": "CREATE TRIGGER `cya_inv_count_line_bu` BEFORE UPDATE ON `inventory_count_line` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_res_bd": "CREATE TRIGGER `cya_inv_count_res_bd` BEFORE DELETE ON `inventory_count_line_result` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_res_bi": """CREATE TRIGGER `cya_inv_count_res_bi` BEFORE INSERT ON `inventory_count_line_result`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM inventory_count_reconciliation n
  JOIN inventory_count c ON c.id=n.count_id
  WHERE n.id=NEW.reconciliation_id AND n.organization_id=NEW.organization_id
  AND n.count_id=NEW.count_id AND c.status='FINISHED'
  AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=n.command_id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count result belongs to its running reconciliation';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count_line y WHERE y.id=NEW.line_id
  AND y.count_id=NEW.count_id AND NOT EXISTS (SELECT 1 FROM inventory_count_line z WHERE z.replaces_id=y.id)
  AND NEW.difference = y.counted_quantity - NEW.expected_quantity
  AND NEW.expected_quantity = (SELECT IFNULL(SUM(l.base_quantity),0) FROM ledger_line l
   WHERE l.organization_id=y.organization_id AND l.item_id=y.item_id
   AND l.variant_id <=> y.variant_id AND l.location_id=y.location_id
   AND BINARY l.lot = BINARY y.lot AND l.expiry <=> y.expiry AND l.effective_at <= y.recorded_at
   AND EXISTS (SELECT 1 FROM ledger_transaction t WHERE t.id=l.ledger_transaction_id)))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count result is a current line against the ledger at its count';
END IF;
IF NEW.discrepancy_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d
  WHERE d.id=NEW.discrepancy_id AND d.kind='COUNT_DIFFERENCE' AND d.source_count_line_id=NEW.line_id
  AND d.quantity=ABS(NEW.difference) AND d.status NOT IN ('RESOLVED','DISMISSED'))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count result names an open discrepancy of its difference';
END IF;
END""",
    "cya_inv_count_res_bu": "CREATE TRIGGER `cya_inv_count_res_bu` BEFORE UPDATE ON `inventory_count_line_result` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_rec_bd": "CREATE TRIGGER `cya_inv_count_rec_bd` BEFORE DELETE ON `inventory_count_reconciliation` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_rec_bi": """CREATE TRIGGER `cya_inv_count_rec_bi` BEFORE INSERT ON `inventory_count_reconciliation`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_COUNT_RECONCILE'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.count_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.reconciliation_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a reconciliation is written only by its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count c WHERE c.id=NEW.count_id
  AND c.organization_id=NEW.organization_id AND c.status='FINISHED')
 OR NEW.run_number <> (SELECT COALESCE(MAX(n.run_number),0)+1
  FROM inventory_count_reconciliation n WHERE n.count_id=NEW.count_id)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a reconciliation is the next run of a finished count';
END IF;
END""",
    "cya_inv_count_rec_bu": "CREATE TRIGGER `cya_inv_count_rec_bu` BEFORE UPDATE ON `inventory_count_reconciliation` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_rcr_bd": "CREATE TRIGGER `cya_inv_count_rcr_bd` BEFORE DELETE ON `inventory_count_recount_request` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_count_rcr_bi": """CREATE TRIGGER `cya_inv_count_rcr_bi` BEFORE INSERT ON `inventory_count_recount_request`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_COUNT_LINE_RECOUNT'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=NEW.count_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.line_id'))=NEW.line_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recount request is written only by its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_count_line y JOIN inventory_count c ON c.id=y.count_id
  WHERE y.id=NEW.line_id AND y.count_id=NEW.count_id AND y.organization_id=NEW.organization_id
  AND c.status='FINISHED' AND NOT EXISTS (SELECT 1 FROM inventory_count_line z WHERE z.replaces_id=y.id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a recount request names a current line of a finished count';
END IF;
END""",
    "cya_inv_count_rcr_bu": "CREATE TRIGGER `cya_inv_count_rcr_bu` BEFORE UPDATE ON `inventory_count_recount_request` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_destination_bd": "CREATE TRIGGER `cya_inv_destination_bd` BEFORE DELETE ON `inventory_destination` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'destinations are never deleted'",
    "cya_inv_destination_bi": """CREATE TRIGGER `cya_inv_destination_bi` BEFORE INSERT ON `inventory_destination`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_DESTINATION_CREATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.destination_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_destination_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a destination is written by its command'; END IF;
IF NEW.revision <> 1 OR NOT NEW.active
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a destination starts active'; END IF;
END""",
    "cya_inv_destination_bu": """CREATE TRIGGER `cya_inv_destination_bu` BEFORE UPDATE ON `inventory_destination`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_DESTINATION_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.destination_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_destination_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a destination changes only by its command'; END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'destination revision mismatch'; END IF;
END""",
    "cya_inv_destination_evt_delete": "CREATE TRIGGER `cya_inv_destination_evt_delete` BEFORE DELETE ON `inventory_destination_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_destination_evt_bi": """CREATE TRIGGER `cya_inv_destination_evt_bi` BEFORE INSERT
ON `inventory_destination_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.destination_id'))=NEW.destination_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_DESTINATION_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_DESTINATION_UPDATE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'destination event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_destination_event e
 WHERE e.destination_id=NEW.destination_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'destination event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_destination h WHERE h.id=NEW.destination_id
 AND h.organization_id=NEW.organization_id
 AND IFNULL(json_length(NEW.snapshot) = 4, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY h.name, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND (json_unquote(json_extract(NEW.snapshot,'$.active'))='true') = (h.active <> 0), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = h.sort_order, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = h.revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'destination event does not match';
END IF;
END""",
    "cya_inv_destination_evt_update": "CREATE TRIGGER `cya_inv_destination_evt_update` BEFORE UPDATE ON `inventory_destination_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_discrepancy_bd": "CREATE TRIGGER `cya_inv_discrepancy_bd` BEFORE DELETE ON `inventory_discrepancy` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancies are never deleted'",
    "cya_inv_discrepancy_bi": """CREATE TRIGGER `cya_inv_discrepancy_bi` BEFORE INSERT ON `inventory_discrepancy`
FOR EACH ROW BEGIN
IF NEW.status <> 'OPEN' OR NEW.revision <> 1 OR NEW.assignee_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a discrepancy opens open and unassigned'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id AND v.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy variant mismatch'; END IF;
IF NEW.source_count_line_id IS NOT NULL AND NOT EXISTS (SELECT 1
  FROM inventory_count_line y JOIN inventory_count c ON c.id=y.count_id
  JOIN command_receipt r ON r.organization_id=NEW.organization_id AND r.command_type='INVENTORY_COUNT_RECONCILE'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.count_id'))=c.id
   AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id)
  WHERE y.id=NEW.source_count_line_id AND y.organization_id=NEW.organization_id
  AND c.status='FINISHED' AND NEW.kind='COUNT_DIFFERENCE' AND NEW.opened_at=r.recorded_at
  AND NEW.location_id=y.location_id AND NEW.item_id <=> y.item_id
  AND NEW.variant_id <=> y.variant_id AND BINARY NEW.lot <=> BINARY y.lot
  AND NEW.expiry <=> y.expiry AND NEW.quantity IS NOT NULL)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count difference is opened by its count reconciliation';
END IF;
IF NEW.source_audit_finding_id IS NOT NULL AND NOT EXISTS (SELECT 1
  FROM property_audit_finding f
  JOIN command_receipt r ON r.organization_id=f.organization_id AND r.command_type='PROPERTY_AUDIT_FINISH'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.audit_id'))=f.audit_id AND NOT EXISTS (SELECT 1 FROM property_audit_event e WHERE e.command_id=r.id)
  WHERE f.id=NEW.source_audit_finding_id AND f.organization_id=NEW.organization_id
  AND f.kind<>'FOUND_OK' AND NOT EXISTS (SELECT 1 FROM property_audit_finding z WHERE z.replaces_id=f.id) AND NEW.kind='PROPERTY_FINDING'
  AND NEW.opened_at=r.recorded_at AND NEW.location_id=f.home_location_id)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a property finding is opened by its audit finish';
END IF;
END""",
    "cya_inv_discrepancy_bu": """CREATE TRIGGER `cya_inv_discrepancy_bu` BEFORE UPDATE ON `inventory_discrepancy`
FOR EACH ROW BEGIN
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.kind <=> OLD.kind)
 OR NOT (NEW.location_id <=> OLD.location_id) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id) OR NOT (BINARY NEW.lot <=> BINARY OLD.lot)
 OR NOT (NEW.expiry <=> OLD.expiry) OR NOT (NEW.quantity <=> OLD.quantity)
 OR NOT (BINARY NEW.summary <=> BINARY OLD.summary)
 OR NOT (NEW.source_transaction_id <=> OLD.source_transaction_id)
 OR NOT (NEW.source_count_line_id <=> OLD.source_count_line_id)
 OR NOT (NEW.source_audit_finding_id <=> OLD.source_audit_finding_id)
 OR NOT (NEW.opened_at <=> OLD.opened_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy facts are fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy revision mismatch'; END IF;
END""",
    "cya_inv_disc_evt_delete": "CREATE TRIGGER `cya_inv_disc_evt_delete` BEFORE DELETE ON `inventory_discrepancy_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_disc_evt_bi": """CREATE TRIGGER `cya_inv_disc_evt_bi` BEFORE INSERT ON `inventory_discrepancy_event`
FOR EACH ROW BEGIN
IF NEW.event_type='CORRECTION_LINKED' AND EXISTS (SELECT 1 FROM inventory_discrepancy d
 WHERE d.id=NEW.discrepancy_id AND d.kind='PROPERTY_FINDING')
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a property finding discrepancy links no correction';
END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (
  (NEW.event_type='OPENED' AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d
    JOIN ledger_transaction t ON t.id=d.source_transaction_id
    WHERE d.id=NEW.discrepancy_id AND t.command_id<>NEW.command_id)
   AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d WHERE d.id=NEW.discrepancy_id
    AND d.source_count_line_id IS NOT NULL AND r.command_type<>'INVENTORY_COUNT_RECONCILE')
   AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d WHERE d.id=NEW.discrepancy_id
    AND d.source_audit_finding_id IS NOT NULL AND r.command_type<>'PROPERTY_AUDIT_FINISH')) OR
  (NEW.event_type='STATUS_CHANGED' AND r.command_type='INVENTORY_DISCREPANCY_SET_STATUS') OR
  (NEW.event_type='ASSIGNED' AND r.command_type='INVENTORY_DISCREPANCY_ASSIGN') OR
  (NEW.event_type='NOTE_ADDED' AND r.command_type='INVENTORY_DISCREPANCY_NOTE') OR
  (NEW.event_type='CORRECTION_LINKED'
   AND r.command_type IN ('INVENTORY_DISCREPANCY_LINK_CORRECTION','INVENTORY_COUNT_LINE_ADJUST'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy event receipt attribution mismatch';
END IF;
IF NEW.correction_transaction_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ledger_transaction t
 WHERE t.id=NEW.correction_transaction_id
 AND (t.corrects_id IS NOT NULL OR t.transaction_type='COUNT_ADJUSTMENT'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a linked correction corrects a transaction';
END IF;
IF EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.command_type='INVENTORY_COUNT_LINE_ADJUST')
 AND NOT (NEW.event_type='CORRECTION_LINKED' AND EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN inventory_discrepancy d ON d.id=NEW.discrepancy_id
  WHERE t.id=NEW.correction_transaction_id AND t.command_id=NEW.command_id
  AND t.count_line_id=d.source_count_line_id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count adjustment links the discrepancy of its own line';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_discrepancy_event e
 WHERE e.discrepancy_id=NEW.discrepancy_id)
 OR (NEW.sequence = 1) <> (NEW.event_type = 'OPENED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_discrepancy d WHERE d.id=NEW.discrepancy_id
 AND d.status=NEW.status AND d.assignee_id <=> NEW.assignee_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'discrepancy event state mismatch'; END IF;
END""",
    "cya_inv_disc_evt_update": "CREATE TRIGGER `cya_inv_disc_evt_update` BEFORE UPDATE ON `inventory_discrepancy_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_disposition_bd": "CREATE TRIGGER `cya_inv_disposition_bd` BEFORE DELETE ON `inventory_disposition` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'dispositions are never deleted'",
    "cya_inv_disposition_bi": """CREATE TRIGGER `cya_inv_disposition_bi`
BEFORE INSERT ON `inventory_disposition`
FOR EACH ROW BEGIN
IF NEW.status <> 'DRAFT' OR NEW.revision <> 1 OR NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition starts as a draft'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='INVENTORY_DISPOSITION_CREATE'
 AND r.actor_user_id=NEW.created_by_id AND r.recorded_at=NEW.created_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_disposition_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition starts with its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_disposition_reason r
 WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id AND r.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new disposition needs an active reason';
END IF;
IF (SELECT seed_key FROM inventory_disposition_reason r WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id) = 'RETURNED_TO_SUPPLIER' THEN IF NEW.supplier_id IS NULL OR NOT EXISTS (SELECT 1 FROM supplier s WHERE s.id=NEW.supplier_id AND s.organization_id=NEW.organization_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier return needs its supplier'; END IF; ELSEIF NEW.supplier_id IS NOT NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a supplier return names a supplier'; END IF;
END""",
    "cya_inv_disposition_bu": """CREATE TRIGGER `cya_inv_disposition_bu`
BEFORE UPDATE ON `inventory_disposition`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_DISPOSITION_UPDATE','INVENTORY_DISPOSITION_DISCARD','INVENTORY_DISPOSITION_POST')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_disposition_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition changes only by its command'; END IF;

IF OLD.status <> 'DRAFT'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded disposition never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition revision mismatch'; END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.reason_id <=> OLD.reason_id)
 OR NOT (NEW.supplier_id <=> OLD.supplier_id)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NOT (NEW.reason_id <=> OLD.reason_id) AND NOT EXISTS (
 SELECT 1 FROM inventory_disposition_reason r
 WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id AND r.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a changed disposition needs an active reason';
END IF;
IF (SELECT seed_key FROM inventory_disposition_reason r WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id) = 'RETURNED_TO_SUPPLIER' THEN IF NEW.supplier_id IS NULL OR NOT EXISTS (SELECT 1 FROM supplier s WHERE s.id=NEW.supplier_id AND s.organization_id=NEW.organization_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier return needs its supplier'; END IF; ELSEIF NEW.supplier_id IS NOT NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a supplier return names a supplier'; END IF;
IF NEW.status = 'POSTED' AND (
 NEW.posted_transaction_id IS NULL OR NEW.posted_at IS NULL
 OR NOT EXISTS (SELECT 1 FROM inventory_disposition_line x WHERE x.disposition_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_disposition_line x WHERE x.disposition_id=NEW.id
  AND (x.removed IS NULL OR x.removed <> x.base_quantity))
 OR EXISTS (SELECT 1 FROM inventory_disposition_pick k
  JOIN inventory_disposition_line x ON x.id=k.line_id
  WHERE x.disposition_id=NEW.id AND (k.removed IS NULL OR k.removed <> k.quantity))
 OR NOT EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN command_receipt c ON c.id=t.command_id
  WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
   AND t.transaction_type='DISPOSITION' AND t.recorded_at=NEW.posted_at
   AND c.command_type='INVENTORY_DISPOSITION_POST'
   AND t.line_count=(SELECT COUNT(*) FROM inventory_disposition_pick k
    JOIN inventory_disposition_line x ON x.id=k.line_id
    WHERE x.disposition_id=NEW.id))
 OR EXISTS (SELECT 1 FROM inventory_disposition_pick k
  JOIN inventory_disposition_line x ON x.id=k.line_id
  WHERE x.disposition_id=NEW.id AND NOT EXISTS (SELECT 1 FROM ledger_line g
   WHERE g.ledger_transaction_id=NEW.posted_transaction_id AND g.balance_id=k.balance_id
   AND g.base_quantity = -k.quantity))
)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted disposition records its posting';
END IF;
IF NEW.status = 'DISCARDED' AND (NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a discarded disposition has no posting';
END IF;
END""",
    "cya_inv_disposition_evt_delete": "CREATE TRIGGER `cya_inv_disposition_evt_delete` BEFORE DELETE ON `inventory_disposition_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_disposition_evt_bi": """CREATE TRIGGER `cya_inv_disposition_evt_bi` BEFORE INSERT
ON `inventory_disposition_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE j INT DEFAULT 0;
DECLARE m INT DEFAULT 0;
DECLARE l CHAR(36);
DECLARE p VARCHAR(32);
DECLARE q VARCHAR(64);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=NEW.disposition_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_DISPOSITION_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_DISPOSITION_UPDATE') OR
  (NEW.event_type='DISCARDED' AND r.command_type='INVENTORY_DISPOSITION_DISCARD') OR
  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_DISPOSITION_POST')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_disposition_event e
 WHERE e.disposition_id=NEW.disposition_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_disposition h
 JOIN inventory_disposition_reason r ON r.id=h.reason_id AND r.organization_id=h.organization_id
 LEFT JOIN supplier s ON s.id=h.supplier_id AND s.organization_id=h.organization_id
 WHERE h.id=NEW.disposition_id AND h.organization_id=NEW.organization_id
 AND h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'
  WHEN 'POSTED' THEN 'POSTED' ELSE 'DRAFT' END)
 AND IFNULL(json_length(NEW.snapshot) = 10, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.status'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.status')) = BINARY h.status, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = h.revision, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.reason_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.reason_id')) = BINARY h.reason_id, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.reason_name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.reason_name')) = BINARY r.name, FALSE)
 AND IFNULL(IF(h.supplier_id IS NULL, json_type(json_extract(NEW.snapshot,'$.supplier_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.supplier_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.supplier_id')) = BINARY h.supplier_id), FALSE)
 AND IFNULL(IF(s.name IS NULL, json_type(json_extract(NEW.snapshot,'$.supplier_name'))='NULL', json_type(json_extract(NEW.snapshot,'$.supplier_name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.supplier_name')) = BINARY s.name), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.notes'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.notes')) = BINARY h.notes, FALSE)
 AND IFNULL(IF(h.posted_transaction_id IS NULL, json_type(json_extract(NEW.snapshot,'$.posted_transaction_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.posted_transaction_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_transaction_id')) = BINARY h.posted_transaction_id), FALSE)
 AND IFNULL(IF(DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ') IS NULL, json_type(json_extract(NEW.snapshot,'$.posted_at'))='NULL', json_type(json_extract(NEW.snapshot,'$.posted_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_at')) = BINARY DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ')), FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event does not match its document';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_disposition_line x WHERE x.disposition_id=NEW.disposition_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event lines do not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 SET l = (SELECT x.id FROM inventory_disposition_line x WHERE x.disposition_id=NEW.disposition_id
  AND x.line_number = i + 1);
 IF l IS NULL OR NOT EXISTS (SELECT 1 FROM inventory_disposition_line x WHERE x.id=l
  AND IFNULL(json_length(NEW.snapshot,p) = 11, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.line_id'))) = BINARY x.id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.line_number')) = x.line_number, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.item_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.item_id'))) = BINARY x.item_id, FALSE)
  AND IFNULL(IF(x.variant_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.variant_id'))) = BINARY x.variant_id), FALSE)
  AND IFNULL(IF(x.unit_conversion_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id'))) = BINARY x.unit_conversion_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.quantity')) = x.quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.base_quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.base_quantity')) = x.base_quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.location_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.location_id'))) = BINARY x.location_id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.physical_override')))='BOOLEAN' AND (json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.physical_override')))='true') = (x.physical_override <> 0), FALSE)
  AND IFNULL(IF(x.removed IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.removed')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.removed')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.removed')) = x.removed), FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event lines do not match';
 END IF;
 SET m = (SELECT COUNT(*) FROM inventory_disposition_pick k WHERE k.line_id=l);
 IF NOT IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.picks')))='ARRAY'
  AND json_length(NEW.snapshot,CONCAT(p,'.picks')) = m, FALSE)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event picks do not match';
 END IF;
 SET j = 0;
 WHILE j < m DO
  SET q = CONCAT(p, '.picks[', j, ']');
  IF NOT EXISTS (SELECT 1 FROM inventory_disposition_pick k WHERE k.line_id=l
   AND k.pick_number = j + 1 AND IFNULL(json_length(NEW.snapshot,q) = 4, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.pick_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.pick_number')) = k.pick_number, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.balance_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(q,'.balance_id'))) = BINARY k.balance_id, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.quantity')) = k.quantity, FALSE)
   AND IFNULL(IF(k.removed IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(q,'.removed')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(q,'.removed')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.removed')) = k.removed), FALSE))
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition event picks do not match';
  END IF;
  SET j = j + 1;
 END WHILE;
 SET i = i + 1;
END WHILE;
END""",
    "cya_inv_disposition_evt_update": "CREATE TRIGGER `cya_inv_disposition_evt_update` BEFORE UPDATE ON `inventory_disposition_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_disposition_line_bd": """CREATE TRIGGER `cya_inv_disposition_line_bd`
BEFORE DELETE ON `inventory_disposition_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_DISPOSITION_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=OLD.disposition_id
 AND NOT EXISTS (SELECT 1 FROM inventory_disposition_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition lines change only by their command'; END IF;

IF NOT EXISTS (SELECT 1 FROM inventory_disposition w JOIN inventory_disposition_line x ON x.disposition_id=w.id WHERE x.id=OLD.id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition lines change only in a draft';
END IF;
END""",
    "cya_inv_disposition_line_bi": """CREATE TRIGGER `cya_inv_disposition_line_bi`
BEFORE INSERT ON `inventory_disposition_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_DISPOSITION_CREATE','INVENTORY_DISPOSITION_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=NEW.disposition_id
 AND NOT EXISTS (SELECT 1 FROM inventory_disposition_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition lines change only by their command'; END IF;

IF NOT EXISTS (SELECT 1 FROM inventory_disposition w WHERE w.id=NEW.disposition_id
 AND w.organization_id=NEW.organization_id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition lines change only in a draft';
END IF;
IF NEW.removed IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition line posts only with its draft';
END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition line unit is not of its target';
END IF;
END""",
    "cya_inv_disposition_line_bu": """CREATE TRIGGER `cya_inv_disposition_line_bu`
BEFORE UPDATE ON `inventory_disposition_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_DISPOSITION_POST')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=OLD.disposition_id
 AND NOT EXISTS (SELECT 1 FROM inventory_disposition_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition lines change only by their command'; END IF;

IF NOT EXISTS (SELECT 1 FROM inventory_disposition w JOIN inventory_disposition_line x ON x.disposition_id=w.id WHERE x.id=OLD.id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition lines change only in a draft';
END IF;
IF OLD.removed IS NOT NULL OR NEW.removed IS NULL
 OR NOT (NEW.disposition_id <=> OLD.disposition_id)
 OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.line_number <=> OLD.line_number) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (NEW.unit_conversion_id <=> OLD.unit_conversion_id)
 OR NOT (NEW.quantity <=> OLD.quantity) OR NOT (NEW.base_quantity <=> OLD.base_quantity)
 OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (NEW.physical_override <=> OLD.physical_override)
 OR NEW.removed <> NEW.base_quantity
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition line changes only by posting';
END IF;
IF EXISTS (SELECT 1 FROM inventory_disposition_pick k
 WHERE k.line_id=NEW.id AND k.removed IS NULL)
 OR NEW.removed <> (SELECT COALESCE(SUM(k.removed),0) FROM inventory_disposition_pick k
  WHERE k.line_id=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition line removes what its picks did';
END IF;
END""",
    "cya_inv_disposition_pick_bd": """CREATE TRIGGER `cya_inv_disposition_pick_bd`
BEFORE DELETE ON `inventory_disposition_pick`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_DISPOSITION_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=(SELECT x.disposition_id FROM inventory_disposition_line x WHERE x.id=OLD.line_id)
 AND NOT EXISTS (SELECT 1 FROM inventory_disposition_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition picks change only by their command'; END IF;

IF NOT EXISTS (SELECT 1 FROM inventory_disposition w JOIN inventory_disposition_line x ON x.disposition_id=w.id WHERE x.id=OLD.line_id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition picks change only in a draft';
END IF;
END""",
    "cya_inv_disposition_pick_bi": """CREATE TRIGGER `cya_inv_disposition_pick_bi`
BEFORE INSERT ON `inventory_disposition_pick`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_DISPOSITION_CREATE','INVENTORY_DISPOSITION_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=(SELECT x.disposition_id FROM inventory_disposition_line x WHERE x.id=NEW.line_id)
 AND NOT EXISTS (SELECT 1 FROM inventory_disposition_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition picks change only by their command'; END IF;

IF NOT EXISTS (SELECT 1 FROM inventory_disposition w JOIN inventory_disposition_line x ON x.disposition_id=w.id WHERE x.id=NEW.line_id AND w.status='DRAFT' AND x.removed IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition picks change only in a draft';
END IF;
IF NEW.removed IS NOT NULL OR NOT EXISTS (SELECT 1 FROM inventory_disposition_line x
 JOIN stock_balance b ON b.id=NEW.balance_id
 WHERE x.id=NEW.line_id AND b.organization_id=x.organization_id AND b.item_id=x.item_id
 AND b.variant_id <=> x.variant_id AND b.location_id=x.location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a pick is a group of its line'; END IF;
IF EXISTS (SELECT 1 FROM inventory_disposition_pick k
 JOIN inventory_disposition_line x ON x.id=k.line_id
 WHERE x.disposition_id=(SELECT x.disposition_id FROM inventory_disposition_line x WHERE x.id=NEW.line_id)
 AND k.balance_id=NEW.balance_id AND k.id <> NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a stock group appears once in a disposition';
END IF;
END""",
    "cya_inv_disposition_pick_bu": """CREATE TRIGGER `cya_inv_disposition_pick_bu`
BEFORE UPDATE ON `inventory_disposition_pick`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_DISPOSITION_POST')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.disposition_id'))=(SELECT x.disposition_id FROM inventory_disposition_line x WHERE x.id=OLD.line_id)
 AND NOT EXISTS (SELECT 1 FROM inventory_disposition_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition picks change only by their command'; END IF;

IF NOT EXISTS (SELECT 1 FROM inventory_disposition w JOIN inventory_disposition_line x ON x.disposition_id=w.id WHERE x.id=OLD.line_id AND w.status='DRAFT')
 OR OLD.removed IS NOT NULL OR NEW.removed IS NULL
 OR NOT (NEW.line_id <=> OLD.line_id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.pick_number <=> OLD.pick_number) OR NOT (NEW.balance_id <=> OLD.balance_id)
 OR NOT (NEW.quantity <=> OLD.quantity) OR NEW.removed <> NEW.quantity
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a disposition pick changes only by posting';
END IF;
END""",
    "cya_inv_disposition_reason_bd": "CREATE TRIGGER `cya_inv_disposition_reason_bd` BEFORE DELETE ON `inventory_disposition_reason` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reasons are never deleted'",
    "cya_inv_disposition_reason_bi": """CREATE TRIGGER `cya_inv_disposition_reason_bi`
BEFORE INSERT ON `inventory_disposition_reason`
FOR EACH ROW BEGIN
IF NEW.seed_key IS NULL THEN
 IF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT EXISTS (
  SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
   AND r.command_type='INVENTORY_DISPOSITION_REASON_CREATE'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.reason_id'))=NEW.id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new disposition reason needs its command';
 END IF;
ELSEIF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT ((BINARY NEW.seed_key = BINARY 'EXPIRED' AND BINARY NEW.name = BINARY 'Expired' AND BINARY NEW.name_key = BINARY 'expired' AND NEW.sort_order = 10) OR (BINARY NEW.seed_key = BINARY 'DAMAGED' AND BINARY NEW.name = BINARY 'Damaged' AND BINARY NEW.name_key = BINARY 'damaged' AND NEW.sort_order = 20) OR (BINARY NEW.seed_key = BINARY 'DISCARDED' AND BINARY NEW.name = BINARY 'Discarded' AND BINARY NEW.name_key = BINARY 'discarded' AND NEW.sort_order = 30) OR (BINARY NEW.seed_key = BINARY 'RETURNED_TO_SUPPLIER' AND BINARY NEW.name = BINARY 'Returned to supplier' AND BINARY NEW.name_key = BINARY 'returned to supplier' AND NEW.sort_order = 40))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a seeded disposition reason must be its default';
END IF;
END""",
    "cya_inv_disposition_reason_bu": """CREATE TRIGGER `cya_inv_disposition_reason_bu`
BEFORE UPDATE ON `inventory_disposition_reason`
FOR EACH ROW BEGIN
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (BINARY NEW.seed_key <=> BINARY OLD.seed_key)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason identity is fixed'; END IF;
IF NOT (BINARY NEW.name <=> BINARY OLD.name)
 OR NOT (BINARY NEW.name_key <=> BINARY OLD.name_key)
 OR NOT (NEW.sort_order <=> OLD.sort_order) OR NOT (NEW.active <=> OLD.active)
 OR NOT (NEW.revision <=> OLD.revision) THEN
 IF NOT (NEW.revision <=> OLD.revision + 1) OR NOT EXISTS (
  SELECT 1 FROM inventory_disposition_reason_event e
  WHERE e.reason_id=NEW.id AND e.organization_id=NEW.organization_id
   AND e.sequence=(SELECT MAX(m.sequence) FROM inventory_disposition_reason_event m
    WHERE m.reason_id=NEW.id)
   AND IFNULL(json_length(e.snapshot) = 6, FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.name')) = BINARY NEW.name, FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.name_key')) = BINARY NEW.name_key, FALSE)
   AND IFNULL(IF(NEW.seed_key IS NULL, json_type(json_extract(e.snapshot,'$.seed_key'))='NULL', json_type(json_extract(e.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.seed_key')) = BINARY NEW.seed_key), FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.sort_order'))='INTEGER' AND json_extract(e.snapshot,'$.sort_order') = NEW.sort_order, FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(e.snapshot,'$.active')) = BINARY IF(NEW.active,'true','false'), FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = NEW.revision, FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason change needs its event';
 END IF;
END IF;
END""",
    "cya_inv_disposition_reason_evt_delete": "CREATE TRIGGER `cya_inv_disposition_reason_evt_delete` BEFORE DELETE ON `inventory_disposition_reason_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_disposition_reason_evt_bi": """CREATE TRIGGER `cya_inv_disposition_reason_evt_bi`
BEFORE INSERT ON `inventory_disposition_reason_event`
FOR EACH ROW BEGIN
DECLARE live_revision INT UNSIGNED DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.reason_id'))=NEW.reason_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_DISPOSITION_REASON_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_DISPOSITION_REASON_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED')
   AND r.command_type='INVENTORY_DISPOSITION_REASON_SET_ACTIVE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1
 FROM inventory_disposition_reason_event e WHERE e.reason_id=NEW.reason_id)
 OR (NEW.sequence = 1 AND NEW.event_type <> 'CREATED'
  AND (SELECT seed_key FROM inventory_disposition_reason r
   WHERE r.id=NEW.reason_id) IS NULL)
 OR (NEW.sequence > 1 AND NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason event sequence mismatch';
END IF;
SELECT r.revision INTO live_revision FROM inventory_disposition_reason r
 WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id;
IF EXISTS (SELECT 1 FROM inventory_disposition_reason_event e
 WHERE e.reason_id=NEW.reason_id AND e.sequence=NEW.sequence-1
 AND NOT IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = live_revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason has an event it never took';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_disposition_reason r
 WHERE r.id=NEW.reason_id AND r.organization_id=NEW.organization_id AND (CASE NEW.event_type
 WHEN 'CREATED' THEN IFNULL(json_length(NEW.snapshot) = 6, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY r.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name_key')) = BINARY r.name_key, FALSE) AND IFNULL(IF(r.seed_key IS NULL, json_type(json_extract(NEW.snapshot,'$.seed_key'))='NULL', json_type(json_extract(NEW.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.seed_key')) = BINARY r.seed_key), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = r.sort_order, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(r.active,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = r.revision, FALSE)
 WHEN 'UPDATED' THEN IFNULL(json_length(NEW.snapshot) = 6, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING', FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING', FALSE) AND IFNULL(IF(r.seed_key IS NULL, json_type(json_extract(NEW.snapshot,'$.seed_key'))='NULL', json_type(json_extract(NEW.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.seed_key')) = BINARY r.seed_key), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER', FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(r.active,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = r.revision + 1, FALSE)
 WHEN 'DEACTIVATED' THEN IFNULL(json_length(NEW.snapshot) = 6, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY r.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name_key')) = BINARY r.name_key, FALSE) AND IFNULL(IF(r.seed_key IS NULL, json_type(json_extract(NEW.snapshot,'$.seed_key'))='NULL', json_type(json_extract(NEW.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.seed_key')) = BINARY r.seed_key), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = r.sort_order, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(FALSE,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = r.revision + 1, FALSE)
 WHEN 'REACTIVATED' THEN IFNULL(json_length(NEW.snapshot) = 6, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY r.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name_key')) = BINARY r.name_key, FALSE) AND IFNULL(IF(r.seed_key IS NULL, json_type(json_extract(NEW.snapshot,'$.seed_key'))='NULL', json_type(json_extract(NEW.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.seed_key')) = BINARY r.seed_key), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = r.sort_order, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(TRUE,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = r.revision + 1, FALSE)
 ELSE FALSE END))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'disposition reason event does not match its row';
END IF;
END""",
    "cya_inv_disposition_reason_evt_update": "CREATE TRIGGER `cya_inv_disposition_reason_evt_update` BEFORE UPDATE ON `inventory_disposition_reason_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inventory_grant_bd": "CREATE TRIGGER `cya_inventory_grant_bd` BEFORE DELETE ON `inventory_grant` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inventory_grant_bi": "CREATE TRIGGER `cya_inventory_grant_bi` BEFORE INSERT ON `inventory_grant` FOR EACH ROW BEGIN DECLARE expected_revision INT; SELECT COALESCE(MAX(g.revision),0)+1 INTO expected_revision FROM inventory_grant g WHERE g.organization_id=NEW.organization_id AND g.built_in_role <=> NEW.built_in_role AND g.custom_role_id <=> NEW.custom_role_id AND g.location_id <=> NEW.location_id AND BINARY g.permission=BINARY NEW.permission; IF NEW.revision <> expected_revision THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'inventory grant revision mismatch'; END IF; IF NEW.revision=1 AND NEW.prior_grant_id IS NOT NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'first inventory grant revision has no prior'; END IF; IF NEW.revision>1 AND NOT EXISTS (SELECT 1 FROM inventory_grant p WHERE p.id=NEW.prior_grant_id AND p.organization_id=NEW.organization_id AND p.built_in_role <=> NEW.built_in_role AND p.custom_role_id <=> NEW.custom_role_id AND p.location_id <=> NEW.location_id AND BINARY p.permission=BINARY NEW.permission AND p.revision=NEW.revision-1) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'inventory grant prior revision mismatch'; END IF; IF NEW.custom_role_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM custom_role c WHERE c.id=NEW.custom_role_id AND c.organization_id=NEW.organization_id AND c.active=1) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'inactive custom role cannot receive grants'; END IF; IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at AND ((NEW.actor_user_id IS NOT NULL AND r.actor_user_id=NEW.actor_user_id AND r.service_identity IS NULL AND r.command_type='INVENTORY_GRANT_SET') OR (NEW.actor_user_id IS NULL AND r.actor_user_id IS NULL AND r.service_identity='inventory.access.bootstrap' AND r.command_type='INVENTORY_ACCESS_BOOTSTRAP'))) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'inventory grant receipt attribution mismatch'; END IF; END",
    "cya_inventory_grant_bu": "CREATE TRIGGER `cya_inventory_grant_bu` BEFORE UPDATE ON `inventory_grant` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_import_record_delete": "CREATE TRIGGER `cya_inv_import_record_delete` BEFORE DELETE ON `inventory_import_record` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_import_record_bi": """CREATE TRIGGER `cya_inv_import_record_bi`
BEFORE INSERT ON `inventory_import_record`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'
 AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an import record belongs to its import command';
END IF;
END""",
    "cya_inv_import_record_update": "CREATE TRIGGER `cya_inv_import_record_update` BEFORE UPDATE ON `inventory_import_record` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_receipt_bd": "CREATE TRIGGER `cya_inv_receipt_bd` BEFORE DELETE ON `inventory_receipt` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipts are never deleted'",
    "cya_inv_receipt_bi": """CREATE TRIGGER `cya_inv_receipt_bi` BEFORE INSERT ON `inventory_receipt`
FOR EACH ROW BEGIN
DECLARE type_active BOOL DEFAULT NULL;
IF NEW.status <> 'DRAFT' OR NEW.revision <> 1 OR NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a receipt starts as a draft'; END IF;
SELECT t.active INTO type_active FROM receipt_type t
 WHERE t.id=NEW.receipt_type_id AND t.organization_id=NEW.organization_id LOCK IN SHARE MODE;
IF type_active IS NULL OR NOT type_active
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new receipt needs an active receipt type';
END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_RECEIPT_CREATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.receipt_id'))=NEW.id
 AND r.actor_user_id=NEW.created_by_id AND r.recorded_at=NEW.created_at
 AND NOT EXISTS (SELECT 1 FROM inventory_receipt_event e WHERE e.command_id=r.id))
AND NOT (EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.created_by_id AND r.recorded_at=NEW.created_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.receipt_ids'), JSON_QUOTE(NEW.id)) AND NOT EXISTS (SELECT 1 FROM inventory_receipt_event e WHERE e.command_id=r.id AND e.receipt_id=NEW.id) AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new receipt needs its create command'; END IF;
END""",
    "cya_inv_receipt_bu": """CREATE TRIGGER `cya_inv_receipt_bu` BEFORE UPDATE ON `inventory_receipt`
FOR EACH ROW BEGIN
DECLARE type_active BOOL DEFAULT NULL;
IF OLD.status <> 'DRAFT'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded receipt never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt revision mismatch'; END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.source_type <=> OLD.source_type)
 OR NOT (NEW.supplier_id <=> OLD.supplier_id)
 OR NOT (BINARY NEW.source_text <=> BINARY OLD.source_text)
 OR NOT (NEW.receipt_type_id <=> OLD.receipt_type_id) OR NOT (NEW.received_on <=> OLD.received_on)
 OR NOT (BINARY NEW.reference <=> BINARY OLD.reference)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes) OR NOT (NEW.receiver_id <=> OLD.receiver_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NEW.status = 'POSTED' AND (NOT EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN command_receipt c ON c.id=t.command_id
  WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
  AND t.transaction_type='RECEIPT' AND t.recorded_at=NEW.posted_at
  AND (c.command_type='INVENTORY_RECEIPT_POST' OR (c.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(c.response_body,'$.receipt_ids'), JSON_QUOTE(NEW.id)) AND JSON_UNQUOTE(JSON_EXTRACT(c.response_body, CONCAT('$.receipt_transactions."', NEW.id, '"'))) = NEW.posted_transaction_id AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=c.id)))
  AND t.line_count=(SELECT COUNT(*) FROM inventory_receipt_line x WHERE x.receipt_id=NEW.id))
 OR EXISTS (SELECT 1 FROM inventory_receipt_line x WHERE x.receipt_id=NEW.id
  AND NOT EXISTS (SELECT 1 FROM ledger_line l JOIN cost_layer k ON k.ledger_line_id=l.id
   WHERE l.ledger_transaction_id=NEW.posted_transaction_id AND l.line_number=x.line_number
   AND l.item_id=x.item_id AND l.variant_id <=> x.variant_id AND l.location_id=x.location_id
   AND BINARY l.lot = BINARY x.lot AND l.expiry <=> x.expiry AND l.quantity=x.quantity
   AND l.unit_conversion_id <=> x.unit_conversion_id
   AND k.entered_unit_cost <=> x.unit_cost)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted receipt names its own transaction';
END IF;
IF NOT (NEW.receipt_type_id <=> OLD.receipt_type_id) THEN
 SELECT t.active INTO type_active FROM receipt_type t
  WHERE t.id=NEW.receipt_type_id AND t.organization_id=NEW.organization_id LOCK IN SHARE MODE;
 IF type_active IS NULL OR NOT type_active
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a changed receipt type must be active';
 END IF;
END IF;
END""",
    "cya_inv_receipt_evt_delete": "CREATE TRIGGER `cya_inv_receipt_evt_delete` BEFORE DELETE ON `inventory_receipt_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_receipt_evt_bi": """CREATE TRIGGER `cya_inv_receipt_evt_bi` BEFORE INSERT ON `inventory_receipt_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE p VARCHAR(32);
DECLARE j INT DEFAULT 0;
DECLARE m INT DEFAULT 0;
DECLARE q VARCHAR(32);
DECLARE prev LONGTEXT DEFAULT NULL;
DECLARE carried BOOL DEFAULT FALSE;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.receipt_id'))=NEW.receipt_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_RECEIPT_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_RECEIPT_UPDATE') OR
  (NEW.event_type='DISCARDED' AND r.command_type='INVENTORY_RECEIPT_DISCARD') OR
  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_RECEIPT_POST')))
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.receipt_ids'), JSON_QUOTE(NEW.receipt_id)) AND NEW.event_type IN ('CREATED','POSTED') AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_receipt_event e
 WHERE e.receipt_id=NEW.receipt_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_receipt h WHERE h.id=NEW.receipt_id
 AND h.organization_id=NEW.organization_id
 AND h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'
  WHEN 'POSTED' THEN 'POSTED' ELSE 'DRAFT' END)
 AND IFNULL(json_length(NEW.snapshot) = 13, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.status'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.status')) = BINARY h.status, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = h.revision, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.source_type'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.source_type')) = BINARY h.source_type, FALSE)
 AND IFNULL(IF(h.supplier_id IS NULL, json_type(json_extract(NEW.snapshot,'$.supplier_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.supplier_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.supplier_id')) = BINARY h.supplier_id), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.source_text'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.source_text')) = BINARY h.source_text, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.receipt_type'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.receipt_type')) = BINARY h.receipt_type_id, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.received_on'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.received_on')) = BINARY DATE_FORMAT(h.received_on,'%Y-%m-%d'), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.reference'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.reference')) = BINARY h.reference, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.notes'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.notes')) = BINARY h.notes, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.receiver_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.receiver_id')) = BINARY h.receiver_id, FALSE)
 AND IFNULL(IF(h.posted_transaction_id IS NULL, json_type(json_extract(NEW.snapshot,'$.posted_transaction_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.posted_transaction_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_transaction_id')) = BINARY h.posted_transaction_id), FALSE)
 AND IFNULL(IF(DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ') IS NULL, json_type(json_extract(NEW.snapshot,'$.posted_at'))='NULL', json_type(json_extract(NEW.snapshot,'$.posted_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_at')) = BINARY DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ')), FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event does not match its receipt';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_receipt_line x WHERE x.receipt_id=NEW.receipt_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event lines do not match its receipt';
END IF;
SET prev = (SELECT e.snapshot FROM inventory_receipt_event e
 WHERE e.receipt_id=NEW.receipt_id AND e.sequence=NEW.sequence-1);
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 IF NOT EXISTS (SELECT 1 FROM inventory_receipt_line x WHERE x.receipt_id=NEW.receipt_id
  AND x.line_number = i + 1 AND IFNULL(json_length(NEW.snapshot,p) = 12, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.line_id'))) = BINARY x.id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.line_number')) = x.line_number, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.item_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.item_id'))) = BINARY x.item_id, FALSE)
  AND IFNULL(IF(x.variant_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.variant_id'))) = BINARY x.variant_id), FALSE)
  AND IFNULL(IF(x.unit_conversion_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id'))) = BINARY x.unit_conversion_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.quantity')) = x.quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.location_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.location_id'))) = BINARY x.location_id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.lot')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.lot'))) = BINARY x.lot, FALSE)
  AND IFNULL(IF(DATE_FORMAT(x.expiry,'%Y-%m-%d') IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.expiry')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.expiry')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.expiry'))) = BINARY DATE_FORMAT(x.expiry,'%Y-%m-%d')), FALSE)
  AND IFNULL(IF(x.unit_cost IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_cost')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_cost')))='STRING' AND json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.unit_cost'))) REGEXP '^[0-9]{1,10}[.][0-9]{1,4}$' AND CAST(json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.unit_cost'))) AS DECIMAL(20,4)) = x.unit_cost), FALSE)
  AND IFNULL(IF(x.cost_author_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.cost_author')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.cost_author')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.cost_author'))) = BINARY x.cost_author_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.cost_stale')))='BOOLEAN' AND json_extract(NEW.snapshot,CONCAT(p,'.cost_stale')) = IF(x.cost_stale,'true','false'), FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt event lines do not match its receipt';
 END IF;
 IF json_type(json_extract(NEW.snapshot,CONCAT(p,'.cost_author')))='STRING' AND json_extract(NEW.snapshot,CONCAT(p,'.cost_stale'))='false'
  AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.cost_author'))) <> BINARY NEW.actor_user_id THEN
  SET carried = FALSE;
  SET j = 0;
  SET m = IFNULL(json_length(prev,'$.lines'), 0);
  WHILE j < m AND NOT carried DO
   SET q = CONCAT('$.lines[', j, ']');
   IF IFNULL(BINARY json_extract(prev,CONCAT(q,'.item_id')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.item_id'))
    AND BINARY json_extract(prev,CONCAT(q,'.variant_id')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.variant_id'))
    AND BINARY json_extract(prev,CONCAT(q,'.unit_conversion_id')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id'))
    AND BINARY json_extract(prev,CONCAT(q,'.quantity')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.quantity'))
    AND BINARY json_extract(prev,CONCAT(q,'.location_id')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.location_id'))
    AND BINARY json_extract(prev,CONCAT(q,'.lot')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.lot'))
    AND BINARY json_extract(prev,CONCAT(q,'.expiry')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.expiry'))
    AND BINARY json_extract(prev,CONCAT(q,'.unit_cost')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.unit_cost'))
    AND BINARY json_extract(prev,CONCAT(q,'.cost_author')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.cost_author'))
    AND BINARY json_extract(prev,CONCAT(q,'.cost_stale')) = BINARY json_extract(NEW.snapshot,CONCAT(p,'.cost_stale')), FALSE) THEN SET carried = TRUE; END IF;
   SET j = j + 1;
  END WHILE;
  IF NOT carried
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line cost author does not match its cost';
  END IF;
 END IF;
 SET i = i + 1;
END WHILE;
END""",
    "cya_inv_receipt_evt_update": "CREATE TRIGGER `cya_inv_receipt_evt_update` BEFORE UPDATE ON `inventory_receipt_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_receipt_line_bd": """CREATE TRIGGER `cya_inv_receipt_line_bd` BEFORE DELETE ON `inventory_receipt_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM inventory_receipt r WHERE r.id=OLD.receipt_id
 AND r.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt lines change only in a draft'; END IF;
END""",
    "cya_inv_receipt_line_bi": """CREATE TRIGGER `cya_inv_receipt_line_bi` BEFORE INSERT ON `inventory_receipt_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM inventory_receipt r WHERE r.id=NEW.receipt_id
 AND r.organization_id=NEW.organization_id AND r.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt lines change only in a draft'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line unit is not of its target';
END IF;
END""",
    "cya_inv_receipt_line_bu": """CREATE TRIGGER `cya_inv_receipt_line_bu` BEFORE UPDATE ON `inventory_receipt_line`
FOR EACH ROW BEGIN
IF NOT (NEW.receipt_id <=> OLD.receipt_id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT EXISTS (SELECT 1 FROM inventory_receipt r WHERE r.id=OLD.receipt_id
  AND r.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt lines change only in a draft'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt line unit is not of its target';
END IF;
IF NOT (NEW.cost_author_id <=> OLD.cost_author_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a receipt line cost author is set only with its cost';
END IF;
IF OLD.cost_stale AND NOT NEW.cost_stale AND NEW.unit_cost IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a stale receipt line cost is cleared only by giving it again';
END IF;
IF NEW.unit_cost IS NOT NULL AND (NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (NEW.unit_conversion_id <=> OLD.unit_conversion_id)
 OR NOT (NEW.quantity <=> OLD.quantity) OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (BINARY NEW.lot <=> BINARY OLD.lot) OR NOT (NEW.expiry <=> OLD.expiry)
 OR NOT (NEW.unit_cost <=> OLD.unit_cost))
THEN SET NEW.cost_stale = TRUE; END IF;
END""",
    "cya_inv_return_delete": "CREATE TRIGGER `cya_inv_return_delete` BEFORE DELETE ON `inventory_return` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_return_bi": """CREATE TRIGGER `cya_inv_return_bi` BEFORE INSERT ON `inventory_return`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_RETURN_POST')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.return_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_return_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return is written by its command'; END IF;
IF NOT EXISTS (SELECT 1 FROM ledger_transaction t JOIN command_receipt c ON c.id=t.command_id
 WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
 AND t.transaction_type='RETURN' AND t.recorded_at=NEW.posted_at
 AND t.actor_user_id=NEW.posted_by_id AND c.command_type='INVENTORY_RETURN_POST'
 AND JSON_UNQUOTE(JSON_EXTRACT(c.response_body,'$.return_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return records its RETURN transaction';
END IF;
IF NEW.withdrawal_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal w
 WHERE w.id=NEW.withdrawal_id AND w.organization_id=NEW.organization_id AND w.status='POSTED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return links a posted withdrawal'; END IF;
END""",
    "cya_inv_return_update": "CREATE TRIGGER `cya_inv_return_update` BEFORE UPDATE ON `inventory_return` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_return_evt_delete": "CREATE TRIGGER `cya_inv_return_evt_delete` BEFORE DELETE ON `inventory_return_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_return_evt_bi": """CREATE TRIGGER `cya_inv_return_evt_bi` BEFORE INSERT ON `inventory_return_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE p VARCHAR(32);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.return_id'))=NEW.inventory_return_id
 AND NEW.event_type='POSTED' AND r.command_type='INVENTORY_RETURN_POST')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event attribution mismatch';
END IF;
IF NEW.sequence <> 1 OR EXISTS (SELECT 1 FROM inventory_return_event e
 WHERE e.inventory_return_id=NEW.inventory_return_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_return h WHERE h.id=NEW.inventory_return_id
 AND h.organization_id=NEW.organization_id AND h.posted_at=NEW.recorded_at
 AND h.posted_by_id=NEW.actor_user_id
 AND IFNULL(json_length(NEW.snapshot) = 10, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.source'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.source')) = BINARY h.source, FALSE)
 AND IFNULL(IF(h.custom_destination_id IS NULL, json_type(json_extract(NEW.snapshot,'$.custom_destination_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.custom_destination_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.custom_destination_id')) = BINARY h.custom_destination_id), FALSE)
 AND IFNULL(IF(h.vehicle_id IS NULL, json_type(json_extract(NEW.snapshot,'$.vehicle_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.vehicle_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.vehicle_id')) = BINARY h.vehicle_id), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.source_text'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.source_text')) = BINARY h.source_text, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.notes'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.notes')) = BINARY h.notes, FALSE)
 AND IFNULL(IF(h.withdrawal_id IS NULL, json_type(json_extract(NEW.snapshot,'$.withdrawal_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.withdrawal_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.withdrawal_id')) = BINARY h.withdrawal_id), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.posted_transaction_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_transaction_id')) = BINARY h.posted_transaction_id, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.posted_by_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_by_id')) = BINARY h.posted_by_id, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.posted_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_at')) = BINARY DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ'), FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event does not match its return';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_return_line x
 WHERE x.inventory_return_id=NEW.inventory_return_id);
IF n = 0 OR n <> (SELECT t.line_count FROM inventory_return h
  JOIN ledger_transaction t ON t.id=h.posted_transaction_id WHERE h.id=NEW.inventory_return_id)
 OR NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event lines do not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 IF NOT EXISTS (SELECT 1 FROM inventory_return_line x
  WHERE x.inventory_return_id=NEW.inventory_return_id AND x.line_number = i + 1
  AND IFNULL(json_length(NEW.snapshot,p) = 14, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.line_id'))) = BINARY x.id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.line_number')) = x.line_number, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.item_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.item_id'))) = BINARY x.item_id, FALSE)
  AND IFNULL(IF(x.variant_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.variant_id'))) = BINARY x.variant_id), FALSE)
  AND IFNULL(IF(x.unit_conversion_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id'))) = BINARY x.unit_conversion_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.quantity')) = x.quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.base_quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.base_quantity')) = x.base_quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.location_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.location_id'))) = BINARY x.location_id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.lot')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.lot'))) = BINARY x.lot, FALSE)
  AND IFNULL(IF(DATE_FORMAT(x.expiry,'%Y-%m-%d') IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.expiry')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.expiry')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.expiry'))) = BINARY DATE_FORMAT(x.expiry,'%Y-%m-%d')), FALSE)
  AND IFNULL(IF(x.withdrawal_line_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.withdrawal_line_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.withdrawal_line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.withdrawal_line_id'))) = BINARY x.withdrawal_line_id), FALSE)
  AND IFNULL(IF(x.withdrawal_pick_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.withdrawal_pick_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.withdrawal_pick_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.withdrawal_pick_id'))) = BINARY x.withdrawal_pick_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.ledger_line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.ledger_line_id'))) = BINARY x.ledger_line_id, FALSE)
  AND IFNULL(IF(x.transfer_shortfall_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.transfer_shortfall_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.transfer_shortfall_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.transfer_shortfall_id'))) = BINARY x.transfer_shortfall_id), FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return event lines do not match';
 END IF;
 SET i = i + 1;
END WHILE;
END""",
    "cya_inv_return_evt_update": "CREATE TRIGGER `cya_inv_return_evt_update` BEFORE UPDATE ON `inventory_return_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_return_line_delete": "CREATE TRIGGER `cya_inv_return_line_delete` BEFORE DELETE ON `inventory_return_line` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_return_line_bi": """CREATE TRIGGER `cya_inv_return_line_bi` BEFORE INSERT ON `inventory_return_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_RETURN_POST')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.return_id'))=NEW.inventory_return_id
 AND NOT EXISTS (SELECT 1 FROM inventory_return_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return lines are written by their command'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return line unit is not of its target';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_return h
 JOIN ledger_line g ON g.ledger_transaction_id=h.posted_transaction_id
 WHERE h.id=NEW.inventory_return_id AND h.organization_id=NEW.organization_id
 AND g.id=NEW.ledger_line_id AND g.organization_id=NEW.organization_id
 AND g.line_number=NEW.line_number AND g.item_id=NEW.item_id
 AND g.variant_id <=> NEW.variant_id AND g.location_id=NEW.location_id
 AND BINARY g.lot = BINARY NEW.lot AND g.expiry <=> NEW.expiry
 AND g.base_quantity=NEW.base_quantity AND g.quantity=NEW.quantity
 AND g.unit_conversion_id <=> NEW.unit_conversion_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return line is its posted ledger line';
END IF;
IF (NEW.withdrawal_line_id IS NULL) <> ((SELECT h.withdrawal_id FROM inventory_return h
  WHERE h.id=NEW.inventory_return_id) IS NULL)
 OR (NEW.withdrawal_line_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x
  JOIN inventory_return h ON h.withdrawal_id=x.withdrawal_id
  WHERE x.id=NEW.withdrawal_line_id AND h.id=NEW.inventory_return_id
  AND x.organization_id=NEW.organization_id AND x.item_id=NEW.item_id
  AND x.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return line links a line of its withdrawal';
END IF;
IF NEW.withdrawal_pick_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_pick k
 JOIN stock_balance b ON b.id=k.balance_id
 WHERE k.id=NEW.withdrawal_pick_id AND k.line_id=NEW.withdrawal_line_id AND COALESCE(k.removed,0) > 0
 AND BINARY b.lot = BINARY NEW.lot AND b.expiry <=> NEW.expiry
 AND NEW.base_quantity + (SELECT COALESCE(SUM(y.base_quantity),0) FROM inventory_return_line y
  WHERE y.withdrawal_pick_id=NEW.withdrawal_pick_id) <= COALESCE(k.removed,0))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return of a pick is its stock, at most what it removed';
END IF;
IF NEW.withdrawal_line_id IS NOT NULL AND NEW.withdrawal_pick_id IS NULL
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.id=NEW.withdrawal_line_id
 AND NEW.base_quantity + (SELECT COALESCE(SUM(y.base_quantity),0) FROM inventory_return_line y
  WHERE y.withdrawal_line_id=NEW.withdrawal_line_id AND y.withdrawal_pick_id IS NULL)
  <= COALESCE(x.overdrawn,0))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a return of an overdraw is at most what was overdrawn';
END IF;
IF NEW.transfer_shortfall_id IS NOT NULL THEN
 SELECT f.id INTO @cya_return_shortfall FROM inventory_transfer_shortfall f
  WHERE f.id=NEW.transfer_shortfall_id FOR UPDATE;
END IF;
IF NEW.transfer_shortfall_id IS NOT NULL AND (
 (SELECT h.withdrawal_id FROM inventory_return h WHERE h.id=NEW.inventory_return_id) IS NOT NULL
 OR NOT EXISTS (SELECT 1 FROM inventory_transfer_shortfall f
  JOIN ledger_line g ON g.id=f.ledger_line_id
  WHERE f.id=NEW.transfer_shortfall_id AND f.organization_id=NEW.organization_id
  AND g.item_id=NEW.item_id AND g.variant_id <=> NEW.variant_id
  AND BINARY g.lot = BINARY NEW.lot AND g.expiry <=> NEW.expiry
  AND NEW.base_quantity + (SELECT COALESCE(SUM(y.base_quantity),0) FROM inventory_return_line y
   WHERE y.transfer_shortfall_id=f.id) <= f.quantity))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a return of a shortfall is its stock, at most what never arrived';
END IF;
END""",
    "cya_inv_return_line_update": "CREATE TRIGGER `cya_inv_return_line_update` BEFORE UPDATE ON `inventory_return_line` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_transfer_bd": "CREATE TRIGGER `cya_inv_transfer_bd` BEFORE DELETE ON `inventory_transfer` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfers are never deleted'",
    "cya_inv_transfer_bi": """CREATE TRIGGER `cya_inv_transfer_bi` BEFORE INSERT ON `inventory_transfer`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='INVENTORY_TRANSFER_CREATE'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new transfer needs its create command';
END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='INVENTORY_TRANSFER_CREATE'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.id
 AND r.actor_user_id <=> NEW.created_by_id AND r.recorded_at <=> NEW.created_at)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer is created by its command actor at its time';
END IF;
IF NEW.status <> 'DRAFT' OR NEW.revision <> 1 OR NEW.posted_transaction_id IS NOT NULL
 OR NEW.posted_at IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a transfer starts as a draft'; END IF;
END""",
    "cya_inv_transfer_bu": """CREATE TRIGGER `cya_inv_transfer_bu` BEFORE UPDATE ON `inventory_transfer`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id) AND (
 (r.command_type='INVENTORY_TRANSFER_UPDATE' AND OLD.status='DRAFT' AND NEW.status='DRAFT')
 OR  (r.command_type='INVENTORY_TRANSFER_DISCARD' AND OLD.status='DRAFT' AND NEW.status='DISCARDED')
 OR  (r.command_type='INVENTORY_TRANSFER_POST' AND OLD.status='DRAFT' AND NEW.status='POSTED')
 OR  (r.command_type='INVENTORY_TRANSFER_DISPATCH' AND OLD.status='DRAFT' AND NEW.status='IN_TRANSIT')
 OR  (r.command_type='INVENTORY_TRANSFER_RECEIVE' AND OLD.status='IN_TRANSIT' AND NEW.status IN ('IN_TRANSIT','RECEIVED'))
 OR  (r.command_type='INVENTORY_TRANSFER_CLOSE' AND OLD.status='IN_TRANSIT' AND NEW.status='CLOSED')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a transfer changes only by its command';
END IF;
IF OLD.status NOT IN ('DRAFT','IN_TRANSIT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted or discarded transfer never changes';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer creation is fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer revision mismatch'; END IF;
IF NEW.status <> 'DRAFT' AND (NOT (NEW.source_location_id <=> OLD.source_location_id)
 OR NOT (NEW.destination_location_id <=> OLD.destination_location_id)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes) OR NOT (NEW.mode <=> OLD.mode))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'posting or discarding changes no detail';
END IF;
IF NOT (NEW.source_location_id <=> OLD.source_location_id) AND EXISTS (SELECT 1 FROM inventory_transfer_pick k JOIN inventory_transfer_line x ON x.id=k.line_id WHERE x.transfer_id=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'picks are removed before the source changes';
END IF;
IF OLD.status = 'IN_TRANSIT' AND (
 NOT (NEW.transit_location_id <=> OLD.transit_location_id)
 OR NOT (NEW.dispatch_transaction_id <=> OLD.dispatch_transaction_id)
 OR NOT (NEW.dispatched_at <=> OLD.dispatched_at))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a dispatch never changes'; END IF;
IF EXISTS (SELECT 1 FROM storage_location s WHERE s.transfer_id=NEW.id
 AND NOT (s.id <=> NEW.transit_location_id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer takes the in-transit location made for it';
END IF;
IF NEW.status = 'POSTED' AND (
 NOT EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.transfer_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.transfer_id=NEW.id
  AND x.base_quantity <> (SELECT COALESCE(SUM(k.quantity),0) FROM inventory_transfer_pick k
   WHERE k.line_id=x.id))
 OR NOT EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN command_receipt c ON c.id=t.command_id
  WHERE t.id=NEW.posted_transaction_id AND t.organization_id=NEW.organization_id
  AND t.transaction_type='TRANSFER' AND t.recorded_at=NEW.posted_at
  AND c.command_type='INVENTORY_TRANSFER_POST'
  AND t.line_count=2*(SELECT COUNT(*) FROM inventory_transfer_pick k JOIN inventory_transfer_line x ON x.id=k.line_id WHERE x.transfer_id=NEW.id))
 OR EXISTS (SELECT 1 FROM inventory_transfer_pick k JOIN inventory_transfer_line x ON x.id=k.line_id WHERE x.transfer_id=NEW.id
  AND NOT EXISTS (SELECT 1 FROM ledger_line g
   WHERE g.ledger_transaction_id=NEW.posted_transaction_id AND g.balance_id=k.balance_id
   AND g.location_id=NEW.source_location_id
   AND g.counterpart_location_id=NEW.destination_location_id
   AND g.base_quantity = -k.quantity)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a posted transfer records its posting';
END IF;
IF OLD.status = 'DRAFT' AND NEW.status = 'IN_TRANSIT' AND (
 NOT EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.transfer_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.transfer_id=NEW.id
  AND x.base_quantity <> (SELECT COALESCE(SUM(k.quantity),0) FROM inventory_transfer_pick k
   WHERE k.line_id=x.id))
 OR NOT EXISTS (SELECT 1 FROM storage_location s WHERE s.id=NEW.transit_location_id
  AND s.organization_id=NEW.organization_id AND s.kind='IN_TRANSIT' AND s.state='ACTIVE'
  AND s.parent_id IS NULL AND s.transfer_id=NEW.id)
 OR NOT EXISTS (SELECT 1 FROM ledger_transaction t
  JOIN command_receipt c ON c.id=t.command_id
  WHERE t.id=NEW.dispatch_transaction_id AND t.organization_id=NEW.organization_id
  AND t.transaction_type='TRANSFER' AND t.recorded_at=NEW.dispatched_at
  AND c.command_type='INVENTORY_TRANSFER_DISPATCH'
  AND JSON_UNQUOTE(JSON_EXTRACT(c.response_body,'$.transfer_id'))=NEW.id
  AND JSON_UNQUOTE(JSON_EXTRACT(c.response_body,'$.transit_location_id'))=NEW.transit_location_id
  AND t.line_count=2*(SELECT COUNT(*) FROM inventory_transfer_pick k JOIN inventory_transfer_line x ON x.id=k.line_id WHERE x.transfer_id=NEW.id))
 OR EXISTS (SELECT 1 FROM inventory_transfer_pick k JOIN inventory_transfer_line x ON x.id=k.line_id WHERE x.transfer_id=NEW.id
  AND NOT EXISTS (SELECT 1 FROM ledger_line g
   WHERE g.ledger_transaction_id=NEW.dispatch_transaction_id AND g.balance_id=k.balance_id
   AND g.location_id=NEW.source_location_id
   AND g.counterpart_location_id=NEW.transit_location_id
   AND g.base_quantity = -k.quantity)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a dispatched transfer records its dispatch';
END IF;
IF OLD.status = 'IN_TRANSIT' AND NEW.status IN ('IN_TRANSIT','RECEIVED') AND (
 (SELECT COUNT(*) FROM inventory_transfer_receipt c
  JOIN ledger_transaction t ON t.id=c.ledger_transaction_id
  WHERE c.transfer_id=NEW.id
  AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=t.command_id)
  AND t.line_count=2*(SELECT COUNT(*) FROM inventory_transfer_receipt_line y
   WHERE y.receipt_id=c.id)) <> 1
 OR EXISTS (SELECT 1 FROM inventory_transfer_shortfall f WHERE f.transfer_id=NEW.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a receipt records what arrived';
END IF;
IF NEW.status = 'CLOSED' AND (
 NOT EXISTS (SELECT 1 FROM inventory_transfer_shortfall f WHERE f.transfer_id=NEW.id)
 OR EXISTS (SELECT 1 FROM inventory_transfer_shortfall f
  JOIN ledger_line g ON g.id=f.ledger_line_id
  JOIN ledger_transaction t ON t.id=g.ledger_transaction_id
  WHERE f.transfer_id=NEW.id AND (t.recorded_at <> NEW.closed_at
   OR t.line_count <> (SELECT COUNT(*) FROM inventory_transfer_shortfall z
    WHERE z.transfer_id=NEW.id)))
 OR EXISTS (SELECT 1 FROM inventory_transfer_receipt c
  JOIN ledger_transaction t ON t.id=c.ledger_transaction_id
  WHERE c.transfer_id=NEW.id
  AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=t.command_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a closed transfer records its shortfall';
END IF;
IF NEW.status IN ('RECEIVED','CLOSED') AND (EXISTS (SELECT 1 FROM inventory_transfer_pick k JOIN inventory_transfer_line x ON x.id=k.line_id WHERE x.transfer_id=NEW.id AND k.quantity > (SELECT COALESCE(SUM(y.quantity),0) FROM inventory_transfer_receipt_line y WHERE y.pick_id=k.id) + (SELECT COALESCE(SUM(f.quantity),0) FROM inventory_transfer_shortfall f WHERE f.pick_id=k.id))
 OR NOT EXISTS (SELECT 1 FROM storage_location s WHERE s.id=NEW.transit_location_id
  AND s.state='RETIRED')
 OR NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_TRANSFER_RECEIVE','INVENTORY_TRANSFER_CLOSE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id)
  AND r.recorded_at=NEW.closed_at))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer is received or closed with nothing left in transit';
END IF;
IF OLD.status = 'IN_TRANSIT' AND NEW.status = 'IN_TRANSIT' AND NOT EXISTS (SELECT 1 FROM inventory_transfer_pick k JOIN inventory_transfer_line x ON x.id=k.line_id WHERE x.transfer_id=NEW.id AND k.quantity > (SELECT COALESCE(SUM(y.quantity),0) FROM inventory_transfer_receipt_line y WHERE y.pick_id=k.id) + (SELECT COALESCE(SUM(f.quantity),0) FROM inventory_transfer_shortfall f WHERE f.pick_id=k.id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer with nothing left in transit is received';
END IF;
END""",
    "cya_inv_transfer_evt_delete": "CREATE TRIGGER `cya_inv_transfer_evt_delete` BEFORE DELETE ON `inventory_transfer_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_transfer_evt_bi": """CREATE TRIGGER `cya_inv_transfer_evt_bi` BEFORE INSERT ON `inventory_transfer_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE j INT DEFAULT 0;
DECLARE m INT DEFAULT 0;
DECLARE l CHAR(36);
DECLARE p VARCHAR(32);
DECLARE q VARCHAR(64);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.transfer_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_TRANSFER_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_TRANSFER_UPDATE') OR
  (NEW.event_type='DISCARDED' AND r.command_type='INVENTORY_TRANSFER_DISCARD') OR
  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_TRANSFER_POST') OR
  (NEW.event_type='DISPATCHED' AND r.command_type='INVENTORY_TRANSFER_DISPATCH') OR
  (NEW.event_type='RECEIVED' AND r.command_type='INVENTORY_TRANSFER_RECEIVE') OR
  (NEW.event_type='CLOSED' AND r.command_type='INVENTORY_TRANSFER_CLOSE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_transfer_event e
 WHERE e.transfer_id=NEW.transfer_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer h WHERE h.id=NEW.transfer_id
 AND h.organization_id=NEW.organization_id
 AND (h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'
  WHEN 'POSTED' THEN 'POSTED' WHEN 'DISPATCHED' THEN 'IN_TRANSIT'
  WHEN 'CLOSED' THEN 'CLOSED' WHEN 'RECEIVED' THEN 'RECEIVED' ELSE 'DRAFT' END)
  OR (NEW.event_type = 'RECEIVED' AND h.status = 'IN_TRANSIT'))
 AND IFNULL(json_length(NEW.snapshot) = 14, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.status'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.status')) = BINARY h.status, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = h.revision, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.source_location_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.source_location_id')) = BINARY h.source_location_id, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.destination_location_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.destination_location_id')) = BINARY h.destination_location_id, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.notes'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.notes')) = BINARY h.notes, FALSE)
 AND IFNULL(IF(h.posted_transaction_id IS NULL, json_type(json_extract(NEW.snapshot,'$.posted_transaction_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.posted_transaction_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_transaction_id')) = BINARY h.posted_transaction_id), FALSE)
 AND IFNULL(IF(DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ') IS NULL, json_type(json_extract(NEW.snapshot,'$.posted_at'))='NULL', json_type(json_extract(NEW.snapshot,'$.posted_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_at')) = BINARY DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ')), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.mode'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.mode')) = BINARY h.mode, FALSE)
 AND IFNULL(IF(h.transit_location_id IS NULL, json_type(json_extract(NEW.snapshot,'$.transit_location_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.transit_location_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.transit_location_id')) = BINARY h.transit_location_id), FALSE)
 AND IFNULL(IF(h.dispatch_transaction_id IS NULL, json_type(json_extract(NEW.snapshot,'$.dispatch_transaction_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.dispatch_transaction_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.dispatch_transaction_id')) = BINARY h.dispatch_transaction_id), FALSE)
 AND IFNULL(IF(DATE_FORMAT(h.dispatched_at,'%Y-%m-%dT%H:%i:%s.%fZ') IS NULL, json_type(json_extract(NEW.snapshot,'$.dispatched_at'))='NULL', json_type(json_extract(NEW.snapshot,'$.dispatched_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.dispatched_at')) = BINARY DATE_FORMAT(h.dispatched_at,'%Y-%m-%dT%H:%i:%s.%fZ')), FALSE)
 AND IFNULL(IF(DATE_FORMAT(h.closed_at,'%Y-%m-%dT%H:%i:%s.%fZ') IS NULL, json_type(json_extract(NEW.snapshot,'$.closed_at'))='NULL', json_type(json_extract(NEW.snapshot,'$.closed_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.closed_at')) = BINARY DATE_FORMAT(h.closed_at,'%Y-%m-%dT%H:%i:%s.%fZ')), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.close_reason'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.close_reason')) = BINARY h.close_reason, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event does not match its transfer';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_transfer_line x WHERE x.transfer_id=NEW.transfer_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event lines do not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 SET l = (SELECT x.id FROM inventory_transfer_line x WHERE x.transfer_id=NEW.transfer_id
  AND x.line_number = i + 1);
 IF l IS NULL OR NOT EXISTS (SELECT 1 FROM inventory_transfer_line x WHERE x.id=l
  AND IFNULL(json_length(NEW.snapshot,p) = 9, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.line_id'))) = BINARY x.id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.line_number')) = x.line_number, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.item_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.item_id'))) = BINARY x.item_id, FALSE)
  AND IFNULL(IF(x.variant_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.variant_id'))) = BINARY x.variant_id), FALSE)
  AND IFNULL(IF(x.unit_conversion_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id'))) = BINARY x.unit_conversion_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.quantity')) = x.quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.base_quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.base_quantity')) = x.base_quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.physical_override')))='BOOLEAN' AND (json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.physical_override')))='true') = (x.physical_override <> 0), FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event lines do not match';
 END IF;
 SET m = (SELECT COUNT(*) FROM inventory_transfer_pick k WHERE k.line_id=l);
 IF NOT IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.picks')))='ARRAY'
  AND json_length(NEW.snapshot,CONCAT(p,'.picks')) = m, FALSE)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event picks do not match';
 END IF;
 SET j = 0;
 WHILE j < m DO
  SET q = CONCAT(p, '.picks[', j, ']');
  IF NOT EXISTS (SELECT 1 FROM inventory_transfer_pick k WHERE k.line_id=l
   AND k.pick_number = j + 1 AND IFNULL(json_length(NEW.snapshot,q) = 5, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.pick_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.pick_number')) = k.pick_number, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.balance_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(q,'.balance_id'))) = BINARY k.balance_id, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.quantity')) = k.quantity, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.received')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.received')) = (SELECT COALESCE(SUM(y.quantity),0) FROM inventory_transfer_receipt_line y WHERE y.pick_id=k.id), FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.short')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.short')) = (SELECT COALESCE(SUM(f.quantity),0) FROM inventory_transfer_shortfall f WHERE f.pick_id=k.id), FALSE))
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer event picks do not match';
  END IF;
  SET j = j + 1;
 END WHILE;
 SET i = i + 1;
END WHILE;
END""",
    "cya_inv_transfer_evt_update": "CREATE TRIGGER `cya_inv_transfer_evt_update` BEFORE UPDATE ON `inventory_transfer_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_transfer_line_bd": """CREATE TRIGGER `cya_inv_transfer_line_bd` BEFORE DELETE ON `inventory_transfer_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_TRANSFER_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=OLD.transfer_id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer lines change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer t JOIN inventory_transfer_line x ON x.transfer_id=t.id WHERE x.id=OLD.id AND t.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer lines change only in a draft';
END IF;
END""",
    "cya_inv_transfer_line_bi": """CREATE TRIGGER `cya_inv_transfer_line_bi` BEFORE INSERT ON `inventory_transfer_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_TRANSFER_CREATE','INVENTORY_TRANSFER_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.transfer_id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer lines change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer t WHERE t.id=NEW.transfer_id
 AND t.organization_id=NEW.organization_id AND t.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer lines change only in a draft';
END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer line unit is not of its target';
END IF;
END""",
    "cya_inv_transfer_line_bu": "CREATE TRIGGER `cya_inv_transfer_line_bu` BEFORE UPDATE ON `inventory_transfer_line` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a transfer line never changes'",
    "cya_inv_transfer_pick_bd": """CREATE TRIGGER `cya_inv_transfer_pick_bd` BEFORE DELETE ON `inventory_transfer_pick`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_TRANSFER_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=(SELECT x.transfer_id FROM inventory_transfer_line x WHERE x.id=OLD.line_id)
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer picks change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer t JOIN inventory_transfer_line x ON x.transfer_id=t.id WHERE x.id=OLD.line_id AND t.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer picks change only in a draft';
END IF;
END""",
    "cya_inv_transfer_pick_bi": """CREATE TRIGGER `cya_inv_transfer_pick_bi` BEFORE INSERT ON `inventory_transfer_pick`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_TRANSFER_CREATE','INVENTORY_TRANSFER_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=(SELECT x.transfer_id FROM inventory_transfer_line x WHERE x.id=NEW.line_id)
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer picks change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer t JOIN inventory_transfer_line x ON x.transfer_id=t.id WHERE x.id=NEW.line_id AND t.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer picks change only in a draft';
END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer_line x
 JOIN inventory_transfer t ON t.id=x.transfer_id
 JOIN stock_balance b ON b.id=NEW.balance_id
 WHERE x.id=NEW.line_id AND b.organization_id=x.organization_id AND b.item_id=x.item_id
 AND b.variant_id <=> x.variant_id AND b.location_id=t.source_location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a pick is a group of its line at the source';
END IF;
END""",
    "cya_inv_transfer_pick_bu": "CREATE TRIGGER `cya_inv_transfer_pick_bu` BEFORE UPDATE ON `inventory_transfer_pick` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a transfer pick never changes'",
    "cya_inv_transfer_rcpt_delete": "CREATE TRIGGER `cya_inv_transfer_rcpt_delete` BEFORE DELETE ON `inventory_transfer_receipt` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_transfer_rcpt_bi": """CREATE TRIGGER `cya_inv_transfer_rcpt_bi` BEFORE INSERT ON `inventory_transfer_receipt`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_TRANSFER_RECEIVE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.transfer_id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a transfer receipt is written by its command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer t
 JOIN ledger_transaction g ON g.id=NEW.ledger_transaction_id
 JOIN command_receipt r ON r.id=g.command_id
 WHERE t.id=NEW.transfer_id AND t.organization_id=NEW.organization_id AND t.status='IN_TRANSIT'
 AND g.organization_id=NEW.organization_id AND g.transaction_type='TRANSFER'
 AND r.command_type='INVENTORY_TRANSFER_RECEIVE'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=t.id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a transfer receipt records its TRANSFER transaction';
END IF;
IF NEW.receipt_number <> (SELECT COALESCE(MAX(c.receipt_number),0)+1
 FROM inventory_transfer_receipt c WHERE c.transfer_id=NEW.transfer_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer receipt number mismatch'; END IF;
END""",
    "cya_inv_transfer_rcpt_update": "CREATE TRIGGER `cya_inv_transfer_rcpt_update` BEFORE UPDATE ON `inventory_transfer_receipt` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_transfer_rcpt_line_delete": "CREATE TRIGGER `cya_inv_transfer_rcpt_line_delete` BEFORE DELETE ON `inventory_transfer_receipt_line` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_transfer_rcpt_line_bi": """CREATE TRIGGER `cya_inv_transfer_rcpt_line_bi` BEFORE INSERT
ON `inventory_transfer_receipt_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_TRANSFER_RECEIVE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=(SELECT c.transfer_id FROM inventory_transfer_receipt c WHERE c.id=NEW.receipt_id)
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer receipt lines are written by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer_receipt c
 JOIN inventory_transfer t ON t.id=c.transfer_id
 JOIN inventory_transfer_pick k ON k.id=NEW.pick_id
 JOIN inventory_transfer_line x ON x.id=k.line_id
 JOIN stock_balance b ON b.id=k.balance_id
 WHERE c.id=NEW.receipt_id AND c.organization_id=NEW.organization_id AND x.transfer_id=t.id
 AND NEW.quantity + (SELECT COALESCE(SUM(y.quantity),0) FROM inventory_transfer_receipt_line y WHERE y.pick_id=k.id) <= k.quantity
 AND EXISTS (SELECT 1 FROM ledger_line g WHERE g.ledger_transaction_id=c.ledger_transaction_id
  AND g.location_id=t.transit_location_id
  AND g.counterpart_location_id=t.destination_location_id
  AND g.base_quantity=-NEW.quantity AND g.item_id=b.item_id AND g.variant_id <=> b.variant_id
  AND BINARY g.lot = BINARY b.lot AND g.expiry <=> b.expiry))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a received line is what arrived of its pick, at most what is in transit';
END IF;
END""",
    "cya_inv_transfer_rcpt_line_update": "CREATE TRIGGER `cya_inv_transfer_rcpt_line_update` BEFORE UPDATE ON `inventory_transfer_receipt_line` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_transfer_short_delete": "CREATE TRIGGER `cya_inv_transfer_short_delete` BEFORE DELETE ON `inventory_transfer_shortfall` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_transfer_short_bi": """CREATE TRIGGER `cya_inv_transfer_short_bi` BEFORE INSERT ON `inventory_transfer_shortfall`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_TRANSFER_CLOSE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.transfer_id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a transfer shortfall is written by its command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_transfer t
 JOIN inventory_transfer_pick k ON k.id=NEW.pick_id
 JOIN inventory_transfer_line x ON x.id=k.line_id
 JOIN stock_balance b ON b.id=k.balance_id
 JOIN ledger_line g ON g.id=NEW.ledger_line_id
 JOIN ledger_transaction gt ON gt.id=g.ledger_transaction_id
 JOIN command_receipt r ON r.id=gt.command_id
 JOIN inventory_discrepancy d ON d.id=NEW.discrepancy_id
 WHERE t.id=NEW.transfer_id AND t.organization_id=NEW.organization_id AND t.status='IN_TRANSIT'
 AND x.transfer_id=t.id
 AND NEW.quantity = k.quantity - (SELECT COALESCE(SUM(y.quantity),0) FROM inventory_transfer_receipt_line y WHERE y.pick_id=k.id)
 AND gt.transaction_type='TRANSIT_SHORTFALL' AND r.command_type='INVENTORY_TRANSFER_CLOSE'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=t.id
 AND g.location_id=t.transit_location_id AND g.base_quantity=-NEW.quantity
 AND g.item_id=b.item_id AND g.variant_id <=> b.variant_id
 AND BINARY g.lot = BINARY b.lot AND g.expiry <=> b.expiry
 AND d.organization_id=NEW.organization_id AND d.kind='TRANSFER_SHORT'
 AND d.source_transaction_id=gt.id AND d.quantity=NEW.quantity
 AND d.location_id=t.destination_location_id AND d.item_id=b.item_id
 AND d.variant_id <=> b.variant_id AND BINARY d.lot = BINARY b.lot AND d.expiry <=> b.expiry)
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a shortfall is what of its pick never arrived';
END IF;
END""",
    "cya_inv_transfer_short_update": "CREATE TRIGGER `cya_inv_transfer_short_update` BEFORE UPDATE ON `inventory_transfer_shortfall` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_withdrawal_bd": "CREATE TRIGGER `cya_inv_withdrawal_bd` BEFORE DELETE ON `inventory_withdrawal` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawals are never deleted'",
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
    "cya_inv_withdrawal_evt_delete": "CREATE TRIGGER `cya_inv_withdrawal_evt_delete` BEFORE DELETE ON `inventory_withdrawal_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_withdrawal_evt_bi": """CREATE TRIGGER `cya_inv_withdrawal_evt_bi` BEFORE INSERT ON `inventory_withdrawal_event`
FOR EACH ROW BEGIN
DECLARE i INT DEFAULT 0;
DECLARE n INT DEFAULT 0;
DECLARE j INT DEFAULT 0;
DECLARE m INT DEFAULT 0;
DECLARE l CHAR(36);
DECLARE p VARCHAR(32);
DECLARE q VARCHAR(64);
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=NEW.withdrawal_id AND (
  (NEW.event_type='CREATED' AND r.command_type='INVENTORY_WITHDRAWAL_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='INVENTORY_WITHDRAWAL_UPDATE') OR
  (NEW.event_type='DISCARDED' AND r.command_type='INVENTORY_WITHDRAWAL_DISCARD') OR
  (NEW.event_type='POSTED' AND r.command_type='INVENTORY_WITHDRAWAL_POST')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM inventory_withdrawal_event e
 WHERE e.withdrawal_id=NEW.withdrawal_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal h WHERE h.id=NEW.withdrawal_id
 AND h.organization_id=NEW.organization_id
 AND h.status=(CASE NEW.event_type WHEN 'DISCARDED' THEN 'DISCARDED'
  WHEN 'POSTED' THEN 'POSTED' ELSE 'DRAFT' END)
 AND IFNULL(json_length(NEW.snapshot) = 11, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.status'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.status')) = BINARY h.status, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = h.revision, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.destination'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.destination')) = BINARY h.destination, FALSE)
 AND IFNULL(IF(h.custom_destination_id IS NULL, json_type(json_extract(NEW.snapshot,'$.custom_destination_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.custom_destination_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.custom_destination_id')) = BINARY h.custom_destination_id), FALSE)
 AND IFNULL(IF(h.vehicle_id IS NULL, json_type(json_extract(NEW.snapshot,'$.vehicle_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.vehicle_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.vehicle_id')) = BINARY h.vehicle_id), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.destination_text'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.destination_text')) = BINARY h.destination_text, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.notes'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.notes')) = BINARY h.notes, FALSE)
 AND IFNULL(IF(h.posted_transaction_id IS NULL, json_type(json_extract(NEW.snapshot,'$.posted_transaction_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.posted_transaction_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_transaction_id')) = BINARY h.posted_transaction_id), FALSE)
 AND IFNULL(IF(DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ') IS NULL, json_type(json_extract(NEW.snapshot,'$.posted_at'))='NULL', json_type(json_extract(NEW.snapshot,'$.posted_at'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.posted_at')) = BINARY DATE_FORMAT(h.posted_at,'%Y-%m-%dT%H:%i:%s.%fZ')), FALSE)
 AND IFNULL(IF(h.deficiency_id IS NULL, json_type(json_extract(NEW.snapshot,'$.deficiency_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.deficiency_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.deficiency_id')) = BINARY h.deficiency_id), FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event does not match its withdrawal';
END IF;
SET n = (SELECT COUNT(*) FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.withdrawal_id);
IF NOT IFNULL(json_type(json_extract(NEW.snapshot,'$.lines'))='ARRAY'
 AND json_length(NEW.snapshot,'$.lines') = n, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event lines do not match';
END IF;
WHILE i < n DO
 SET p = CONCAT('$.lines[', i, ']');
 SET l = (SELECT x.id FROM inventory_withdrawal_line x WHERE x.withdrawal_id=NEW.withdrawal_id
  AND x.line_number = i + 1);
 IF l IS NULL OR NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x WHERE x.id=l
  AND IFNULL(json_length(NEW.snapshot,p) = 13, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.line_id'))) = BINARY x.id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.line_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.line_number')) = x.line_number, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.item_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.item_id'))) = BINARY x.item_id, FALSE)
  AND IFNULL(IF(x.variant_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.variant_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.variant_id'))) = BINARY x.variant_id), FALSE)
  AND IFNULL(IF(x.unit_conversion_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.unit_conversion_id'))) = BINARY x.unit_conversion_id), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.quantity')) = x.quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.base_quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.base_quantity')) = x.base_quantity, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.location_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.location_id'))) = BINARY x.location_id, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.physical_override')))='BOOLEAN' AND (json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.physical_override')))='true') = (x.physical_override <> 0), FALSE)
  AND IFNULL(IF(x.removed IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.removed')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.removed')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.removed')) = x.removed), FALSE)
  AND IFNULL(IF(x.overdrawn IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.overdrawn')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.overdrawn')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(p,'.overdrawn')) = x.overdrawn), FALSE)
  AND IFNULL(IF(x.overdraw_discrepancy_id IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(p,'.overdraw_discrepancy_id')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(p,'.overdraw_discrepancy_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(p,'.overdraw_discrepancy_id'))) = BINARY x.overdraw_discrepancy_id), FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event lines do not match';
 END IF;
 SET m = (SELECT COUNT(*) FROM inventory_withdrawal_pick k WHERE k.line_id=l);
 IF NOT IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(p,'.picks')))='ARRAY'
  AND json_length(NEW.snapshot,CONCAT(p,'.picks')) = m, FALSE)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event picks do not match';
 END IF;
 SET j = 0;
 WHILE j < m DO
  SET q = CONCAT(p, '.picks[', j, ']');
  IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal_pick k WHERE k.line_id=l
   AND k.pick_number = j + 1 AND IFNULL(json_length(NEW.snapshot,q) = 4, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.pick_number')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.pick_number')) = k.pick_number, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.balance_id')))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,CONCAT(q,'.balance_id'))) = BINARY k.balance_id, FALSE)
   AND IFNULL(json_type(json_extract(NEW.snapshot,CONCAT(q,'.quantity')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.quantity')) = k.quantity, FALSE)
   AND IFNULL(IF(k.removed IS NULL, json_type(json_extract(NEW.snapshot,CONCAT(q,'.removed')))='NULL', json_type(json_extract(NEW.snapshot,CONCAT(q,'.removed')))='INTEGER' AND json_extract(NEW.snapshot,CONCAT(q,'.removed')) = k.removed), FALSE))
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal event picks do not match';
  END IF;
  SET j = j + 1;
 END WHILE;
 SET i = i + 1;
END WHILE;
END""",
    "cya_inv_withdrawal_evt_update": "CREATE TRIGGER `cya_inv_withdrawal_evt_update` BEFORE UPDATE ON `inventory_withdrawal_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_inv_withdrawal_line_bd": """CREATE TRIGGER `cya_inv_withdrawal_line_bd` BEFORE DELETE ON `inventory_withdrawal_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=OLD.withdrawal_id
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal lines change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal w JOIN inventory_withdrawal_line x ON x.withdrawal_id=w.id WHERE x.id=OLD.id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal lines change only in a draft';
END IF;
END""",
    "cya_inv_withdrawal_line_bi": """CREATE TRIGGER `cya_inv_withdrawal_line_bi` BEFORE INSERT ON `inventory_withdrawal_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_CREATE','INVENTORY_WITHDRAWAL_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=NEW.withdrawal_id
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal lines change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal w WHERE w.id=NEW.withdrawal_id
 AND w.organization_id=NEW.organization_id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal lines change only in a draft';
END IF;
IF NEW.removed IS NOT NULL OR NEW.overdrawn IS NOT NULL OR NEW.overdraw_discrepancy_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal line posts only with its draft';
END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal line variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal line unit is not of its target';
END IF;
END""",
    "cya_inv_withdrawal_line_bu": """CREATE TRIGGER `cya_inv_withdrawal_line_bu` BEFORE UPDATE ON `inventory_withdrawal_line`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_POST')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=OLD.withdrawal_id
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal lines change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal w JOIN inventory_withdrawal_line x ON x.withdrawal_id=w.id WHERE x.id=OLD.id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal lines change only in a draft';
END IF;
IF OLD.removed IS NOT NULL OR NEW.removed IS NULL OR NEW.overdrawn IS NULL
 OR NOT (NEW.withdrawal_id <=> OLD.withdrawal_id)
 OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.line_number <=> OLD.line_number) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id)
 OR NOT (NEW.unit_conversion_id <=> OLD.unit_conversion_id)
 OR NOT (NEW.quantity <=> OLD.quantity) OR NOT (NEW.base_quantity <=> OLD.base_quantity)
 OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (NEW.physical_override <=> OLD.physical_override)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal line changes only by posting';
END IF;
IF EXISTS (SELECT 1 FROM inventory_withdrawal_pick k WHERE k.line_id=NEW.id AND k.removed IS NULL)
 OR NEW.removed <> (SELECT COALESCE(SUM(k.removed),0) FROM inventory_withdrawal_pick k
  WHERE k.line_id=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal line removes what its picks did';
END IF;
IF NEW.overdraw_discrepancy_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM inventory_discrepancy d
 WHERE d.id=NEW.overdraw_discrepancy_id AND d.organization_id=NEW.organization_id
 AND d.kind='OVERDRAW' AND d.location_id=NEW.location_id AND d.item_id <=> NEW.item_id
 AND d.variant_id <=> NEW.variant_id AND d.quantity <=> NEW.overdrawn)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an overdraw discrepancy matches its line';
END IF;
END""",
    "cya_inv_withdrawal_pick_bd": """CREATE TRIGGER `cya_inv_withdrawal_pick_bd` BEFORE DELETE ON `inventory_withdrawal_pick`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=(SELECT x.withdrawal_id FROM inventory_withdrawal_line x WHERE x.id=OLD.line_id)
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal picks change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal w JOIN inventory_withdrawal_line x ON x.withdrawal_id=w.id WHERE x.id=OLD.line_id AND w.status='DRAFT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal picks change only in a draft';
END IF;
END""",
    "cya_inv_withdrawal_pick_bi": """CREATE TRIGGER `cya_inv_withdrawal_pick_bi` BEFORE INSERT ON `inventory_withdrawal_pick`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_CREATE','INVENTORY_WITHDRAWAL_UPDATE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=(SELECT x.withdrawal_id FROM inventory_withdrawal_line x WHERE x.id=NEW.line_id)
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal picks change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal w JOIN inventory_withdrawal_line x ON x.withdrawal_id=w.id WHERE x.id=NEW.line_id AND w.status='DRAFT' AND x.removed IS NULL)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal picks change only in a draft';
END IF;
IF NEW.removed IS NOT NULL OR NOT EXISTS (SELECT 1 FROM inventory_withdrawal_line x
 JOIN stock_balance b ON b.id=NEW.balance_id
 WHERE x.id=NEW.line_id AND b.organization_id=x.organization_id AND b.item_id=x.item_id
 AND b.variant_id <=> x.variant_id AND b.location_id=x.location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a pick is a group of its line'; END IF;
END""",
    "cya_inv_withdrawal_pick_bu": """CREATE TRIGGER `cya_inv_withdrawal_pick_bu` BEFORE UPDATE ON `inventory_withdrawal_pick`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=OLD.organization_id
 AND r.command_type IN ('INVENTORY_WITHDRAWAL_POST')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.withdrawal_id'))=(SELECT x.withdrawal_id FROM inventory_withdrawal_line x WHERE x.id=OLD.line_id)
 AND NOT EXISTS (SELECT 1 FROM inventory_withdrawal_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'withdrawal picks change only by their command'; END IF;
IF NOT EXISTS (SELECT 1 FROM inventory_withdrawal w JOIN inventory_withdrawal_line x ON x.withdrawal_id=w.id WHERE x.id=OLD.line_id AND w.status='DRAFT')
 OR OLD.removed IS NOT NULL OR NEW.removed IS NULL
 OR NOT (NEW.line_id <=> OLD.line_id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.pick_number <=> OLD.pick_number) OR NOT (NEW.balance_id <=> OLD.balance_id)
 OR NOT (NEW.quantity <=> OLD.quantity)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a withdrawal pick changes only by posting';
END IF;
END""",
    "cya_ledger_line_delete": "CREATE TRIGGER `cya_ledger_line_delete` BEFORE DELETE ON `ledger_line` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_ledger_line_bi": """CREATE TRIGGER `cya_ledger_line_bi` BEFORE INSERT ON `ledger_line`
FOR EACH ROW BEGIN
IF EXISTS (SELECT 1 FROM ledger_transaction t WHERE t.id=NEW.ledger_transaction_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ledger transaction is already posted';
END IF;
IF NOT EXISTS (SELECT 1 FROM stock_balance b WHERE b.id=NEW.balance_id
 AND b.organization_id=NEW.organization_id AND b.item_id=NEW.item_id
 AND b.variant_id <=> NEW.variant_id AND b.location_id=NEW.location_id
 AND b.lot=NEW.lot AND b.expiry <=> NEW.expiry)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ledger line does not match its stock group';
END IF;
END""",
    "cya_ledger_line_update": "CREATE TRIGGER `cya_ledger_line_update` BEFORE UPDATE ON `ledger_line` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_ledger_txn_ai": """CREATE TRIGGER `cya_ledger_txn_ai` AFTER INSERT ON `ledger_transaction`
FOR EACH ROW UPDATE stock_balance b JOIN (SELECT l.balance_id, SUM(l.base_quantity) AS moved
 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id GROUP BY l.balance_id) m
 ON m.balance_id=b.id SET b.quantity = b.quantity + m.moved""",
    "cya_ledger_txn_delete": "CREATE TRIGGER `cya_ledger_txn_delete` BEFORE DELETE ON `ledger_transaction` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_ledger_txn_bi": """CREATE TRIGGER `cya_ledger_txn_bi` BEFORE INSERT ON `ledger_transaction`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND ((r.command_type='LEDGER_POST'
   AND NEW.transaction_type NOT IN ('PROPERTY_ASSIGN','PROPERTY_RETURN') AND NEW.transaction_type NOT IN ('CORRECTION','COUNT_ADJUSTMENT')
   AND NEW.corrects_id IS NULL)
  OR (r.command_type='INVENTORY_RECEIPT_POST' AND NEW.transaction_type='RECEIPT'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='INVENTORY_WITHDRAWAL_POST' AND NEW.transaction_type='WITHDRAWAL'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='INVENTORY_RETURN_POST' AND NEW.transaction_type='RETURN'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='INVENTORY_TRANSFER_POST' AND NEW.transaction_type='TRANSFER'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='INVENTORY_DISPOSITION_POST' AND NEW.transaction_type='DISPOSITION'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='PROPERTY_ASSIGNMENT_ASSIGN' AND NEW.transaction_type='PROPERTY_ASSIGN'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='PROPERTY_ASSIGNMENT_RETURN' AND NEW.transaction_type='PROPERTY_RETURN'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='INVENTORY_TRANSFER_DISPATCH' AND NEW.transaction_type='TRANSFER'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='INVENTORY_TRANSFER_RECEIVE' AND NEW.transaction_type='TRANSFER'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='INVENTORY_TRANSFER_CLOSE' AND NEW.transaction_type='TRANSIT_SHORTFALL'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id)
  OR (r.command_type='INVENTORY_CORRECT' AND NEW.corrects_id IS NOT NULL
   AND ((NEW.transaction_type='CORRECTION'
     AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.correction_id'))=NEW.id)
    OR (NEW.transaction_type<>'CORRECTION'
     AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.replacement_id'))=NEW.id)))
  OR (r.command_type='INVENTORY_COUNT_LINE_ADJUST' AND NEW.transaction_type='COUNT_ADJUSTMENT'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.transaction_id'))=NEW.id
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body, '$.line_id'))=NEW.count_line_id)))
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND NEW.transaction_type IN ('RECEIPT','OPENING_BALANCE') AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.transaction_ids'), JSON_QUOTE(NEW.id)) AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ledger transaction receipt attribution mismatch';
END IF;
IF (SELECT COUNT(*) FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id) <> NEW.line_count
 OR EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id AND (
  l.organization_id <> NEW.organization_id OR l.effective_at <> NEW.effective_at
  OR l.line_number > NEW.line_count
  OR NOT (
   (NEW.transaction_type IN ('RECEIPT','OPENING_BALANCE','RETURN','PROPERTY_RETURN') AND l.base_quantity > 0
    AND l.counterpart_location_id IS NULL)
   OR (NEW.transaction_type IN ('WITHDRAWAL','DISPOSITION','PROPERTY_ASSIGN') AND l.base_quantity < 0
    AND l.counterpart_location_id IS NULL)
   OR (NEW.transaction_type = 'TRANSIT_SHORTFALL' AND l.base_quantity < 0
    AND l.counterpart_location_id IS NULL AND EXISTS (SELECT 1 FROM storage_location s
     WHERE s.id=l.location_id AND s.kind='IN_TRANSIT'))
   OR (NEW.transaction_type = 'COUNT_ADJUSTMENT' AND l.base_quantity <> 0
    AND l.counterpart_location_id IS NULL)
   OR (NEW.transaction_type = 'CORRECTION' AND EXISTS (SELECT 1
     FROM ledger_line o WHERE o.id=l.reverses_line_id
     AND o.ledger_transaction_id=NEW.corrects_id AND o.balance_id=l.balance_id
     AND SIGN(o.base_quantity)=-SIGN(l.base_quantity)
     AND o.counterpart_location_id <=> l.counterpart_location_id)
    AND (l.counterpart_location_id IS NULL OR EXISTS (SELECT 1 FROM ledger_line m
     WHERE m.ledger_transaction_id=NEW.id AND m.location_id=l.counterpart_location_id
     AND m.counterpart_location_id=l.location_id AND m.base_quantity=-l.base_quantity
     AND m.item_id=l.item_id AND m.variant_id <=> l.variant_id AND m.lot=l.lot
     AND m.expiry <=> l.expiry)))
   OR (NEW.transaction_type = 'TRANSFER' AND l.counterpart_location_id IS NOT NULL
    AND l.counterpart_location_id <> l.location_id AND EXISTS (SELECT 1 FROM ledger_line m
     WHERE m.ledger_transaction_id=NEW.id AND m.location_id=l.counterpart_location_id
     AND m.counterpart_location_id=l.location_id AND m.base_quantity=-l.base_quantity
     AND m.item_id=l.item_id AND m.variant_id <=> l.variant_id AND m.lot=l.lot
     AND m.expiry <=> l.expiry)))))
 OR (NEW.transaction_type = 'TRANSFER' AND EXISTS (SELECT 1 FROM ledger_line l
  WHERE l.ledger_transaction_id=NEW.id
  GROUP BY l.item_id, l.variant_id, l.lot, l.expiry HAVING SUM(l.base_quantity) <> 0))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ledger transaction lines are incomplete or do not fit';
END IF;
IF EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id
  AND (l.reverses_line_id IS NULL) = (NEW.transaction_type='CORRECTION'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a correction line takes back a line';
END IF;
IF EXISTS (SELECT 1 FROM ledger_line l JOIN ledger_line o ON o.id=l.reverses_line_id
  WHERE l.ledger_transaction_id=NEW.id AND ABS(o.base_quantity) < ABS((SELECT SUM(x.base_quantity)
   FROM ledger_line x WHERE x.reverses_line_id=o.id AND (x.ledger_transaction_id=NEW.id
    OR EXISTS (SELECT 1 FROM ledger_transaction t WHERE t.id=x.ledger_transaction_id)))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a correction takes back more than its line';
END IF;
IF (NEW.corrects_id IS NOT NULL) <> EXISTS (SELECT 1 FROM command_receipt r
  WHERE r.id=NEW.command_id AND r.command_type='INVENTORY_CORRECT')
 OR (NEW.corrects_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ledger_transaction o
  JOIN command_receipt c ON c.id=o.command_id
  WHERE o.id=NEW.corrects_id AND o.organization_id=NEW.organization_id
  AND o.effective_at=NEW.effective_at
  AND o.transaction_type NOT IN ('TRANSIT_SHORTFALL','PROPERTY_ASSIGN','PROPERTY_RETURN','COUNT_ADJUSTMENT')
  AND c.command_type NOT IN ('INVENTORY_TRANSFER_DISPATCH','INVENTORY_TRANSFER_RECEIVE','INVENTORY_TRANSFER_CLOSE')
  AND (NEW.transaction_type='CORRECTION' OR NEW.transaction_type=o.transaction_type)))
 OR (NEW.corrects_id IS NOT NULL AND NEW.reason NOT REGEXP '[^[:space:]]')
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a correction names a correctable transaction at its instant, with a reason';
END IF;
IF EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id
  AND (l.property_assignment_id IS NULL) = (NEW.transaction_type IN ('PROPERTY_ASSIGN','PROPERTY_RETURN')))
 OR (NEW.transaction_type IN ('PROPERTY_ASSIGN','PROPERTY_RETURN') AND (
  (SELECT COUNT(DISTINCT l.property_assignment_id) FROM ledger_line l
   WHERE l.ledger_transaction_id=NEW.id) <> 1
  OR EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id=NEW.id
   AND NOT EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=l.property_assignment_id
    AND g.organization_id=NEW.organization_id AND g.asset_id IS NULL AND g.item_id=l.item_id
    AND g.variant_id <=> l.variant_id
    AND (NEW.transaction_type='PROPERTY_RETURN' OR g.home_location_id=l.location_id)))
  OR NOT EXISTS (SELECT 1 FROM command_receipt r
   JOIN ledger_line l ON l.ledger_transaction_id=NEW.id
   WHERE r.id=NEW.command_id
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.assignment_id'))=l.property_assignment_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a property ledger line names its assignment and fits it';
END IF;
IF NEW.transaction_type='PROPERTY_ASSIGN' AND EXISTS (SELECT 1 FROM ledger_line l
  WHERE l.ledger_transaction_id=NEW.id
  AND (NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=l.item_id AND i.active=1)
   OR (l.variant_id IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM catalog_variant v WHERE v.id=l.variant_id AND v.active=1))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a property assignment takes an active item and variant';
END IF;
IF EXISTS (SELECT 1 FROM ledger_line l JOIN storage_location s ON s.id=l.location_id
  WHERE l.ledger_transaction_id=NEW.id AND s.kind='IN_TRANSIT')
 AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND (
  (r.command_type='INVENTORY_TRANSFER_DISPATCH' AND NEW.transaction_type='TRANSFER'
   AND NOT EXISTS (SELECT 1 FROM ledger_line l JOIN storage_location s ON s.id=l.location_id
    WHERE l.ledger_transaction_id=NEW.id AND s.kind='IN_TRANSIT'
    AND NOT (l.location_id <=> JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transit_location_id'))))
   AND NOT EXISTS (SELECT 1 FROM ledger_line l WHERE l.ledger_transaction_id <> NEW.id
    AND l.location_id=JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transit_location_id')))
   AND NOT EXISTS (SELECT 1 FROM inventory_transfer t
    WHERE t.transit_location_id=JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transit_location_id'))))
  OR (r.command_type IN ('INVENTORY_TRANSFER_RECEIVE','INVENTORY_TRANSFER_CLOSE')
   AND NOT EXISTS (SELECT 1 FROM ledger_line l JOIN storage_location s ON s.id=l.location_id
    WHERE l.ledger_transaction_id=NEW.id AND s.kind='IN_TRANSIT'
    AND NOT EXISTS (SELECT 1 FROM inventory_transfer t
     WHERE t.id=JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))
     AND t.organization_id=NEW.organization_id AND t.status='IN_TRANSIT'
     AND t.transit_location_id=l.location_id)))))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'stock moves in transit only by its two-stage transfer';
END IF;
IF (NEW.transaction_type='COUNT_ADJUSTMENT') <> (NEW.count_line_id IS NOT NULL)
 OR (NEW.count_line_id IS NOT NULL AND (NEW.line_count <> 1 OR NEW.effective_at <> NEW.recorded_at
  OR NOT EXISTS (SELECT 1 FROM ledger_line l
   JOIN inventory_count_line y ON y.id=NEW.count_line_id
   JOIN inventory_count c ON c.id=y.count_id
   WHERE l.ledger_transaction_id=NEW.id AND y.organization_id=NEW.organization_id
   AND c.status='FINISHED' AND NOT EXISTS (SELECT 1 FROM inventory_count_line z WHERE z.replaces_id=y.id)
   AND l.location_id=y.location_id AND l.item_id=y.item_id AND l.variant_id <=> y.variant_id
   AND BINARY l.lot = BINARY y.lot AND l.expiry <=> y.expiry
   AND l.base_quantity=(SELECT x.difference FROM inventory_count_line_result x
    JOIN inventory_count_reconciliation n ON n.id=x.reconciliation_id
    WHERE x.line_id=y.id ORDER BY n.run_number DESC LIMIT 1))))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a count adjustment brings its stock group to its reconciled count line';
END IF;
END""",
    "cya_ledger_txn_update": "CREATE TRIGGER `cya_ledger_txn_update` BEFORE UPDATE ON `ledger_transaction` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_asset_bd": "CREATE TRIGGER `cya_property_asset_bd` BEFORE DELETE ON `property_asset` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assets are never deleted'",
    "cya_property_asset_bi": """CREATE TRIGGER `cya_property_asset_bi` BEFORE INSERT ON `property_asset`
FOR EACH ROW BEGIN
IF NEW.revision <> 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'new asset revision is 1'; END IF;
IF NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode='INDIVIDUAL')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset item is not individually tracked';
END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset variant is not of its item'; END IF;
IF NEW.variant_id IS NULL AND EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset of an item with variants needs one';
END IF;
IF NEW.barcode IS NOT NULL AND EXISTS (SELECT 1 FROM catalog_barcode b
 WHERE b.organization_id=NEW.organization_id AND b.active_code=NEW.barcode)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset barcode is a catalog barcode'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='PROPERTY_ASSET_CREATE' AND IFNULL(json_type(json_extract(r.response_body,'$.asset_id'))='STRING' AND BINARY json_unquote(json_extract(r.response_body,'$.asset_id')) = BINARY NEW.id, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new asset needs its create command'; END IF;
END""",
    "cya_property_asset_bu": """CREATE TRIGGER `cya_property_asset_bu` BEFORE UPDATE ON `property_asset`
FOR EACH ROW BEGIN
DECLARE ancestor CHAR(36) CHARACTER SET ascii COLLATE ascii_bin;
DECLARE depth INT DEFAULT 0;
DECLARE cycle_hits INT DEFAULT 0;
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.item_id <=> OLD.item_id) OR NOT (NEW.variant_id <=> OLD.variant_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset item and variant are fixed'; END IF;
IF NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset revision mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode='INDIVIDUAL')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset item is not individually tracked';
END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset variant is not of its item'; END IF;
IF NEW.variant_id IS NULL AND EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset of an item with variants needs one';
END IF;
IF NEW.barcode IS NOT NULL AND EXISTS (SELECT 1 FROM catalog_barcode b
 WHERE b.organization_id=NEW.organization_id AND b.active_code=NEW.barcode)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset barcode is a catalog barcode'; END IF;
IF NEW.parent_id IS NOT NULL AND NOT (NEW.parent_id <=> OLD.parent_id) THEN
 SET ancestor = NEW.parent_id;
 WHILE ancestor IS NOT NULL DO
  IF ancestor = NEW.id
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset attachment would contain itself';
  END IF;
  SET depth = depth + 1;
  IF depth > 10000
  THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset attachment chain too deep'; END IF;
  SET ancestor = (SELECT p.parent_id FROM property_asset p WHERE p.id=ancestor);
 END WHILE;
 WITH RECURSIVE held (id) AS (
  SELECT NEW.parent_id
  UNION
  SELECT l.dst FROM held JOIN (SELECT p.id AS src, p.parent_id AS dst FROM property_asset p
  WHERE p.organization_id=NEW.organization_id AND p.parent_id IS NOT NULL
 UNION ALL
 SELECT h.asset_id, h.target_asset_id FROM property_assignment h
  WHERE h.organization_id=NEW.organization_id AND h.target_asset_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM property_assignment_event x
   WHERE x.assignment_id=h.id AND x.event_type='RETURNED')) l ON l.src=held.id)
 SELECT COUNT(*) INTO cycle_hits FROM held WHERE held.id=NEW.id;
 IF cycle_hits > 0
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset attachment would contain itself';
 END IF;
END IF;
IF NOT EXISTS (SELECT 1 FROM property_asset_event e WHERE e.asset_id=NEW.id
 AND e.organization_id=NEW.organization_id
 AND e.sequence=(SELECT MAX(m.sequence) FROM property_asset_event m WHERE m.asset_id=NEW.id)
 AND e.status <=> NEW.status
 AND e.home_location_id <=> NEW.home_location_id
 AND e.location_id <=> NEW.location_id
 AND e.custodian_id <=> NEW.custodian_id
 AND e.responsible_id <=> NEW.responsible_id
 AND e.parent_id <=> NEW.parent_id
 AND e.acquisition_cost <=> NEW.acquisition_cost
 AND e.condition_id <=> NEW.condition_id
 AND IFNULL(json_length(e.snapshot) = 9, FALSE)
 AND IFNULL(json_type(json_extract(e.snapshot,'$.item_id'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.item_id')) = BINARY NEW.item_id, FALSE)
 AND IFNULL(IF(NEW.variant_id IS NULL, json_type(json_extract(e.snapshot,'$.variant_id'))='NULL', json_type(json_extract(e.snapshot,'$.variant_id'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.variant_id')) = BINARY NEW.variant_id), FALSE)
 AND IFNULL(json_type(json_extract(e.snapshot,'$.asset_tag'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.asset_tag')) = BINARY NEW.asset_tag, FALSE)
 AND IFNULL(json_type(json_extract(e.snapshot,'$.serial_number'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.serial_number')) = BINARY NEW.serial_number, FALSE)
 AND IFNULL(json_type(json_extract(e.snapshot,'$.make'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.make')) = BINARY NEW.make, FALSE)
 AND IFNULL(json_type(json_extract(e.snapshot,'$.model_name'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.model_name')) = BINARY NEW.model_name, FALSE)
 AND IFNULL(IF(NEW.barcode IS NULL, json_type(json_extract(e.snapshot,'$.barcode'))='NULL', json_type(json_extract(e.snapshot,'$.barcode'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.barcode')) = BINARY NEW.barcode), FALSE)
 AND IFNULL(IF(DATE_FORMAT(NEW.acquired_on,'%Y-%m-%d') IS NULL, json_type(json_extract(e.snapshot,'$.acquired_on'))='NULL', json_type(json_extract(e.snapshot,'$.acquired_on'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.acquired_on')) = BINARY DATE_FORMAT(NEW.acquired_on,'%Y-%m-%d')), FALSE)
 AND IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = NEW.revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset change needs its event'; END IF;
END""",
    "cya_property_asset_evt_delete": "CREATE TRIGGER `cya_property_asset_evt_delete` BEFORE DELETE ON `property_asset_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_asset_evt_bi": """CREATE TRIGGER `cya_property_asset_evt_bi` BEFORE INSERT ON `property_asset_event`
FOR EACH ROW BEGIN
DECLARE live_revision INT UNSIGNED DEFAULT NULL;
DECLARE command_kind VARCHAR(100) DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND (IFNULL(json_type(json_extract(r.response_body,'$.asset_id'))='STRING' AND BINARY json_unquote(json_extract(r.response_body,'$.asset_id')) = BINARY NEW.asset_id, FALSE) OR (r.command_type='PROPERTY_AUDIT_RECORD' AND NEW.event_type='CONDITION_CHANGED' AND IFNULL(JSON_CONTAINS(json_extract(r.response_body,'$.condition_asset_ids'), JSON_QUOTE(NEW.asset_id)), FALSE))) AND (
  (NEW.event_type='CREATED' AND r.command_type='PROPERTY_ASSET_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='PROPERTY_ASSET_UPDATE') OR
  (NEW.event_type='MOVED' AND r.command_type='PROPERTY_ASSET_MOVE') OR
  (NEW.event_type='CUSTODY_CHANGED' AND r.command_type IN ('PROPERTY_ASSET_CUSTODY','PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN')) OR
  (NEW.event_type='RESPONSIBILITY_CHANGED' AND r.command_type='PROPERTY_ASSET_RESPONSIBILITY') OR
  (NEW.event_type='REHOMED' AND r.command_type='PROPERTY_ASSET_REHOME') OR
  (NEW.event_type='ATTACHED' AND r.command_type='PROPERTY_ASSET_ATTACH') OR
  (NEW.event_type='DETACHED' AND r.command_type='PROPERTY_ASSET_ATTACH') OR
  (NEW.event_type='STATUS_CHANGED' AND r.command_type IN ('PROPERTY_ASSET_STATUS','PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN','PROPERTY_ASSIGNMENT_CONVERT','PROPERTY_INCIDENT_RESOLVE')) OR
  (NEW.event_type='COST_CORRECTED' AND r.command_type='PROPERTY_ASSET_COST_CORRECT') OR
  (NEW.event_type='CONDITION_CHANGED' AND r.command_type IN ('PROPERTY_ASSET_CONDITION','PROPERTY_ASSET_MOVE','PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN','PROPERTY_AUDIT_RECORD'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_asset_event e
 WHERE e.asset_id=NEW.asset_id) OR (NEW.event_type='CREATED') <> (NEW.sequence=1)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event sequence mismatch'; END IF;
SELECT a.revision INTO live_revision FROM property_asset a
 WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id;
IF EXISTS (SELECT 1 FROM property_asset_event e
 WHERE e.asset_id=NEW.asset_id AND e.sequence=NEW.sequence-1
 AND NOT IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = live_revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset has an event it never took'; END IF;
IF NOT EXISTS (SELECT 1 FROM property_asset a WHERE a.id=NEW.asset_id
 AND a.organization_id=NEW.organization_id AND IF(NEW.event_type='CREATED',
 NEW.status <=> a.status
 AND NEW.home_location_id <=> a.home_location_id
 AND NEW.location_id <=> a.location_id
 AND NEW.custodian_id <=> a.custodian_id
 AND NEW.responsible_id <=> a.responsible_id
 AND NEW.parent_id <=> a.parent_id
 AND NEW.acquisition_cost <=> a.acquisition_cost
 AND NEW.condition_id <=> a.condition_id
 AND IFNULL(json_length(NEW.snapshot) = 9, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.item_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.item_id')) = BINARY a.item_id, FALSE)
 AND IFNULL(IF(a.variant_id IS NULL, json_type(json_extract(NEW.snapshot,'$.variant_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.variant_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.variant_id')) = BINARY a.variant_id), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.asset_tag'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.asset_tag')) = BINARY a.asset_tag, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.serial_number'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.serial_number')) = BINARY a.serial_number, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.make'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.make')) = BINARY a.make, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.model_name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.model_name')) = BINARY a.model_name, FALSE)
 AND IFNULL(IF(a.barcode IS NULL, json_type(json_extract(NEW.snapshot,'$.barcode'))='NULL', json_type(json_extract(NEW.snapshot,'$.barcode'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.barcode')) = BINARY a.barcode), FALSE)
 AND IFNULL(IF(DATE_FORMAT(a.acquired_on,'%Y-%m-%d') IS NULL, json_type(json_extract(NEW.snapshot,'$.acquired_on'))='NULL', json_type(json_extract(NEW.snapshot,'$.acquired_on'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.acquired_on')) = BINARY DATE_FORMAT(a.acquired_on,'%Y-%m-%d')), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = a.revision, FALSE),
 IFNULL(json_length(NEW.snapshot) = 9, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.item_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.item_id')) = BINARY a.item_id, FALSE)
 AND IFNULL(IF(a.variant_id IS NULL, json_type(json_extract(NEW.snapshot,'$.variant_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.variant_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.variant_id')) = BINARY a.variant_id), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = a.revision + 1, FALSE)
 AND (NEW.event_type='UPDATED' OR (IFNULL(json_type(json_extract(NEW.snapshot,'$.asset_tag'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.asset_tag')) = BINARY a.asset_tag, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.serial_number'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.serial_number')) = BINARY a.serial_number, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.make'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.make')) = BINARY a.make, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.model_name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.model_name')) = BINARY a.model_name, FALSE)
 AND IFNULL(IF(a.barcode IS NULL, json_type(json_extract(NEW.snapshot,'$.barcode'))='NULL', json_type(json_extract(NEW.snapshot,'$.barcode'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.barcode')) = BINARY a.barcode), FALSE)
 AND IFNULL(IF(DATE_FORMAT(a.acquired_on,'%Y-%m-%d') IS NULL, json_type(json_extract(NEW.snapshot,'$.acquired_on'))='NULL', json_type(json_extract(NEW.snapshot,'$.acquired_on'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.acquired_on')) = BINARY DATE_FORMAT(a.acquired_on,'%Y-%m-%d')), FALSE)))
 AND (NEW.event_type<>'UPDATED' OR (IFNULL(json_type(json_extract(NEW.snapshot,'$.asset_tag')) IN ('STRING'), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.serial_number')) IN ('STRING'), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.make')) IN ('STRING'), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.model_name')) IN ('STRING'), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.barcode')) IN ('STRING','NULL'), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.acquired_on')) IN ('STRING','NULL'), FALSE)))
 AND (NEW.event_type IN ('STATUS_CHANGED') OR NEW.status <=> a.status)
 AND (NEW.event_type IN ('REHOMED') OR NEW.home_location_id <=> a.home_location_id)
 AND (NEW.event_type IN ('MOVED') OR NEW.location_id <=> a.location_id)
 AND (NEW.event_type IN ('CUSTODY_CHANGED') OR NEW.custodian_id <=> a.custodian_id)
 AND (NEW.event_type IN ('RESPONSIBILITY_CHANGED') OR NEW.responsible_id <=> a.responsible_id)
 AND (NEW.event_type IN ('ATTACHED', 'DETACHED') OR NEW.parent_id <=> a.parent_id)
 AND (NEW.event_type IN ('COST_CORRECTED') OR NEW.acquisition_cost <=> a.acquisition_cost)
 AND (NEW.event_type IN ('CONDITION_CHANGED') OR NEW.condition_id <=> a.condition_id)
 AND (NEW.event_type<>'CONDITION_CHANGED' OR (NEW.condition_id IS NOT NULL AND NOT (NEW.condition_id <=> a.condition_id)))
 AND (NEW.event_type<>'ATTACHED' OR (NEW.parent_id IS NOT NULL AND NOT (NEW.parent_id <=> a.parent_id)))
 AND (NEW.event_type<>'DETACHED' OR (NEW.parent_id IS NULL AND a.parent_id IS NOT NULL))
 AND (NEW.event_type NOT IN ('ATTACHED','DETACHED') OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND IFNULL(IF(NEW.parent_id IS NULL, json_type(json_extract(r.response_body,'$.parent_id'))='NULL', json_type(json_extract(r.response_body,'$.parent_id'))='STRING' AND BINARY json_unquote(json_extract(r.response_body,'$.parent_id')) = BINARY NEW.parent_id), FALSE)))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event does not match the asset'; END IF;
IF NEW.reason NOT REGEXP '[^[:space:]]' AND (NEW.event_type='COST_CORRECTED'
 OR (NEW.event_type='STATUS_CHANGED' AND (NEW.status='PERMANENTLY_ISSUED'
  OR (SELECT e.status FROM property_asset_event e WHERE e.asset_id=NEW.asset_id
   ORDER BY e.sequence DESC LIMIT 1)='PERMANENTLY_ISSUED')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset event needs a reason'; END IF;
SELECT r.command_type INTO command_kind FROM command_receipt r
 WHERE r.id=NEW.command_id;
IF NEW.event_type='STATUS_CHANGED' AND command_kind='PROPERTY_ASSET_STATUS'
 AND (NEW.status='PERMANENTLY_ISSUED' OR EXISTS (SELECT 1 FROM property_asset a
  WHERE a.id=NEW.asset_id AND a.status='PERMANENTLY_ISSUED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a permanent issue changes only through its assignment';
END IF;
IF NEW.event_type='STATUS_CHANGED' AND command_kind IN ('PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN','PROPERTY_ASSIGNMENT_CONVERT') AND NOT EXISTS (
 SELECT 1 FROM property_assignment_event x JOIN property_assignment g ON g.id=x.assignment_id
 JOIN property_asset a ON a.id=g.asset_id
 WHERE x.command_id=NEW.command_id AND g.asset_id=NEW.asset_id
 AND g.organization_id=NEW.organization_id AND IF(NEW.status='PERMANENTLY_ISSUED',
  x.event_type IN ('ASSIGNED','CONVERTED') AND x.kind='PERMANENT' AND a.status=x.prior_status,
  a.status='PERMANENTLY_ISSUED' AND NEW.status=x.prior_status
  AND (x.event_type='RETURNED' OR (x.event_type='CONVERTED' AND x.kind<>'PERMANENT'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment changes the status only to issue or end a permanent issue';
END IF;
IF NEW.event_type='CUSTODY_CHANGED' AND command_kind IN ('PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN') AND NOT EXISTS (
 SELECT 1 FROM property_assignment_event x JOIN property_assignment g ON g.id=x.assignment_id
 JOIN property_asset a ON a.id=g.asset_id
 WHERE x.command_id=NEW.command_id AND g.asset_id=NEW.asset_id
 AND g.organization_id=NEW.organization_id AND g.recipient_id IS NOT NULL
 AND IF(x.event_type='ASSIGNED', NEW.custodian_id <=> g.recipient_id,
  x.event_type='RETURNED' AND NEW.custodian_id IS NULL AND a.custodian_id <=> g.recipient_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment changes custody only to or from its recipient';
END IF;
IF NEW.event_type IN ('CREATED','CONDITION_CHANGED')
 AND NEW.condition_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_condition c
  WHERE c.id=NEW.condition_id AND c.organization_id=NEW.organization_id AND c.active)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an asset condition is an active value';
END IF;
IF NEW.event_type='CONDITION_CHANGED' AND EXISTS (SELECT 1 FROM property_asset a
 WHERE a.id=NEW.asset_id AND a.status IN ('RETIRED','WRITTEN_OFF'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a closed asset keeps its condition';
END IF;
IF NEW.event_type='CONDITION_CHANGED' AND command_kind='PROPERTY_ASSET_MOVE' AND NOT EXISTS (
 SELECT 1 FROM property_asset_event e WHERE e.command_id=NEW.command_id
 AND e.asset_id=NEW.asset_id AND e.event_type='MOVED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a move records the condition after the move';
END IF;
IF NEW.event_type='CONDITION_CHANGED' AND command_kind IN ('PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN')
 AND NOT EXISTS (
 SELECT 1 FROM property_assignment_event x JOIN property_assignment g ON g.id=x.assignment_id
 WHERE x.command_id=NEW.command_id AND g.asset_id=NEW.asset_id
 AND g.organization_id=NEW.organization_id
 AND x.event_type=IF(command_kind='PROPERTY_ASSIGNMENT_ASSIGN','ASSIGNED','RETURNED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment records the condition at issue or return';
END IF;
IF NEW.event_type='STATUS_CHANGED' AND command_kind='PROPERTY_ASSET_STATUS'
 AND NEW.status IN ('RETIRED','WRITTEN_OFF')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'retiring or writing off is an incident resolution';
END IF;
IF NEW.event_type='STATUS_CHANGED' AND command_kind='PROPERTY_INCIDENT_RESOLVE' AND NOT EXISTS (
 SELECT 1 FROM property_incident_event x JOIN property_incident i ON i.id=x.incident_id
 JOIN property_asset a ON a.id=i.asset_id
 WHERE x.command_id=NEW.command_id AND x.event_type='RESOLVED' AND i.asset_id=NEW.asset_id
 AND i.organization_id=NEW.organization_id AND i.status='RESOLVED'
 AND a.status IN ('IN_SERVICE','OUT_OF_SERVICE')
 AND BINARY NEW.reason = BINARY i.resolution_reason
 AND NEW.status <=> (CASE i.outcome WHEN 'AVAILABLE' THEN 'IN_SERVICE'
  WHEN 'UNAVAILABLE' THEN 'OUT_OF_SERVICE' WHEN 'RECOVERED' THEN i.recovered_status
  WHEN 'RETIRED' THEN 'RETIRED' WHEN 'WRITTEN_OFF' THEN 'WRITTEN_OFF' ELSE NULL END))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident changes the status only to its outcome';
END IF;
END""",
    "cya_property_asset_evt_update": "CREATE TRIGGER `cya_property_asset_evt_update` BEFORE UPDATE ON `property_asset_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_assignment_delete": "CREATE TRIGGER `cya_property_assignment_delete` BEFORE DELETE ON `property_assignment` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_assignment_bi": """CREATE TRIGGER `cya_property_assignment_bi` BEFORE INSERT ON `property_assignment`
FOR EACH ROW BEGIN
DECLARE cycle_hits INT DEFAULT 0;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('PROPERTY_ASSIGNMENT_ASSIGN')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.assignment_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM property_assignment_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment is written by its command'; END IF;
IF NEW.asset_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset a WHERE a.id=NEW.asset_id
 AND a.organization_id=NEW.organization_id AND a.home_location_id=NEW.home_location_id
 AND a.status IN ('IN_SERVICE','OUT_OF_SERVICE')
 AND (NEW.prior_status IS NULL OR a.status=NEW.prior_status))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment names an assignable asset at its home';
END IF;
IF NEW.asset_id IS NULL AND NOT EXISTS (SELECT 1 FROM catalog_item i
 WHERE i.id=NEW.item_id AND i.organization_id=NEW.organization_id
 AND i.kind='INVENTORY' AND i.tracking_mode='RETURNABLE'
 AND (NEW.variant_id IS NULL OR EXISTS (SELECT 1 FROM catalog_variant v
  WHERE v.id=NEW.variant_id AND v.item_id=i.id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a quantity assignment names a returnable item';
END IF;
IF EXISTS (SELECT 1 FROM property_assignment g WHERE g.asset_id=NEW.asset_id
 AND NOT EXISTS (SELECT 1 FROM property_assignment_event e
  WHERE e.assignment_id=g.id AND e.event_type='RETURNED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the asset already has an open assignment';
END IF;
IF NEW.target_asset_id IS NOT NULL THEN
 WITH RECURSIVE held (id) AS (
  SELECT NEW.target_asset_id
  UNION
  SELECT l.dst FROM held JOIN (SELECT p.id AS src, p.parent_id AS dst FROM property_asset p
  WHERE p.organization_id=NEW.organization_id AND p.parent_id IS NOT NULL
 UNION ALL
 SELECT h.asset_id, h.target_asset_id FROM property_assignment h
  WHERE h.organization_id=NEW.organization_id AND h.target_asset_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM property_assignment_event x
   WHERE x.assignment_id=h.id AND x.event_type='RETURNED')) l ON l.src=held.id)
 SELECT COUNT(*) INTO cycle_hits FROM held WHERE held.id=NEW.asset_id;
 IF cycle_hits > 0
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an assignment would make the asset part of itself';
 END IF;
END IF;
END""",
    "cya_property_assignment_update": "CREATE TRIGGER `cya_property_assignment_update` BEFORE UPDATE ON `property_assignment` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_assignment_evt_delete": "CREATE TRIGGER `cya_property_assignment_evt_delete` BEFORE DELETE ON `property_assignment_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_assignment_evt_bi": """CREATE TRIGGER `cya_property_assignment_evt_bi` BEFORE INSERT
ON `property_assignment_event`
FOR EACH ROW BEGIN
DECLARE prev_type VARCHAR(17) DEFAULT NULL;
DECLARE prev_kind VARCHAR(10) DEFAULT NULL;
DECLARE prev_expected DATE DEFAULT NULL;
DECLARE prev_overridden BOOL DEFAULT NULL;
DECLARE prev_prior VARCHAR(20) DEFAULT NULL;
DECLARE prev_out BIGINT DEFAULT NULL;
DECLARE prev_issued BIGINT DEFAULT NULL;
DECLARE subject_quantity BIGINT DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.assignment_id'))=NEW.assignment_id AND (
  (NEW.event_type='ASSIGNED' AND r.command_type='PROPERTY_ASSIGNMENT_ASSIGN') OR
  (NEW.event_type='RETURNED' AND r.command_type='PROPERTY_ASSIGNMENT_RETURN') OR
  (NEW.event_type='CONVERTED' AND r.command_type='PROPERTY_ASSIGNMENT_CONVERT') OR
  (NEW.event_type='POLICY_OVERRIDDEN' AND r.command_type='PROPERTY_ASSIGNMENT_OVERRIDE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id) OR (NEW.sequence = 1) <> (NEW.event_type = 'ASSIGNED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event sequence mismatch'; END IF;
SET prev_type = (SELECT e.event_type FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_kind = (SELECT e.kind FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_expected = (SELECT e.expected_return_on FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_overridden = (SELECT e.policy_overridden FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_prior = (SELECT e.prior_status FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_out = (SELECT e.outstanding_quantity FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET prev_issued = (SELECT e.issued_quantity FROM property_assignment_event e
 WHERE e.assignment_id=NEW.assignment_id ORDER BY e.sequence DESC LIMIT 1);
SET subject_quantity = (SELECT g.quantity FROM property_assignment g
 WHERE g.id=NEW.assignment_id);
IF prev_type = 'RETURNED' AND COALESCE(prev_out,0) + COALESCE(prev_issued,0) = 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a returned assignment does not change'; END IF;
IF NOT EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=NEW.assignment_id
 AND g.organization_id=NEW.organization_id
 AND IFNULL(json_length(NEW.snapshot) = 13, FALSE)
 AND IFNULL(IF(g.asset_id IS NULL, json_type(json_extract(NEW.snapshot,'$.asset_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.asset_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.asset_id')) = BINARY g.asset_id), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.home_location_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.home_location_id')) = BINARY g.home_location_id, FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.assignee_kind'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.assignee_kind')) = BINARY g.assignee_kind, FALSE)
 AND IFNULL(IF(g.recipient_id IS NULL, json_type(json_extract(NEW.snapshot,'$.recipient_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.recipient_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.recipient_id')) = BINARY g.recipient_id), FALSE)
 AND IFNULL(IF(g.vehicle_id IS NULL, json_type(json_extract(NEW.snapshot,'$.vehicle_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.vehicle_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.vehicle_id')) = BINARY g.vehicle_id), FALSE)
 AND IFNULL(json_type(json_extract(NEW.snapshot,'$.vehicle_text'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.vehicle_text')) = BINARY g.vehicle_text, FALSE)
 AND IFNULL(IF(g.location_id IS NULL, json_type(json_extract(NEW.snapshot,'$.location_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.location_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.location_id')) = BINARY g.location_id), FALSE)
 AND IFNULL(IF(g.target_asset_id IS NULL, json_type(json_extract(NEW.snapshot,'$.target_asset_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.target_asset_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.target_asset_id')) = BINARY g.target_asset_id), FALSE)
 AND IFNULL(IF(g.return_policy IS NULL, json_type(json_extract(NEW.snapshot,'$.return_policy'))='NULL', json_type(json_extract(NEW.snapshot,'$.return_policy'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.return_policy')) = BINARY g.return_policy), FALSE)
 AND IFNULL(IF(g.return_policy_days IS NULL, json_type(json_extract(NEW.snapshot,'$.return_policy_days'))='NULL', json_type(json_extract(NEW.snapshot,'$.return_policy_days'))='INTEGER' AND json_extract(NEW.snapshot,'$.return_policy_days') = g.return_policy_days), FALSE)
 AND IFNULL(IF(g.item_id IS NULL, json_type(json_extract(NEW.snapshot,'$.item_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.item_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.item_id')) = BINARY g.item_id), FALSE)
 AND IFNULL(IF(g.variant_id IS NULL, json_type(json_extract(NEW.snapshot,'$.variant_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.variant_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.variant_id')) = BINARY g.variant_id), FALSE)
 AND IFNULL(IF(g.quantity IS NULL, json_type(json_extract(NEW.snapshot,'$.quantity'))='NULL', json_type(json_extract(NEW.snapshot,'$.quantity'))='INTEGER' AND json_extract(NEW.snapshot,'$.quantity') = g.quantity), FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event does not match its assignment';
END IF;
IF NOT IFNULL(CASE NEW.event_type
 WHEN 'ASSIGNED' THEN EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=NEW.assignment_id
  AND g.kind=NEW.kind AND g.expected_return_on <=> NEW.expected_return_on
  AND g.policy_overridden <=> NEW.policy_overridden AND g.prior_status <=> NEW.prior_status
  AND BINARY g.override_reason = BINARY NEW.reason)
 WHEN 'RETURNED' THEN NEW.kind = prev_kind AND NEW.expected_return_on <=> prev_expected
  AND NEW.policy_overridden <=> prev_overridden AND NEW.prior_status <=> prev_prior
 WHEN 'CONVERTED' THEN subject_quantity IS NOT NULL
  OR (prev_kind = 'PERMANENT') <> (NEW.kind = 'PERMANENT')
  AND NEW.policy_overridden <=> prev_overridden
  AND IF(NEW.kind = 'PERMANENT',
   EXISTS (SELECT 1 FROM property_assignment g JOIN property_asset a ON a.id=g.asset_id
    WHERE g.id=NEW.assignment_id AND g.assignee_kind='RECIPIENT'
    AND a.status IN ('IN_SERVICE','OUT_OF_SERVICE') AND a.status <=> NEW.prior_status),
   NEW.prior_status <=> prev_prior)
 WHEN 'POLICY_OVERRIDDEN' THEN prev_kind <> 'PERMANENT' AND NEW.kind <> 'PERMANENT'
  AND NEW.policy_overridden AND NEW.prior_status <=> prev_prior
 ELSE FALSE END, FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event does not follow its assignment';
END IF;
IF NOT IFNULL(IF(subject_quantity IS NULL,
  NEW.quantity IS NULL AND NEW.outstanding_quantity IS NULL AND NEW.issued_quantity IS NULL,
  NEW.outstanding_quantity IS NOT NULL AND NEW.issued_quantity IS NOT NULL
  AND NEW.prior_status IS NULL AND CASE NEW.event_type
  WHEN 'ASSIGNED' THEN NEW.quantity = subject_quantity
   AND NEW.outstanding_quantity = IF(NEW.kind = 'PERMANENT', 0, subject_quantity)
   AND NEW.issued_quantity = IF(NEW.kind = 'PERMANENT', subject_quantity, 0)
   AND -(SELECT SUM(l.base_quantity) FROM ledger_line l
    JOIN ledger_transaction t ON t.id=l.ledger_transaction_id
    WHERE t.command_id=NEW.command_id AND t.transaction_type='PROPERTY_ASSIGN'
    AND l.property_assignment_id=NEW.assignment_id) = subject_quantity
  WHEN 'RETURNED' THEN NEW.quantity BETWEEN 1 AND prev_out + prev_issued
   AND NEW.outstanding_quantity = prev_out - LEAST(prev_out, NEW.quantity)
   AND NEW.issued_quantity = prev_issued - (NEW.quantity - LEAST(prev_out, NEW.quantity))
   AND (SELECT SUM(l.base_quantity) FROM ledger_line l
    JOIN ledger_transaction t ON t.id=l.ledger_transaction_id
    WHERE t.command_id=NEW.command_id AND t.transaction_type='PROPERTY_RETURN'
    AND l.property_assignment_id=NEW.assignment_id) = NEW.quantity
  WHEN 'CONVERTED' THEN NEW.quantity >= 1 AND NEW.policy_overridden <=> prev_overridden
   AND NOT EXISTS (SELECT 1 FROM ledger_transaction t WHERE t.command_id=NEW.command_id)
   AND ((NEW.issued_quantity = prev_issued + NEW.quantity
     AND NEW.outstanding_quantity = prev_out - NEW.quantity
     AND EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=NEW.assignment_id
      AND g.assignee_kind='RECIPIENT')
     AND IF(NEW.outstanding_quantity = 0,
      NEW.kind = 'PERMANENT' AND NEW.expected_return_on IS NULL,
      NEW.kind = prev_kind AND NEW.expected_return_on <=> prev_expected))
    OR (NEW.issued_quantity = prev_issued - NEW.quantity
     AND NEW.outstanding_quantity = prev_out + NEW.quantity AND NEW.kind <> 'PERMANENT'))
  WHEN 'POLICY_OVERRIDDEN' THEN NEW.quantity IS NULL AND prev_out > 0
   AND NEW.outstanding_quantity = prev_out AND NEW.issued_quantity = prev_issued
  ELSE FALSE END), FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assignment event quantities do not follow its assignment';
END IF;
END""",
    "cya_property_assignment_evt_update": "CREATE TRIGGER `cya_property_assignment_evt_update` BEFORE UPDATE ON `property_assignment_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_bd": "CREATE TRIGGER `cya_prop_audit_bd` BEFORE DELETE ON `property_audit` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audits are never deleted'",
    "cya_prop_audit_bi": """CREATE TRIGGER `cya_prop_audit_bi` BEFORE INSERT ON `property_audit`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='PROPERTY_AUDIT_OPEN' AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.audit_id'))=NEW.id
 AND r.actor_user_id=NEW.opened_by_id AND r.recorded_at=NEW.opened_at AND NOT EXISTS (SELECT 1 FROM property_audit_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit is opened only by its command';
END IF;
IF NEW.status <> 'OPEN' OR NEW.revision <> 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit opens open at revision 1';
END IF;
IF NEW.schedule_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_audit_schedule s
 WHERE s.id=NEW.schedule_id AND s.organization_id=NEW.organization_id AND s.active
 AND s.home_location_id <=> NEW.home_location_id AND s.location_id <=> NEW.location_id AND s.vehicle_id <=> NEW.vehicle_id AND s.custodian_id <=> NEW.custodian_id AND s.responsible_id <=> NEW.responsible_id AND BINARY s.category = BINARY NEW.category AND BINARY s.vehicle_text = BINARY NEW.vehicle_text)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit from a schedule has its scope';
END IF;
END""",
    "cya_prop_audit_bu": """CREATE TRIGGER `cya_prop_audit_bu` BEFORE UPDATE ON `property_audit`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('PROPERTY_AUDIT_FINISH','PROPERTY_AUDIT_CANCEL','PROPERTY_AUDIT_RECONCILE_FINDING') AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.audit_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM property_audit_event e WHERE e.command_id=r.id)
 AND ((OLD.status='OPEN' AND NEW.status IN ('FINISHED','RECONCILED') AND r.command_type='PROPERTY_AUDIT_FINISH'
   AND r.actor_user_id <=> NEW.finished_by_id AND r.recorded_at <=> NEW.finished_at)
  OR (OLD.status='OPEN' AND NEW.status='CANCELLED' AND r.command_type='PROPERTY_AUDIT_CANCEL'
   AND r.actor_user_id <=> NEW.cancelled_by_id AND r.recorded_at <=> NEW.cancelled_at)
  OR (OLD.status='FINISHED' AND NEW.status IN ('FINISHED','RECONCILED')
   AND r.command_type='PROPERTY_AUDIT_RECONCILE_FINDING' AND NEW.finished_by_id <=> OLD.finished_by_id
   AND NEW.finished_at <=> OLD.finished_at)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit changes only by its commands';
END IF;
IF (NEW.status='RECONCILED' AND EXISTS (SELECT 1 FROM property_audit_finding f WHERE f.audit_id=NEW.id AND f.kind<>'FOUND_OK' AND NOT EXISTS (SELECT 1 FROM property_audit_finding z WHERE z.replaces_id=f.id) AND NOT EXISTS (SELECT 1 FROM property_audit_resolution q WHERE q.finding_id=f.id))) OR (NEW.status='FINISHED' AND NOT EXISTS (SELECT 1 FROM property_audit_finding f WHERE f.audit_id=NEW.id AND f.kind<>'FOUND_OK' AND NOT EXISTS (SELECT 1 FROM property_audit_finding z WHERE z.replaces_id=f.id) AND NOT EXISTS (SELECT 1 FROM property_audit_resolution q WHERE q.finding_id=f.id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit is reconciled once each finding is';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.home_location_id <=> OLD.home_location_id AND NEW.location_id <=> OLD.location_id AND NEW.vehicle_id <=> OLD.vehicle_id AND NEW.custodian_id <=> OLD.custodian_id AND NEW.responsible_id <=> OLD.responsible_id AND BINARY NEW.category = BINARY OLD.category AND BINARY NEW.vehicle_text = BINARY OLD.vehicle_text)
 OR NOT (NEW.schedule_id <=> OLD.schedule_id) OR NOT (NEW.due_on <=> OLD.due_on)
 OR NOT (BINARY NEW.title <=> BINARY OLD.title)
 OR NOT (NEW.opened_by_id <=> OLD.opened_by_id) OR NOT (NEW.opened_at <=> OLD.opened_at)
 OR NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an audit keeps its scope and opening';
END IF;
END""",
    "cya_prop_audit_evt_bd": "CREATE TRIGGER `cya_prop_audit_evt_bd` BEFORE DELETE ON `property_audit_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_evt_bi": """CREATE TRIGGER `cya_prop_audit_evt_bi` BEFORE INSERT ON `property_audit_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('PROPERTY_AUDIT_OPEN','PROPERTY_AUDIT_RECORD','PROPERTY_AUDIT_FINISH','PROPERTY_AUDIT_CANCEL','PROPERTY_AUDIT_RECONCILE_FINDING')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.audit_id'))=NEW.audit_id AND ((NEW.event_type='OPENED' AND r.command_type='PROPERTY_AUDIT_OPEN') OR (NEW.event_type='FINDINGS_RECORDED' AND r.command_type='PROPERTY_AUDIT_RECORD') OR (NEW.event_type='FINISHED' AND r.command_type='PROPERTY_AUDIT_FINISH') OR (NEW.event_type='CANCELLED' AND r.command_type='PROPERTY_AUDIT_CANCEL') OR (NEW.event_type='FINDING_RECONCILED' AND r.command_type='PROPERTY_AUDIT_RECONCILE_FINDING')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_audit_event e
 WHERE e.audit_id=NEW.audit_id) OR (NEW.event_type='OPENED') <> (NEW.sequence=1)
 OR NOT EXISTS (SELECT 1 FROM property_audit a WHERE a.id=NEW.audit_id
  AND a.organization_id=NEW.organization_id
  AND IFNULL(json_type(NEW.snapshot)='OBJECT', FALSE)
  AND IFNULL(json_unquote(json_extract(NEW.snapshot,'$.status')) = a.status, FALSE)
  AND IFNULL(json_extract(NEW.snapshot,'$.revision') = a.revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit event does not match its audit';
END IF;
END""",
    "cya_prop_audit_evt_bu": "CREATE TRIGGER `cya_prop_audit_evt_bu` BEFORE UPDATE ON `property_audit_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_exp_bd": "CREATE TRIGGER `cya_prop_audit_exp_bd` BEFORE DELETE ON `property_audit_expected` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_exp_bi": """CREATE TRIGGER `cya_prop_audit_exp_bi` BEFORE INSERT ON `property_audit_expected`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM property_audit a JOIN command_receipt r
  ON r.organization_id=a.organization_id AND r.command_type='PROPERTY_AUDIT_OPEN'
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.audit_id'))=a.id AND NOT EXISTS (SELECT 1 FROM property_audit_event e WHERE e.command_id=r.id)
 WHERE a.id=NEW.audit_id AND a.organization_id=NEW.organization_id AND a.status='OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'expected entries are captured by the opening';
END IF;
IF NEW.entry_number <> (SELECT COALESCE(MAX(x.entry_number),0)+1 FROM property_audit_expected x
 WHERE x.audit_id=NEW.audit_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'expected entry number mismatch'; END IF;
IF (NEW.asset_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset s
  WHERE s.id=NEW.asset_id AND s.organization_id=NEW.organization_id
  AND s.status IN ('IN_SERVICE','OUT_OF_SERVICE') AND s.home_location_id=NEW.home_location_id
  AND s.item_id=NEW.item_id AND s.variant_id <=> NEW.variant_id
  AND s.location_id <=> NEW.location_id AND s.custodian_id <=> NEW.custodian_id
  AND s.responsible_id <=> NEW.responsible_id))
 OR (NEW.assignment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_assignment g
  WHERE g.id=NEW.assignment_id AND g.organization_id=NEW.organization_id AND g.asset_id IS NULL
  AND g.kind IN ('TEMPORARY','INDEFINITE') AND g.home_location_id=NEW.home_location_id
  AND g.item_id=NEW.item_id AND g.variant_id <=> NEW.variant_id
  AND g.location_id <=> NEW.location_id AND g.recipient_id <=> NEW.custodian_id
  AND g.vehicle_id <=> NEW.vehicle_id AND BINARY g.vehicle_text = BINARY NEW.vehicle_text
  AND NEW.responsible_id IS NULL))
 OR (NEW.open_assignment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_assignment g
  WHERE g.id=NEW.open_assignment_id AND g.asset_id <=> NEW.asset_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an expected entry matches its record';
END IF;
END""",
    "cya_prop_audit_exp_bu": "CREATE TRIGGER `cya_prop_audit_exp_bu` BEFORE UPDATE ON `property_audit_expected` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_fnd_bd": "CREATE TRIGGER `cya_prop_audit_fnd_bd` BEFORE DELETE ON `property_audit_finding` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_fnd_bi": """CREATE TRIGGER `cya_prop_audit_fnd_bi` BEFORE INSERT ON `property_audit_finding`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('PROPERTY_AUDIT_RECORD','PROPERTY_AUDIT_FINISH')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.audit_id'))=NEW.audit_id AND NOT EXISTS (SELECT 1 FROM property_audit_event e WHERE e.command_id=r.id)
 AND (NEW.kind='MISSING') = (r.command_type='PROPERTY_AUDIT_FINISH'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finding is written only by its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_audit a WHERE a.id=NEW.audit_id
 AND a.organization_id=NEW.organization_id AND a.status='OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'findings are recorded on an open audit';
END IF;
IF NEW.finding_number <> (SELECT COALESCE(MAX(x.finding_number),0)+1
 FROM property_audit_finding x WHERE x.audit_id=NEW.audit_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'finding number mismatch'; END IF;
IF (NEW.expected_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_audit_expected x
  WHERE x.id=NEW.expected_id AND x.audit_id=NEW.audit_id AND x.asset_id <=> NEW.asset_id
  AND x.assignment_id <=> NEW.assignment_id))
 OR (NEW.expected_id IS NULL AND EXISTS (SELECT 1 FROM property_audit_expected x
  WHERE x.audit_id=NEW.audit_id AND x.asset_id <=> NEW.asset_id
  AND x.assignment_id <=> NEW.assignment_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finding names its expected entry';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_asset s WHERE s.id=NEW.asset_id
  AND s.organization_id=NEW.organization_id AND s.home_location_id=NEW.home_location_id)
 AND NOT EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=NEW.assignment_id
  AND g.organization_id=NEW.organization_id AND g.asset_id IS NULL
  AND g.home_location_id=NEW.home_location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finding is at its subject home location';
END IF;
IF NEW.replaces_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_audit_finding f
 WHERE f.id=NEW.replaces_id AND f.audit_id=NEW.audit_id AND f.asset_id <=> NEW.asset_id
 AND f.assignment_id <=> NEW.assignment_id AND NOT EXISTS (SELECT 1 FROM property_audit_finding z WHERE z.replaces_id=f.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a finding replaces a current one of its subject';
END IF;
IF NEW.condition_event_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset_event v
 WHERE v.id=NEW.condition_event_id AND v.command_id=NEW.command_id
 AND v.asset_id=NEW.asset_id AND v.event_type='CONDITION_CHANGED'
 AND v.condition_id <=> NEW.condition_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recorded condition is its asset event';
END IF;
END""",
    "cya_prop_audit_fnd_bu": "CREATE TRIGGER `cya_prop_audit_fnd_bu` BEFORE UPDATE ON `property_audit_finding` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_res_bd": "CREATE TRIGGER `cya_prop_audit_res_bd` BEFORE DELETE ON `property_audit_resolution` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_res_bi": """CREATE TRIGGER `cya_prop_audit_res_bi` BEFORE INSERT ON `property_audit_resolution`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='PROPERTY_AUDIT_RECONCILE_FINDING'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.audit_id'))=NEW.audit_id AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.finding_id'))=NEW.finding_id
 AND NOT EXISTS (SELECT 1 FROM property_audit_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a resolution is written only by its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_audit_finding f JOIN property_audit a ON a.id=f.audit_id
 WHERE f.id=NEW.finding_id AND f.audit_id=NEW.audit_id AND a.status='FINISHED'
 AND f.kind<>'FOUND_OK' AND NOT EXISTS (SELECT 1 FROM property_audit_finding z WHERE z.replaces_id=f.id))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'a resolution is of a current finding of a finished audit';
END IF;
IF (NEW.asset_event_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset_event v
  JOIN property_audit_finding f ON f.id=NEW.finding_id
  WHERE v.id=NEW.asset_event_id AND v.asset_id=f.asset_id))
 OR (NEW.assignment_event_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_assignment_event v
  JOIN property_assignment g ON g.id=v.assignment_id
  JOIN property_audit_finding f ON f.id=NEW.finding_id
  WHERE v.id=NEW.assignment_event_id AND (g.id=f.assignment_id OR g.asset_id=f.asset_id)))
 OR (NEW.incident_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_incident i
  JOIN property_audit_finding f ON f.id=NEW.finding_id
  WHERE i.id=NEW.incident_id AND (i.asset_id=f.asset_id OR i.assignment_id=f.assignment_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a resolution links a record of its subject';
END IF;
END""",
    "cya_prop_audit_res_bu": "CREATE TRIGGER `cya_prop_audit_res_bu` BEFORE UPDATE ON `property_audit_resolution` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_sched_bd": "CREATE TRIGGER `cya_prop_audit_sched_bd` BEFORE DELETE ON `property_audit_schedule` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'schedules are never deleted'",
    "cya_prop_audit_sched_bi": """CREATE TRIGGER `cya_prop_audit_sched_bi` BEFORE INSERT ON `property_audit_schedule`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='PROPERTY_AUDIT_SCHEDULE_SET' AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.schedule_id'))=NEW.id
 AND r.actor_user_id=NEW.created_by_id AND r.recorded_at=NEW.created_at
 AND NOT EXISTS (SELECT 1 FROM property_audit_schedule_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a schedule is set only by its command';
END IF;
IF NEW.revision <> 1 OR NOT NEW.active
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a schedule starts active at revision 1';
END IF;
END""",
    "cya_prop_audit_sched_bu": """CREATE TRIGGER `cya_prop_audit_sched_bu` BEFORE UPDATE ON `property_audit_schedule`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('PROPERTY_AUDIT_SCHEDULE_SET','PROPERTY_AUDIT_SCHEDULE_STOP') AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.schedule_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM property_audit_schedule_event e WHERE e.command_id=r.id)
 AND (r.command_type='PROPERTY_AUDIT_SCHEDULE_SET') = (NEW.active <=> TRUE)
 AND (r.command_type='PROPERTY_AUDIT_SCHEDULE_SET' OR OLD.active))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a schedule changes only by its commands';
END IF;
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.home_location_id <=> OLD.home_location_id AND NEW.location_id <=> OLD.location_id AND NEW.vehicle_id <=> OLD.vehicle_id AND NEW.custodian_id <=> OLD.custodian_id AND NEW.responsible_id <=> OLD.responsible_id AND BINARY NEW.category = BINARY OLD.category AND BINARY NEW.vehicle_text = BINARY OLD.vehicle_text)
 OR NOT (NEW.created_by_id <=> OLD.created_by_id) OR NOT (NEW.created_at <=> OLD.created_at)
 OR NEW.revision <> OLD.revision + 1
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a schedule keeps its scope and creation';
END IF;
END""",
    "cya_prop_audit_sevt_bd": "CREATE TRIGGER `cya_prop_audit_sevt_bd` BEFORE DELETE ON `property_audit_schedule_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_prop_audit_sevt_bi": """CREATE TRIGGER `cya_prop_audit_sevt_bi` BEFORE INSERT ON `property_audit_schedule_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('PROPERTY_AUDIT_SCHEDULE_SET','PROPERTY_AUDIT_SCHEDULE_STOP')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.schedule_id'))=NEW.schedule_id
 AND (NEW.event_type='SET') = (r.command_type='PROPERTY_AUDIT_SCHEDULE_SET'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'schedule event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_audit_schedule_event e
 WHERE e.schedule_id=NEW.schedule_id)
 OR NOT EXISTS (SELECT 1 FROM property_audit_schedule s WHERE s.id=NEW.schedule_id
  AND s.organization_id=NEW.organization_id AND s.active = (NEW.event_type='SET'))
 OR NOT IFNULL(json_type(NEW.snapshot)='OBJECT', FALSE)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'schedule event does not match its schedule';
END IF;
END""",
    "cya_prop_audit_sevt_bu": "CREATE TRIGGER `cya_prop_audit_sevt_bu` BEFORE UPDATE ON `property_audit_schedule_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_condition_bd": "CREATE TRIGGER `cya_property_condition_bd` BEFORE DELETE ON `property_condition` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'property conditions are never deleted'",
    "cya_property_condition_bi": """CREATE TRIGGER `cya_property_condition_bi`
BEFORE INSERT ON `property_condition`
FOR EACH ROW BEGIN
IF NEW.seed_key IS NULL THEN
 IF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT EXISTS (
  SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
   AND r.command_type='PROPERTY_CONDITION_CREATE'
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.condition_id'))=NEW.id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new property condition needs its command';
 END IF;
ELSEIF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT ((BINARY NEW.seed_key = BINARY 'GOOD' AND BINARY NEW.name = BINARY 'Good' AND BINARY NEW.name_key = BINARY 'good' AND NEW.sort_order = 10) OR (BINARY NEW.seed_key = BINARY 'FAIR' AND BINARY NEW.name = BINARY 'Fair' AND BINARY NEW.name_key = BINARY 'fair' AND NEW.sort_order = 20) OR (BINARY NEW.seed_key = BINARY 'DAMAGED' AND BINARY NEW.name = BINARY 'Damaged' AND BINARY NEW.name_key = BINARY 'damaged' AND NEW.sort_order = 30) OR (BINARY NEW.seed_key = BINARY 'UNSERVICEABLE' AND BINARY NEW.name = BINARY 'Unserviceable' AND BINARY NEW.name_key = BINARY 'unserviceable' AND NEW.sort_order = 40))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a seeded property condition must be its default';
END IF;
END""",
    "cya_property_condition_bu": """CREATE TRIGGER `cya_property_condition_bu`
BEFORE UPDATE ON `property_condition`
FOR EACH ROW BEGIN
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (BINARY NEW.seed_key <=> BINARY OLD.seed_key)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'property condition identity is fixed'; END IF;
IF NOT (BINARY NEW.name <=> BINARY OLD.name)
 OR NOT (BINARY NEW.name_key <=> BINARY OLD.name_key)
 OR NOT (NEW.sort_order <=> OLD.sort_order) OR NOT (NEW.active <=> OLD.active)
 OR NOT (NEW.revision <=> OLD.revision) THEN
 IF NOT (NEW.revision <=> OLD.revision + 1) OR NOT EXISTS (
  SELECT 1 FROM property_condition_event e
  WHERE e.condition_id=NEW.id AND e.organization_id=NEW.organization_id
   AND e.sequence=(SELECT MAX(m.sequence) FROM property_condition_event m
    WHERE m.condition_id=NEW.id)
   AND IFNULL(json_length(e.snapshot) = 6, FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.name')) = BINARY NEW.name, FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.name_key')) = BINARY NEW.name_key, FALSE)
   AND IFNULL(IF(NEW.seed_key IS NULL, json_type(json_extract(e.snapshot,'$.seed_key'))='NULL', json_type(json_extract(e.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.seed_key')) = BINARY NEW.seed_key), FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.sort_order'))='INTEGER' AND json_extract(e.snapshot,'$.sort_order') = NEW.sort_order, FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(e.snapshot,'$.active')) = BINARY IF(NEW.active,'true','false'), FALSE)
   AND IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = NEW.revision, FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'property condition change needs its event';
 END IF;
END IF;
END""",
    "cya_property_condition_evt_delete": "CREATE TRIGGER `cya_property_condition_evt_delete` BEFORE DELETE ON `property_condition_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_condition_evt_bi": """CREATE TRIGGER `cya_property_condition_evt_bi`
BEFORE INSERT ON `property_condition_event`
FOR EACH ROW BEGIN
DECLARE live_revision INT UNSIGNED DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.condition_id'))=NEW.condition_id AND (
  (NEW.event_type='CREATED' AND r.command_type='PROPERTY_CONDITION_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='PROPERTY_CONDITION_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED')
   AND r.command_type='PROPERTY_CONDITION_SET_ACTIVE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'property condition event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1
 FROM property_condition_event e WHERE e.condition_id=NEW.condition_id)
 OR (NEW.sequence = 1 AND NEW.event_type <> 'CREATED'
  AND (SELECT seed_key FROM property_condition r
   WHERE r.id=NEW.condition_id) IS NULL)
 OR (NEW.sequence > 1 AND NEW.event_type = 'CREATED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'property condition event sequence mismatch';
END IF;
SELECT r.revision INTO live_revision FROM property_condition r
 WHERE r.id=NEW.condition_id AND r.organization_id=NEW.organization_id;
IF EXISTS (SELECT 1 FROM property_condition_event e
 WHERE e.condition_id=NEW.condition_id AND e.sequence=NEW.sequence-1
 AND NOT IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = live_revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'property condition has an event it never took';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_condition r
 WHERE r.id=NEW.condition_id AND r.organization_id=NEW.organization_id AND (CASE NEW.event_type
 WHEN 'CREATED' THEN IFNULL(json_length(NEW.snapshot) = 6, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY r.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name_key')) = BINARY r.name_key, FALSE) AND IFNULL(IF(r.seed_key IS NULL, json_type(json_extract(NEW.snapshot,'$.seed_key'))='NULL', json_type(json_extract(NEW.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.seed_key')) = BINARY r.seed_key), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = r.sort_order, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(r.active,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = r.revision, FALSE)
 WHEN 'UPDATED' THEN IFNULL(json_length(NEW.snapshot) = 6, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING', FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING', FALSE) AND IFNULL(IF(r.seed_key IS NULL, json_type(json_extract(NEW.snapshot,'$.seed_key'))='NULL', json_type(json_extract(NEW.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.seed_key')) = BINARY r.seed_key), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER', FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(r.active,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = r.revision + 1, FALSE)
 WHEN 'DEACTIVATED' THEN IFNULL(json_length(NEW.snapshot) = 6, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY r.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name_key')) = BINARY r.name_key, FALSE) AND IFNULL(IF(r.seed_key IS NULL, json_type(json_extract(NEW.snapshot,'$.seed_key'))='NULL', json_type(json_extract(NEW.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.seed_key')) = BINARY r.seed_key), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = r.sort_order, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(FALSE,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = r.revision + 1, FALSE)
 WHEN 'REACTIVATED' THEN IFNULL(json_length(NEW.snapshot) = 6, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY r.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name_key')) = BINARY r.name_key, FALSE) AND IFNULL(IF(r.seed_key IS NULL, json_type(json_extract(NEW.snapshot,'$.seed_key'))='NULL', json_type(json_extract(NEW.snapshot,'$.seed_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.seed_key')) = BINARY r.seed_key), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = r.sort_order, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(TRUE,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = r.revision + 1, FALSE)
 ELSE FALSE END))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'property condition event does not match its row';
END IF;
END""",
    "cya_property_condition_evt_update": "CREATE TRIGGER `cya_property_condition_evt_update` BEFORE UPDATE ON `property_condition_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_incident_bd": "CREATE TRIGGER `cya_property_incident_bd` BEFORE DELETE ON `property_incident` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incidents are never deleted'",
    "cya_property_incident_bi": """CREATE TRIGGER `cya_property_incident_bi` BEFORE INSERT ON `property_incident`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type IN ('PROPERTY_INCIDENT_REPORT')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.incident_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM property_incident_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident is reported by its command'; END IF;
IF NOT (NEW.revision <=> 1) OR NOT (NEW.status <=> 'OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new incident is open'; END IF;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='PROPERTY_INCIDENT_REPORT' AND r.actor_user_id=NEW.reported_by_id
 AND r.recorded_at=NEW.reported_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.incident_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident is reported by its actor at its instant';
END IF;
IF NEW.assignment_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_assignment g
 WHERE g.id=NEW.assignment_id AND g.organization_id=NEW.organization_id
 AND g.asset_id <=> NEW.asset_id AND NOT EXISTS (SELECT 1 FROM property_assignment_event x WHERE x.assignment_id=g.id AND x.event_type='RETURNED' AND (x.outstanding_quantity IS NULL OR (x.outstanding_quantity=0 AND x.issued_quantity=0))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident names an open assignment of its subject';
END IF;
IF NEW.asset_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM property_asset a
 WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id
 AND a.status NOT IN ('RETIRED','WRITTEN_OFF'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a closed asset takes no new incident';
END IF;
IF NEW.reported_condition_id IS NOT NULL AND (NEW.asset_id IS NULL OR NOT EXISTS (
 SELECT 1 FROM property_condition c WHERE c.id=NEW.reported_condition_id
 AND c.organization_id=NEW.organization_id AND c.active))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a reported condition is an active value of an asset';
END IF;
END""",
    "cya_property_incident_bu": """CREATE TRIGGER `cya_property_incident_bu` BEFORE UPDATE
ON `property_incident`
FOR EACH ROW BEGIN
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.asset_id <=> OLD.asset_id) OR NOT (NEW.assignment_id <=> OLD.assignment_id)
 OR NOT (BINARY NEW.kind <=> BINARY OLD.kind)
 OR NOT (BINARY NEW.description <=> BINARY OLD.description)
 OR NOT (NEW.reported_condition_id <=> OLD.reported_condition_id)
 OR NOT (NEW.reported_by_id <=> OLD.reported_by_id) OR NOT (NEW.reported_at <=> OLD.reported_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident report is fixed'; END IF;
IF NOT (OLD.status <=> 'OPEN') OR NOT (NEW.status <=> 'RESOLVED')
 OR NOT (NEW.revision <=> OLD.revision + 1)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident is resolved once'; END IF;
IF NOT EXISTS (SELECT 1 FROM property_incident_event e WHERE e.incident_id=NEW.id
 AND e.organization_id=NEW.organization_id AND e.event_type='RESOLVED'
 AND e.actor_user_id <=> NEW.resolved_by_id AND e.recorded_at <=> NEW.resolved_at
 AND IFNULL(json_length(e.snapshot) = 10, FALSE) AND IFNULL(IF(NEW.asset_id IS NULL, json_type(json_extract(e.snapshot,'$.asset_id'))='NULL', json_type(json_extract(e.snapshot,'$.asset_id'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.asset_id')) = BINARY NEW.asset_id), FALSE) AND IFNULL(IF(NEW.assignment_id IS NULL, json_type(json_extract(e.snapshot,'$.assignment_id'))='NULL', json_type(json_extract(e.snapshot,'$.assignment_id'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.assignment_id')) = BINARY NEW.assignment_id), FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.kind'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.kind')) = BINARY NEW.kind, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.description'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.description')) = BINARY NEW.description, FALSE) AND IFNULL(IF(NEW.reported_condition_id IS NULL, json_type(json_extract(e.snapshot,'$.reported_condition_id'))='NULL', json_type(json_extract(e.snapshot,'$.reported_condition_id'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.reported_condition_id')) = BINARY NEW.reported_condition_id), FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.status'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.status')) = BINARY NEW.status, FALSE) AND IFNULL(IF(NEW.outcome IS NULL, json_type(json_extract(e.snapshot,'$.outcome'))='NULL', json_type(json_extract(e.snapshot,'$.outcome'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.outcome')) = BINARY NEW.outcome), FALSE) AND IFNULL(IF(NEW.recovered_status IS NULL, json_type(json_extract(e.snapshot,'$.recovered_status'))='NULL', json_type(json_extract(e.snapshot,'$.recovered_status'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.recovered_status')) = BINARY NEW.recovered_status), FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.resolution_reason'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.resolution_reason')) = BINARY NEW.resolution_reason, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = NEW.revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident resolution needs its event';
END IF;
IF NOT (NEW.outcome <=> 'RECORDED') AND NOT EXISTS (SELECT 1 FROM property_asset a
 WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id
 AND a.status IN ('IN_SERVICE','OUT_OF_SERVICE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a recorded outcome for this incident';
END IF;
END""",
    "cya_property_incident_evt_delete": "CREATE TRIGGER `cya_property_incident_evt_delete` BEFORE DELETE ON `property_incident_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_incident_evt_bi": """CREATE TRIGGER `cya_property_incident_evt_bi` BEFORE INSERT
ON `property_incident_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.incident_id'))=NEW.incident_id AND (
  (NEW.event_type='REPORTED' AND r.command_type='PROPERTY_INCIDENT_REPORT') OR
  (NEW.event_type='RESOLVED' AND r.command_type='PROPERTY_INCIDENT_RESOLVE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_incident_event e
 WHERE e.incident_id=NEW.incident_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM property_incident i WHERE i.id=NEW.incident_id
 AND i.organization_id=NEW.organization_id AND i.status='OPEN' AND IF(NEW.event_type='REPORTED',
  i.reported_by_id <=> NEW.actor_user_id AND i.reported_at <=> NEW.recorded_at
  AND IFNULL(json_length(NEW.snapshot) = 10, FALSE) AND IFNULL(IF(i.asset_id IS NULL, json_type(json_extract(NEW.snapshot,'$.asset_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.asset_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.asset_id')) = BINARY i.asset_id), FALSE) AND IFNULL(IF(i.assignment_id IS NULL, json_type(json_extract(NEW.snapshot,'$.assignment_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.assignment_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.assignment_id')) = BINARY i.assignment_id), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.kind'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.kind')) = BINARY i.kind, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.description'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.description')) = BINARY i.description, FALSE) AND IFNULL(IF(i.reported_condition_id IS NULL, json_type(json_extract(NEW.snapshot,'$.reported_condition_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.reported_condition_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.reported_condition_id')) = BINARY i.reported_condition_id), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.status'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.status')) = BINARY i.status, FALSE) AND IFNULL(IF(i.outcome IS NULL, json_type(json_extract(NEW.snapshot,'$.outcome'))='NULL', json_type(json_extract(NEW.snapshot,'$.outcome'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.outcome')) = BINARY i.outcome), FALSE) AND IFNULL(IF(i.recovered_status IS NULL, json_type(json_extract(NEW.snapshot,'$.recovered_status'))='NULL', json_type(json_extract(NEW.snapshot,'$.recovered_status'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.recovered_status')) = BINARY i.recovered_status), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.resolution_reason'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.resolution_reason')) = BINARY i.resolution_reason, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = i.revision, FALSE),
  IFNULL(json_length(NEW.snapshot) = 10, FALSE) AND IFNULL(IF(i.asset_id IS NULL, json_type(json_extract(NEW.snapshot,'$.asset_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.asset_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.asset_id')) = BINARY i.asset_id), FALSE) AND IFNULL(IF(i.assignment_id IS NULL, json_type(json_extract(NEW.snapshot,'$.assignment_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.assignment_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.assignment_id')) = BINARY i.assignment_id), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.kind'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.kind')) = BINARY i.kind, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.description'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.description')) = BINARY i.description, FALSE) AND IFNULL(IF(i.reported_condition_id IS NULL, json_type(json_extract(NEW.snapshot,'$.reported_condition_id'))='NULL', json_type(json_extract(NEW.snapshot,'$.reported_condition_id'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.reported_condition_id')) = BINARY i.reported_condition_id), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.status'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.status')) = BINARY 'RESOLVED', FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.outcome'))='STRING', FALSE) AND json_unquote(json_extract(NEW.snapshot,'$.outcome')) IN ('AVAILABLE','UNAVAILABLE','RECOVERED','RETIRED','WRITTEN_OFF','RECORDED') AND IF(json_unquote(json_extract(NEW.snapshot,'$.outcome'))='RECOVERED', i.kind='LOSS' AND IFNULL(json_type(json_extract(NEW.snapshot,'$.recovered_status'))='STRING', FALSE) AND json_unquote(json_extract(NEW.snapshot,'$.recovered_status')) IN ('IN_SERVICE','OUT_OF_SERVICE'), IFNULL(json_type(json_extract(NEW.snapshot,'$.recovered_status'))='NULL', FALSE)) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.resolution_reason'))='STRING', FALSE) AND (json_unquote(json_extract(NEW.snapshot,'$.outcome')) NOT IN ('RETIRED','WRITTEN_OFF','RECORDED') OR json_unquote(json_extract(NEW.snapshot,'$.resolution_reason')) REGEXP '[^[:space:]]') AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = i.revision + 1, FALSE)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident event does not match its incident';
END IF;
END""",
    "cya_property_incident_evt_update": "CREATE TRIGGER `cya_property_incident_evt_update` BEFORE UPDATE ON `property_incident_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_incident_file_delete": "CREATE TRIGGER `cya_property_incident_file_delete` BEFORE DELETE ON `property_incident_file` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_incident_file_bi": """CREATE TRIGGER `cya_property_incident_file_bi` BEFORE INSERT
ON `property_incident_file`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND r.command_type='PROPERTY_INCIDENT_FILE_ADD'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.incident_id'))=NEW.incident_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.file_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file attribution mismatch';
END IF;
IF NOT EXISTS (SELECT 1 FROM stored_file s WHERE s.id=NEW.stored_file_id
 AND s.organization_id=NEW.organization_id AND s.command_id=NEW.command_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident file is the stored file its command wrote';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_incident i WHERE i.id=NEW.incident_id
 AND i.organization_id=NEW.organization_id AND i.status='OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'files are added to an open incident';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(f.sequence),0)+1 FROM property_incident_file f
 WHERE f.incident_id=NEW.incident_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file sequence mismatch'; END IF;
IF (SELECT COUNT(*) FROM property_incident_file f WHERE f.incident_id=NEW.incident_id
 AND NOT EXISTS (SELECT 1 FROM property_incident_file_event x WHERE x.file_id=f.id AND x.event_type='REMOVE')) >= 10
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident holds at most ten files';
END IF;
END""",
    "cya_property_incident_file_update": "CREATE TRIGGER `cya_property_incident_file_update` BEFORE UPDATE ON `property_incident_file` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_incident_fevt_delete": "CREATE TRIGGER `cya_property_incident_fevt_delete` BEFORE DELETE ON `property_incident_file_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_incident_fevt_bi": """CREATE TRIGGER `cya_property_incident_fevt_bi` BEFORE INSERT
ON `property_incident_file_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.file_id'))=NEW.file_id
 AND ((NEW.event_type='REMOVE' AND r.command_type='PROPERTY_INCIDENT_FILE_REMOVE')
   OR (NEW.event_type='PURGE' AND r.command_type='PROPERTY_INCIDENT_FILE_PURGE'))
 AND ((NEW.actor_user_id IS NOT NULL AND NEW.service_identity='' AND NEW.job_key=''
       AND r.actor_user_id=NEW.actor_user_id
       AND r.service_identity IS NULL AND r.job_key IS NULL)
   OR (NEW.actor_user_id IS NULL AND NEW.service_identity='worker.photo_purge_restore'
       AND NEW.job_key<>'' AND r.actor_user_id IS NULL
       AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_incident_file_event e
 WHERE e.file_id=NEW.file_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file event sequence mismatch'; END IF;
END""",
    "cya_property_incident_fevt_update": "CREATE TRIGGER `cya_property_incident_fevt_update` BEFORE UPDATE ON `property_incident_file_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_return_policy_delete": "CREATE TRIGGER `cya_property_return_policy_delete` BEFORE DELETE ON `property_return_policy` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_property_return_policy_bi": """CREATE TRIGGER `cya_property_return_policy_bi` BEFORE INSERT
ON `property_return_policy`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='PROPERTY_RETURN_POLICY_SET'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.policy_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return policy attribution mismatch'; END IF;
IF NEW.revision <> (SELECT COALESCE(MAX(p.revision),0)+1 FROM property_return_policy p
 WHERE p.organization_id=NEW.organization_id AND p.scope=NEW.scope
 AND p.item_id <=> NEW.item_id AND BINARY p.category <=> BINARY NEW.category)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'return policy revision mismatch'; END IF;
IF NEW.scope='ITEM' AND NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode IN ('RETURNABLE','INDIVIDUAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an item return policy is for property'; END IF;
END""",
    "cya_property_return_policy_update": "CREATE TRIGGER `cya_property_return_policy_update` BEFORE UPDATE ON `property_return_policy` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_receipt_type_bd": "CREATE TRIGGER `cya_receipt_type_bd` BEFORE DELETE ON `receipt_type` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt types are never deleted'",
    "cya_receipt_type_bi": """CREATE TRIGGER `cya_receipt_type_bi` BEFORE INSERT ON `receipt_type`
FOR EACH ROW BEGIN
IF NEW.seed_key IS NULL THEN
 IF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT EXISTS (
  SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
  AND r.command_type='RECEIPT_TYPE_CREATE'
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.receipt_type_id'))=NEW.id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new receipt type needs its create command';
 END IF;
ELSEIF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT ((BINARY NEW.seed_key = BINARY 'PURCHASE' AND BINARY NEW.name = BINARY 'Purchase' AND BINARY NEW.name_key = BINARY 'purchase' AND NEW.sort_order = 10) OR (BINARY NEW.seed_key = BINARY 'DONATION' AND BINARY NEW.name = BINARY 'Donation' AND BINARY NEW.name_key = BINARY 'donation' AND NEW.sort_order = 20) OR (BINARY NEW.seed_key = BINARY 'OTHER' AND BINARY NEW.name = BINARY 'Other' AND BINARY NEW.name_key = BINARY 'other' AND NEW.sort_order = 30))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a seeded receipt type must be its default';
END IF;
END""",
    "cya_receipt_type_bu": """CREATE TRIGGER `cya_receipt_type_bu` BEFORE UPDATE ON `receipt_type`
FOR EACH ROW BEGIN
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (BINARY NEW.seed_key <=> BINARY OLD.seed_key)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type identity is fixed'; END IF;
IF NOT (BINARY NEW.name <=> BINARY OLD.name) OR NOT (BINARY NEW.name_key <=> BINARY OLD.name_key)
 OR NOT (NEW.sort_order <=> OLD.sort_order) OR NOT (NEW.active <=> OLD.active)
 OR NOT (NEW.revision <=> OLD.revision) THEN
 IF NOT (NEW.revision <=> OLD.revision + 1) OR NOT EXISTS (SELECT 1 FROM receipt_type_event e
  WHERE e.receipt_type_id=NEW.id AND e.organization_id=NEW.organization_id
  AND e.sequence=(SELECT MAX(m.sequence) FROM receipt_type_event m WHERE m.receipt_type_id=NEW.id)
  AND IFNULL(json_length(e.snapshot) = 4, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.name')) = BINARY NEW.name, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.sort_order'))='INTEGER' AND json_extract(e.snapshot,'$.sort_order') = NEW.sort_order, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(e.snapshot,'$.active')) = BINARY IF(NEW.active,'true','false'), FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = NEW.revision, FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type change needs its event'; END IF;
END IF;
END""",
    "cya_receipt_type_evt_delete": "CREATE TRIGGER `cya_receipt_type_evt_delete` BEFORE DELETE ON `receipt_type_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_receipt_type_evt_bi": """CREATE TRIGGER `cya_receipt_type_evt_bi` BEFORE INSERT ON `receipt_type_event`
FOR EACH ROW BEGIN
DECLARE live_revision INT UNSIGNED DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.receipt_type_id'))=NEW.receipt_type_id AND (
  (NEW.event_type='CREATED' AND r.command_type='RECEIPT_TYPE_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='RECEIPT_TYPE_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED') AND r.command_type='RECEIPT_TYPE_SET_ACTIVE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type event receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM receipt_type_event e
 WHERE e.receipt_type_id=NEW.receipt_type_id)
 OR (NEW.event_type = 'CREATED' AND NEW.sequence <> 1)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type event sequence mismatch'; END IF;
SELECT t.revision INTO live_revision FROM receipt_type t
 WHERE t.id=NEW.receipt_type_id AND t.organization_id=NEW.organization_id;
IF EXISTS (SELECT 1 FROM receipt_type_event e
 WHERE e.receipt_type_id=NEW.receipt_type_id AND e.sequence=NEW.sequence-1
 AND NOT IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = live_revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type has an event it never took';
END IF;
IF NOT EXISTS (SELECT 1 FROM receipt_type t
 WHERE t.id=NEW.receipt_type_id AND t.organization_id=NEW.organization_id AND (CASE NEW.event_type
 WHEN 'CREATED' THEN IFNULL(json_length(NEW.snapshot) = 4, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY t.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = t.sort_order, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(t.active,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = t.revision, FALSE)
 WHEN 'UPDATED' THEN IFNULL(json_length(NEW.snapshot) = 4, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(t.active,'true','false'), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = t.revision + 1, FALSE)
 WHEN 'DEACTIVATED' THEN t.active AND IFNULL(json_length(NEW.snapshot) = 4, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY t.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = t.sort_order, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(FALSE,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = t.revision + 1, FALSE)
 WHEN 'REACTIVATED' THEN NOT t.active AND IFNULL(json_length(NEW.snapshot) = 4, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY t.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.sort_order'))='INTEGER' AND json_extract(NEW.snapshot,'$.sort_order') = t.sort_order, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(TRUE,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = t.revision + 1, FALSE)
 ELSE FALSE END))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'receipt type event snapshot mismatch'; END IF;
END""",
    "cya_receipt_type_evt_update": "CREATE TRIGGER `cya_receipt_type_evt_update` BEFORE UPDATE ON `receipt_type_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_recipient_bd": "CREATE TRIGGER `cya_recipient_bd` BEFORE DELETE ON `recipient` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recipients are never deleted'",
    "cya_recipient_bu": """CREATE TRIGGER `cya_recipient_bu` BEFORE UPDATE ON `recipient`
FOR EACH ROW BEGIN
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR (OLD.user_id IS NOT NULL AND NOT (NEW.user_id <=> OLD.user_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recipient user link is fixed'; END IF;
END""",
    "cya_recipient_evt_delete": "CREATE TRIGGER `cya_recipient_evt_delete` BEFORE DELETE ON `recipient_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_recipient_evt_bi": """CREATE TRIGGER `cya_recipient_evt_bi` BEFORE INSERT ON `recipient_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (
  (NEW.event_type='CREATED' AND r.command_type='RECIPIENT_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='RECIPIENT_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED') AND r.command_type='RECIPIENT_SET_ACTIVE') OR
  (NEW.event_type='LINKED' AND r.command_type='RECIPIENT_LINK_USER')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recipient event receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM recipient_event e
 WHERE e.recipient_id=NEW.recipient_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recipient event sequence mismatch'; END IF;
END""",
    "cya_recipient_evt_update": "CREATE TRIGGER `cya_recipient_evt_update` BEFORE UPDATE ON `recipient_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_scan_label_delete": "CREATE TRIGGER `cya_scan_label_delete` BEFORE DELETE ON `scan_label` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_scan_label_bi": """CREATE TRIGGER `cya_scan_label_bi` BEFORE INSERT ON `scan_label`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='SCAN_LABEL_ISSUE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label receipt attribution mismatch';
END IF;
IF NOT (NEW.target_key <=> SHA2(CONCAT_WS('|', NEW.kind, COALESCE(NEW.item_id,''), COALESCE(NEW.variant_id,''), COALESCE(NEW.unit_conversion_id,''), COALESCE(NEW.location_id,''), COALESCE(DATE_FORMAT(NEW.expiry,'%Y-%m-%d'),''), CONVERT(NEW.lot USING utf8mb4)), 256))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label target key mismatch'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label variant is not of its item';
END IF;
IF NEW.unit_conversion_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unit_conversion u
 WHERE u.id=NEW.unit_conversion_id AND u.item_id=NEW.item_id
 AND (u.variant_id IS NULL OR u.variant_id <=> NEW.variant_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label unit is not of its target';
END IF;
IF EXISTS (SELECT 1 FROM catalog_barcode b WHERE b.organization_id=NEW.organization_id
 AND b.code=NEW.code)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'scan label code is a catalog barcode';
END IF;
END""",
    "cya_scan_label_update": "CREATE TRIGGER `cya_scan_label_update` BEFORE UPDATE ON `scan_label` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stock_balance_bd": "CREATE TRIGGER `cya_stock_balance_bd` BEFORE DELETE ON `stock_balance` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock groups are never deleted'",
    "cya_stock_balance_bi": """CREATE TRIGGER `cya_stock_balance_bi` BEFORE INSERT ON `stock_balance`
FOR EACH ROW BEGIN
IF NEW.quantity <> 0 OR NEW.group_key <> SHA2(CONCAT_WS('|', NEW.item_id, COALESCE(NEW.variant_id,''), NEW.location_id, COALESCE(DATE_FORMAT(NEW.expiry,'%Y-%m-%d'),''), CONVERT(NEW.lot USING utf8mb4)), 256)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock group must start empty with its key';
END IF;
IF NOT EXISTS (SELECT 1 FROM catalog_item c WHERE c.id=NEW.item_id
 AND c.organization_id=NEW.organization_id AND c.kind='INVENTORY'
 AND c.tracking_mode IN ('CONSUMABLE','RETURNABLE'))
 OR (NEW.variant_id IS NULL AND EXISTS (SELECT 1 FROM catalog_variant v
  WHERE v.item_id=NEW.item_id))
 OR (NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
  WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock group must name a stockable target';
END IF;
END""",
    "cya_stock_balance_bu": """CREATE TRIGGER `cya_stock_balance_bu` BEFORE UPDATE ON `stock_balance`
FOR EACH ROW BEGIN
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id) OR NOT (NEW.location_id <=> OLD.location_id)
 OR NOT (NEW.lot <=> OLD.lot) OR NOT (NEW.expiry <=> OLD.expiry)
 OR NOT (NEW.group_key <=> OLD.group_key)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock group identity is fixed'; END IF;
IF NEW.quantity <> (SELECT COALESCE(SUM(l.base_quantity),0) FROM ledger_line l
 JOIN ledger_transaction t ON t.id=l.ledger_transaction_id WHERE l.balance_id=OLD.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock balance is derived from the ledger';
END IF;
END""",
    "cya_stock_hold_delete": "CREATE TRIGGER `cya_stock_hold_delete` BEFORE DELETE ON `stock_hold` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stock_hold_bi": """CREATE TRIGGER `cya_stock_hold_bi`
BEFORE INSERT ON `stock_hold`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('STOCK_HOLD_PLACE')
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.hold_batch_id'))=NEW.batch_id
  AND NOT EXISTS (SELECT 1 FROM stock_hold_event e WHERE e.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold is placed by its command'; END IF;
IF NEW.target_kind='QUANTITY' THEN
 IF NEW.quantity IS NULL OR NEW.quantity<1 OR NEW.balance_id IS NULL THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a quantity hold names its stock group';
 END IF;
ELSEIF NEW.target_kind IN ('ITEM','LOT') THEN
 IF NEW.quantity IS NOT NULL OR NEW.balance_id IS NOT NULL THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an item or lot hold has no quantity';
 END IF;
END IF;
END""",
    "cya_stock_hold_update": "CREATE TRIGGER `cya_stock_hold_update` BEFORE UPDATE ON `stock_hold` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stock_hold_evt_delete": "CREATE TRIGGER `cya_stock_hold_evt_delete` BEFORE DELETE ON `stock_hold_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stock_hold_event_bi": """CREATE TRIGGER `cya_stock_hold_event_bi`
BEFORE INSERT ON `stock_hold_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at
  AND r.command_type IN ('STOCK_HOLD_PLACE','STOCK_HOLD_RELEASE','INVENTORY_DISPOSITION_POST','LEDGER_POST','INVENTORY_CORRECT'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold event needs its command'; END IF;
IF NOT EXISTS (
 SELECT 1 FROM stock_hold h WHERE h.id=NEW.hold_id AND h.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold event needs its hold'; END IF;
IF NEW.sequence <> (
 SELECT IFNULL(MAX(e.sequence),0)+1 FROM stock_hold_event e
  WHERE e.hold_id=NEW.hold_id AND e.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'hold event sequence mismatch'; END IF;
IF NEW.event_type='PLACED' THEN
 IF NEW.sequence<>1 OR NEW.command_id <> (
  SELECT h.command_id FROM stock_hold h WHERE h.id=NEW.hold_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold starts with its placement'; END IF;
 IF (SELECT h.target_kind FROM stock_hold h WHERE h.id=NEW.hold_id)='QUANTITY'
  AND NOT (NEW.quantity <=> (SELECT h.quantity FROM stock_hold h WHERE h.id=NEW.hold_id))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a quantity hold starts whole'; END IF;
ELSEIF NEW.event_type='RELEASED' THEN
 IF NEW.sequence<2 OR NOT EXISTS (
  SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
   AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.hold_id'))=NEW.hold_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold release names its hold'; END IF;
ELSEIF NEW.event_type='DISPOSED' THEN
 IF (SELECT h.target_kind FROM stock_hold h WHERE h.id=NEW.hold_id)<>'QUANTITY'
  OR NEW.quantity IS NULL OR NEW.quantity<1
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only quantity holds are disposed'; END IF;
 IF EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=NEW.command_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold disposal needs a running disposition';
 END IF;
 IF NOT EXISTS (
  SELECT 1 FROM ledger_transaction t JOIN stock_hold h ON h.id=NEW.hold_id
   WHERE t.command_id=NEW.command_id AND t.organization_id=NEW.organization_id
    AND t.transaction_type='DISPOSITION' AND h.recorded_at<=t.recorded_at)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold disposal needs its disposition'; END IF;
 IF (SELECT IFNULL(SUM(e.quantity),0) FROM stock_hold_event e JOIN stock_hold x ON x.id=e.hold_id
      WHERE e.command_id=NEW.command_id AND e.event_type='DISPOSED'
       AND x.balance_id=(SELECT h.balance_id FROM stock_hold h WHERE h.id=NEW.hold_id))
    + NEW.quantity > (
     SELECT IFNULL(-SUM(l.base_quantity),0) FROM ledger_line l
      JOIN ledger_transaction t ON t.id=l.ledger_transaction_id
      WHERE t.command_id=NEW.command_id AND t.transaction_type='DISPOSITION'
       AND l.base_quantity<0
       AND l.balance_id=(SELECT h.balance_id FROM stock_hold h WHERE h.id=NEW.hold_id))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold disposal exceeds its disposed stock';
 END IF;
ELSEIF NEW.event_type IN ('RESTORED','UNRESTORED') THEN
 IF (SELECT h.target_kind FROM stock_hold h WHERE h.id=NEW.hold_id)<>'QUANTITY'
  OR NEW.quantity IS NULL OR NEW.quantity<1
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only quantity holds are restored'; END IF;
 IF EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=NEW.command_id)
  OR NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
   AND r.command_type='INVENTORY_CORRECT')
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold restoration needs a running correction';
 END IF;
END IF;
IF NEW.event_type='RESTORED' THEN
 IF EXISTS (SELECT 1 FROM stock_hold_event e WHERE e.hold_id=NEW.hold_id
  AND e.event_type='RELEASED')
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a released hold is not restored'; END IF;
 IF NOT EXISTS (
  WITH RECURSIVE chain (id, reverses_line_id) AS (
   SELECT c.id, c.reverses_line_id FROM (SELECT l.id, l.reverses_line_id, l.base_quantity FROM ledger_line l
   JOIN ledger_transaction t ON t.id=l.ledger_transaction_id
   WHERE t.command_id=NEW.command_id AND t.transaction_type='CORRECTION'
    AND l.balance_id=(SELECT h.balance_id FROM stock_hold h WHERE h.id=NEW.hold_id)) c
    WHERE c.base_quantity > 0
   UNION ALL SELECT x.id, x.reverses_line_id FROM ledger_line x JOIN chain ON x.id=chain.reverses_line_id)
  SELECT 1 FROM chain JOIN ledger_line o ON o.id=chain.id
   JOIN ledger_transaction t ON t.id=o.ledger_transaction_id
   JOIN stock_hold_event d ON d.id=NEW.restores_event_id
   WHERE chain.reverses_line_id IS NULL AND t.transaction_type='DISPOSITION'
    AND t.command_id=d.command_id AND d.hold_id=NEW.hold_id AND d.event_type='DISPOSED'
    AND o.balance_id=(SELECT h.balance_id FROM stock_hold h WHERE h.id=NEW.hold_id))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold restoration takes back its disposition';
 END IF;
 IF (SELECT IFNULL(SUM(e.quantity),0) FROM stock_hold_event e
      WHERE e.restores_event_id=NEW.restores_event_id AND e.event_type='RESTORED')
  - (SELECT IFNULL(SUM(u.quantity),0) FROM stock_hold_event u JOIN stock_hold_event e
      ON e.id=u.restores_event_id
      WHERE e.restores_event_id=NEW.restores_event_id AND u.event_type='UNRESTORED')
  + NEW.quantity > (SELECT d.quantity FROM stock_hold_event d WHERE d.id=NEW.restores_event_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold restoration exceeds its disposal';
 END IF;
ELSEIF NEW.event_type='UNRESTORED' THEN
 IF NOT EXISTS (SELECT 1 FROM (SELECT l.id, l.reverses_line_id, l.base_quantity FROM ledger_line l
   JOIN ledger_transaction t ON t.id=l.ledger_transaction_id
   WHERE t.command_id=NEW.command_id AND t.transaction_type='CORRECTION'
    AND l.balance_id=(SELECT h.balance_id FROM stock_hold h WHERE h.id=NEW.hold_id)) c
   JOIN ledger_line o ON o.id=c.reverses_line_id
   JOIN ledger_transaction t ON t.id=o.ledger_transaction_id
   JOIN stock_hold_event e ON e.id=NEW.restores_event_id
   WHERE c.base_quantity < 0 AND t.transaction_type='CORRECTION' AND t.command_id=e.command_id
    AND e.hold_id=NEW.hold_id AND e.event_type='RESTORED')
 THEN SIGNAL SQLSTATE '45000'
  SET MESSAGE_TEXT = 'a hold unrestoration takes back its restoring correction';
 END IF;
 IF (SELECT IFNULL(SUM(u.quantity),0) FROM stock_hold_event u
      WHERE u.restores_event_id=NEW.restores_event_id AND u.event_type='UNRESTORED')
  + NEW.quantity > (SELECT e.quantity FROM stock_hold_event e WHERE e.id=NEW.restores_event_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold unrestoration exceeds its restoration';
 END IF;
ELSEIF NEW.restores_event_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a restoration names a hold event';
END IF;
IF NEW.event_type IN ('RELEASED','DISPOSED','UNRESTORED')
 AND (SELECT h.target_kind FROM stock_hold h WHERE h.id=NEW.hold_id)='QUANTITY' THEN
 IF NEW.quantity IS NULL OR NEW.quantity<1 OR (
  SELECT IFNULL(SUM(CASE WHEN e.event_type='RESTORED' THEN -e.quantity
   ELSE e.quantity END),0) FROM stock_hold_event e
   WHERE e.hold_id=NEW.hold_id
    AND e.event_type IN ('RELEASED','DISPOSED','RESTORED','UNRESTORED'))
  + NEW.quantity > (SELECT h.quantity FROM stock_hold h WHERE h.id=NEW.hold_id)
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'hold release exceeds its quantity'; END IF;
END IF;
END""",
    "cya_stock_hold_evt_update": "CREATE TRIGGER `cya_stock_hold_evt_update` BEFORE UPDATE ON `stock_hold_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stock_threshold_delete": "CREATE TRIGGER `cya_stock_threshold_delete` BEFORE DELETE ON `stock_threshold` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stock_threshold_bi": """CREATE TRIGGER `cya_stock_threshold_bi`
BEFORE INSERT ON `stock_threshold`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at AND r.command_type='STOCK_THRESHOLD_SET'
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.threshold_id'))=NEW.id
  AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id)
  AND NOT EXISTS (SELECT 1 FROM stock_threshold_event e WHERE e.command_id=r.id))
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.threshold_ids'), JSON_QUOTE(NEW.id)) AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold is created by its command'; END IF;
IF NOT EXISTS (
 SELECT 1 FROM catalog_item c WHERE c.id=NEW.item_id AND c.organization_id=NEW.organization_id
  AND c.kind='INVENTORY' AND (c.tracking_mode IS NULL OR c.tracking_mode<>'INDIVIDUAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold is for a stock item'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM catalog_variant v WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id
  AND v.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold variant belongs to its item'; END IF;
IF NEW.location_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM storage_location l WHERE l.id=NEW.location_id
  AND l.organization_id=NEW.organization_id AND l.kind='ORDINARY' AND l.state='ACTIVE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold location is active and ordinary';
END IF;
END""",
    "cya_stock_threshold_update": "CREATE TRIGGER `cya_stock_threshold_update` BEFORE UPDATE ON `stock_threshold` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stock_threshold_evt_delete": "CREATE TRIGGER `cya_stock_threshold_evt_delete` BEFORE DELETE ON `stock_threshold_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_stock_threshold_event_bi": """CREATE TRIGGER `cya_stock_threshold_event_bi`
BEFORE INSERT ON `stock_threshold_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at
  AND ((NEW.event_type='SET' AND r.command_type='STOCK_THRESHOLD_SET')
   OR (NEW.event_type='CLEARED' AND r.command_type='STOCK_THRESHOLD_CLEAR'))
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.threshold_id'))=NEW.threshold_id)
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.threshold_ids'), JSON_QUOTE(NEW.threshold_id)) AND NEW.event_type IN ('SET','CLEARED') AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold event needs its command'; END IF;
IF EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=NEW.command_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold event needs a running command';
END IF;
IF EXISTS (SELECT 1 FROM stock_threshold_event e WHERE e.command_id=NEW.command_id AND e.threshold_id=NEW.threshold_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'one threshold event per command'; END IF;
IF NOT EXISTS (
 SELECT 1 FROM stock_threshold t WHERE t.id=NEW.threshold_id
  AND t.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold event needs its threshold'; END IF;
IF NEW.sequence <> (
 SELECT IFNULL(MAX(e.sequence),0)+1 FROM stock_threshold_event e
  WHERE e.threshold_id=NEW.threshold_id AND e.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'threshold event sequence mismatch'; END IF;
IF NEW.sequence=1 AND (NEW.event_type<>'SET' OR NEW.command_id <> (
 SELECT t.command_id FROM stock_threshold t WHERE t.id=NEW.threshold_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold starts with its own SET'; END IF;
IF NEW.event_type='CLEARED' AND NOT EXISTS (
 SELECT 1 FROM stock_threshold_event e WHERE e.threshold_id=NEW.threshold_id
  AND e.sequence=NEW.sequence-1 AND e.event_type='SET')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a set threshold is cleared'; END IF;
IF NEW.event_type='SET' AND EXISTS (
 SELECT 1 FROM stock_threshold t JOIN storage_location l ON l.id=t.location_id
  WHERE t.id=NEW.threshold_id AND NOT (l.kind='ORDINARY' AND l.state='ACTIVE'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a threshold location is active and ordinary';
END IF;
END""",
    "cya_stock_threshold_evt_update": "CREATE TRIGGER `cya_stock_threshold_evt_update` BEFORE UPDATE ON `stock_threshold_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_storage_location_count_bi": """CREATE TRIGGER `cya_storage_location_count_bi` BEFORE INSERT ON `storage_location`
FOR EACH ROW BEGIN
DECLARE a CHAR(36);
DECLARE d1 INT DEFAULT 0;
SET a = NEW.parent_id;
WHILE a IS NOT NULL AND d1 < 1000 DO
 IF EXISTS (SELECT 1 FROM inventory_count c WHERE c.organization_id=NEW.organization_id
  AND c.kind='SESSION' AND c.status='OPEN' AND c.location_id=a) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no location joins an open count scope';
 END IF;
 SET a = (SELECT l.parent_id FROM storage_location l WHERE l.id=a);
 SET d1 = d1 + 1;
END WHILE;
END""",
    "cya_storage_location_transit_bi": """CREATE TRIGGER `cya_storage_location_transit_bi` BEFORE INSERT ON `storage_location`
FOR EACH ROW BEGIN
IF NEW.kind = 'IN_TRANSIT' AND (NEW.parent_id IS NOT NULL OR NEW.state <> 'ACTIVE'
 OR NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
  AND r.command_type='INVENTORY_TRANSFER_DISPATCH'
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transit_location_id'))=NEW.id
  AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id)
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=NEW.transfer_id
  AND EXISTS (SELECT 1 FROM inventory_transfer t WHERE t.organization_id=NEW.organization_id
   AND t.id=NEW.transfer_id
   AND t.mode='TWO_STAGE' AND t.status='DRAFT' AND t.transit_location_id IS NULL)))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'an in-transit location is made by its transfer dispatch';
END IF;
IF NEW.parent_id IS NOT NULL AND EXISTS (SELECT 1 FROM storage_location l
 WHERE l.id=NEW.parent_id AND l.kind='IN_TRANSIT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no location is placed in an in-transit location';
END IF;
END""",
    "cya_storage_location_count_bu": """CREATE TRIGGER `cya_storage_location_count_bu` BEFORE UPDATE ON `storage_location`
FOR EACH ROW BEGIN
DECLARE a CHAR(36);
DECLARE b CHAR(36);
DECLARE found INT DEFAULT 0;
DECLARE pass INT DEFAULT 0;
DECLARE d1 INT DEFAULT 0;
DECLARE d2 INT DEFAULT 0;
IF NOT (OLD.parent_id <=> NEW.parent_id) AND EXISTS (SELECT 1 FROM inventory_count c
 WHERE c.organization_id=NEW.organization_id AND c.kind='SESSION' AND c.status='OPEN') THEN
 WHILE pass < 2 DO
  SET a = IF(pass = 0, OLD.parent_id, NEW.parent_id);
  SET d1 = 0;
  WHILE a IS NOT NULL AND d1 < 1000 DO
   IF EXISTS (SELECT 1 FROM inventory_count c WHERE c.organization_id=NEW.organization_id
    AND c.kind='SESSION' AND c.status='OPEN' AND c.location_id=a) THEN
    SET b = IF(pass = 0, NEW.parent_id, OLD.parent_id);
    SET found = 0;
    SET d2 = 0;
    WHILE b IS NOT NULL AND found = 0 AND d2 < 1000 DO
     IF b = a THEN SET found = 1; END IF;
     SET b = (SELECT l.parent_id FROM storage_location l WHERE l.id=b);
     SET d2 = d2 + 1;
    END WHILE;
    IF found = 0 THEN
     SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a move would change an open count scope';
    END IF;
   END IF;
   SET a = (SELECT l.parent_id FROM storage_location l WHERE l.id=a);
   SET d1 = d1 + 1;
  END WHILE;
  SET pass = pass + 1;
 END WHILE;
END IF;
IF NOT (OLD.state <=> NEW.state) THEN
 SET a = NEW.id;
 SET d1 = 0;
 WHILE a IS NOT NULL AND d1 < 1000 DO
  IF EXISTS (SELECT 1 FROM inventory_count c WHERE c.organization_id=NEW.organization_id
   AND c.kind='SESSION' AND c.status='OPEN' AND c.location_id=a) THEN
   SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a location in an open count scope keeps its state';
  END IF;
  SET a = IF(d1 = 0, NEW.parent_id, (SELECT l.parent_id FROM storage_location l WHERE l.id=a));
  SET d1 = d1 + 1;
 END WHILE;
END IF;
END""",
    "cya_storage_location_transit_bu": """CREATE TRIGGER `cya_storage_location_transit_bu` BEFORE UPDATE ON `storage_location`
FOR EACH ROW BEGIN
IF (OLD.kind = 'IN_TRANSIT' OR NEW.kind = 'IN_TRANSIT') AND (NOT (NEW.kind <=> OLD.kind)
 OR NOT (NEW.parent_id <=> OLD.parent_id) OR NOT (BINARY NEW.name <=> BINARY OLD.name)
 OR NOT (NEW.organization_id <=> OLD.organization_id)
 OR NOT (NEW.transfer_id <=> OLD.transfer_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an in-transit location is fixed'; END IF;
IF OLD.kind = 'IN_TRANSIT' AND NOT (NEW.state <=> OLD.state) AND (
 OLD.state <> 'ACTIVE'
 OR EXISTS (SELECT 1 FROM stock_balance b WHERE b.location_id=OLD.id AND b.quantity <> 0)
 OR NOT EXISTS (SELECT 1 FROM inventory_transfer t WHERE t.transit_location_id=OLD.id
  AND t.status='IN_TRANSIT' AND EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=t.organization_id
 AND r.command_type IN ('INVENTORY_TRANSFER_RECEIVE','INVENTORY_TRANSFER_CLOSE')
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.transfer_id'))=t.id
 AND NOT EXISTS (SELECT 1 FROM inventory_transfer_event e WHERE e.command_id=r.id))))
THEN SIGNAL SQLSTATE '45000'
 SET MESSAGE_TEXT = 'an in-transit location closes empty with its transfer';
END IF;
IF NEW.parent_id IS NOT NULL AND NOT (NEW.parent_id <=> OLD.parent_id)
 AND EXISTS (SELECT 1 FROM storage_location l WHERE l.id=NEW.parent_id AND l.kind='IN_TRANSIT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no location is placed in an in-transit location';
END IF;
END""",
    "cya_storage_evt_delete": "CREATE TRIGGER `cya_storage_evt_delete` BEFORE DELETE ON `storage_location_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_storage_evt_insert": """CREATE TRIGGER `cya_storage_evt_insert` BEFORE INSERT ON `storage_location_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (
  (NEW.event_type='CREATED' AND r.command_type='STORAGE_LOCATION_CREATE') OR
  (NEW.event_type='RENAMED' AND r.command_type='STORAGE_LOCATION_RENAME') OR
  (NEW.event_type='MOVED' AND r.command_type='STORAGE_LOCATION_MOVE') OR
  (NEW.event_type='RETIRED' AND r.command_type='STORAGE_LOCATION_RETIRE') OR
  (NEW.event_type='RESTORED' AND r.command_type='STORAGE_LOCATION_RESTORE')))
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.location_ids'), JSON_QUOTE(NEW.location_id)) AND NEW.event_type IN ('CREATED','RETIRED','RESTORED') AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'storage location event receipt attribution mismatch'; END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM storage_location_event e
 WHERE e.location_id=NEW.location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'storage location event sequence mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM storage_location l WHERE l.organization_id=NEW.organization_id
 AND l.id=NEW.location_id AND l.name=NEW.name AND l.parent_id <=> NEW.parent_id_at_time
 AND l.kind=NEW.kind AND l.state=NEW.state)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'storage location event snapshot mismatch'; END IF;
END""",
    "cya_storage_evt_update": "CREATE TRIGGER `cya_storage_evt_update` BEFORE UPDATE ON `storage_location_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_supplier_bd": "CREATE TRIGGER `cya_supplier_bd` BEFORE DELETE ON `supplier` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'suppliers are never deleted'",
    "cya_supplier_bi": """CREATE TRIGGER `cya_supplier_bi` BEFORE INSERT ON `supplier`
FOR EACH ROW BEGIN
IF NOT (NEW.revision <=> 1) OR NOT (NEW.active <=> TRUE) OR NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id
 AND r.command_type='SUPPLIER_CREATE'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.supplier_id'))=NEW.id
 AND NOT EXISTS (SELECT 1 FROM supplier_event e WHERE e.command_id=r.id))
AND NOT (NEW.revision <=> 1 AND NEW.active <=> TRUE AND EXISTS ( SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.supplier_ids'), JSON_QUOTE(NEW.id)) AND NOT EXISTS (SELECT 1 FROM supplier_event e WHERE e.command_id=r.id AND e.supplier_id=NEW.id) AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new supplier needs its create command';
END IF;
END""",
    "cya_supplier_bu": """CREATE TRIGGER `cya_supplier_bu` BEFORE UPDATE ON `supplier`
FOR EACH ROW BEGIN
IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier identity is fixed'; END IF;
IF NOT (BINARY NEW.name <=> BINARY OLD.name)
 OR NOT (BINARY NEW.supplier_type <=> BINARY OLD.supplier_type)
 OR NOT (BINARY NEW.contact_person <=> BINARY OLD.contact_person)
 OR NOT (BINARY NEW.email <=> BINARY OLD.email)
 OR NOT (BINARY NEW.phone <=> BINARY OLD.phone)
 OR NOT (BINARY NEW.address <=> BINARY OLD.address)
 OR NOT (BINARY NEW.website <=> BINARY OLD.website)
 OR NOT (BINARY NEW.account_number <=> BINARY OLD.account_number)
 OR NOT (BINARY NEW.notes <=> BINARY OLD.notes)
 OR NOT (BINARY NEW.name_key <=> BINARY OLD.name_key)
 OR NOT (NEW.active <=> OLD.active) OR NOT (NEW.revision <=> OLD.revision) THEN
 IF NOT (NEW.revision <=> OLD.revision + 1) OR NOT EXISTS (SELECT 1 FROM supplier_event e
  WHERE e.supplier_id=NEW.id AND e.organization_id=NEW.organization_id
  AND e.sequence=(SELECT MAX(m.sequence) FROM supplier_event m WHERE m.supplier_id=NEW.id)
  AND IFNULL(json_length(e.snapshot) = 12, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.name')) = BINARY NEW.name, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.supplier_type'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.supplier_type')) = BINARY NEW.supplier_type, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.contact_person'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.contact_person')) = BINARY NEW.contact_person, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.email'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.email')) = BINARY NEW.email, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.phone'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.phone')) = BINARY NEW.phone, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.address'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.address')) = BINARY NEW.address, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.website'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.website')) = BINARY NEW.website, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.account_number'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.account_number')) = BINARY NEW.account_number, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.notes'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.notes')) = BINARY NEW.notes, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.name_key')) = BINARY NEW.name_key, FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(e.snapshot,'$.active')) = BINARY IF(NEW.active,'true','false'), FALSE) AND IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = NEW.revision, FALSE))
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier change needs its event'; END IF;
END IF;
END""",
    "cya_supplier_evt_delete": "CREATE TRIGGER `cya_supplier_evt_delete` BEFORE DELETE ON `supplier_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_supplier_evt_bi": """CREATE TRIGGER `cya_supplier_evt_bi` BEFORE INSERT ON `supplier_event`
FOR EACH ROW BEGIN
DECLARE live_revision INT UNSIGNED DEFAULT NULL;
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.supplier_id'))=NEW.supplier_id AND (
  (NEW.event_type='CREATED' AND r.command_type='SUPPLIER_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='SUPPLIER_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED') AND r.command_type='SUPPLIER_SET_ACTIVE')))
AND NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT' AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.supplier_ids'), JSON_QUOTE(NEW.supplier_id)) AND NEW.event_type IN ('CREATED','UPDATED','DEACTIVATED','REACTIVATED') AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier event receipt attribution mismatch'; END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM supplier_event e
 WHERE e.supplier_id=NEW.supplier_id)
 OR ((NEW.event_type = 'CREATED') <> (NEW.sequence = 1))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier event sequence mismatch'; END IF;
SELECT s.revision INTO live_revision FROM supplier s
 WHERE s.id=NEW.supplier_id AND s.organization_id=NEW.organization_id;
IF EXISTS (SELECT 1 FROM supplier_event e
 WHERE e.supplier_id=NEW.supplier_id AND e.sequence=NEW.sequence-1
 AND NOT IFNULL(json_type(json_extract(e.snapshot,'$.revision'))='INTEGER' AND json_extract(e.snapshot,'$.revision') = live_revision, FALSE))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier has an event it never took';
END IF;
IF NOT EXISTS (SELECT 1 FROM supplier s
 WHERE s.id=NEW.supplier_id AND s.organization_id=NEW.organization_id AND (CASE NEW.event_type
 WHEN 'CREATED' THEN IFNULL(json_length(NEW.snapshot) = 12, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY s.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.supplier_type'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.supplier_type')) = BINARY s.supplier_type, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.contact_person'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.contact_person')) = BINARY s.contact_person, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.email'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.email')) = BINARY s.email, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.phone'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.phone')) = BINARY s.phone, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.address'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.address')) = BINARY s.address, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.website'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.website')) = BINARY s.website, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.account_number'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.account_number')) = BINARY s.account_number, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.notes'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.notes')) = BINARY s.notes, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name_key')) = BINARY s.name_key, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(s.active,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = s.revision, FALSE)
 WHEN 'UPDATED' THEN IFNULL(json_length(NEW.snapshot) = 12, FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.supplier_type'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.contact_person'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.email'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.phone'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.address'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.website'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.account_number'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.notes'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING', FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(s.active,'true','false'), FALSE)
  AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = s.revision + 1, FALSE)
 WHEN 'DEACTIVATED' THEN s.active AND IFNULL(json_length(NEW.snapshot) = 12, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY s.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.supplier_type'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.supplier_type')) = BINARY s.supplier_type, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.contact_person'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.contact_person')) = BINARY s.contact_person, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.email'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.email')) = BINARY s.email, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.phone'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.phone')) = BINARY s.phone, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.address'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.address')) = BINARY s.address, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.website'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.website')) = BINARY s.website, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.account_number'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.account_number')) = BINARY s.account_number, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.notes'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.notes')) = BINARY s.notes, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name_key')) = BINARY s.name_key, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(FALSE,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = s.revision + 1, FALSE)
 WHEN 'REACTIVATED' THEN NOT s.active AND IFNULL(json_length(NEW.snapshot) = 12, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY s.name, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.supplier_type'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.supplier_type')) = BINARY s.supplier_type, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.contact_person'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.contact_person')) = BINARY s.contact_person, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.email'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.email')) = BINARY s.email, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.phone'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.phone')) = BINARY s.phone, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.address'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.address')) = BINARY s.address, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.website'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.website')) = BINARY s.website, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.account_number'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.account_number')) = BINARY s.account_number, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.notes'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.notes')) = BINARY s.notes, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name_key'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name_key')) = BINARY s.name_key, FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.active'))='BOOLEAN' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.active')) = BINARY IF(TRUE,'true','false'), FALSE) AND IFNULL(json_type(json_extract(NEW.snapshot,'$.revision'))='INTEGER' AND json_extract(NEW.snapshot,'$.revision') = s.revision + 1, FALSE)
 ELSE FALSE END))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier event snapshot mismatch'; END IF;
END""",
    "cya_supplier_evt_update": "CREATE TRIGGER `cya_supplier_evt_update` BEFORE UPDATE ON `supplier_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_unit_conversion_bd": "CREATE TRIGGER `cya_unit_conversion_bd` BEFORE DELETE ON `unit_conversion` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog records are never deleted'",
    "cya_unit_conversion_bi": """CREATE TRIGGER `cya_unit_conversion_bi` BEFORE INSERT ON `unit_conversion`
FOR EACH ROW BEGIN
DECLARE n INT DEFAULT 0;
SELECT COUNT(*) INTO n FROM catalog_item i WHERE i.id=NEW.item_id FOR UPDATE;
SELECT COUNT(*) INTO n FROM catalog_item i
 WHERE i.id=NEW.item_id AND BINARY i.base_unit = BINARY NEW.base_unit LOCK IN SHARE MODE;
IF NEW.state <> 'ACTIVE' OR n = 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging unit base unit mismatch'; END IF;
IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging unit variant mismatch'; END IF;
IF NEW.variant_id IS NOT NULL THEN
 SELECT COUNT(*) INTO n FROM catalog_barcode b JOIN unit_conversion u ON u.id=b.unit_conversion_id
  WHERE b.variant_id=NEW.variant_id AND b.state='ACTIVE' AND u.variant_id IS NULL
  AND u.unit_key=NEW.unit_key LOCK IN SHARE MODE;
 IF n > 0
 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging unit replaces one with barcodes';
 END IF;
END IF;
END""",
    "cya_unit_conversion_bu": """CREATE TRIGGER `cya_unit_conversion_bu` BEFORE UPDATE ON `unit_conversion`
FOR EACH ROW BEGIN
DECLARE n INT DEFAULT 0;
IF NOT (NEW.organization_id <=> OLD.organization_id) OR NOT (NEW.item_id <=> OLD.item_id)
 OR NOT (NEW.variant_id <=> OLD.variant_id) OR NOT (NEW.variant_key <=> OLD.variant_key)
 OR NOT (BINARY NEW.unit <=> BINARY OLD.unit) OR NOT (NEW.unit_key <=> OLD.unit_key)
 OR NOT (NEW.base_quantity <=> OLD.base_quantity)
 OR NOT (BINARY NEW.base_unit <=> BINARY OLD.base_unit)
 OR OLD.state <> 'ACTIVE' OR NEW.state <> 'RETIRED'
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging units are retired, never edited';
END IF;
SELECT COUNT(*) INTO n FROM catalog_item i WHERE i.id=OLD.item_id FOR UPDATE;
SELECT COUNT(*) INTO n FROM catalog_barcode b
 WHERE b.unit_conversion_id=OLD.id AND b.state='ACTIVE' LOCK IN SHARE MODE;
IF n > 0
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'packaging unit has active barcodes'; END IF;
END""",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_inventory's tables holds a row, as after issue #501."""
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_inventory").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_inventory while {model._meta.db_table} holds rows (issue #720); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_inventory", "0001_initial_reset"),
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
        migrations.RunSQL(sql=list(SCOPE_KEY), reverse_sql=list(SCOPE_KEY_REVERSE)),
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
