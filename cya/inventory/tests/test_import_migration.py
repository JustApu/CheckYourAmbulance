"""Forward/reverse checks for the inventory import rules (issue #605)."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import tag

from cya.inventory.models import InventoryImportRecord
from cya.inventory.tests.test_imports import ImportCase

BEFORE = [("cya_inventory", "0068_backdating_window_rules")]
TRIGGERS = (
    "cya_catalog_evt_bi",
    "cya_storage_evt_insert",
    "cya_supplier_evt_bi",
    "cya_supplier_bi",
    "cya_supplier_quote_bi",
    "cya_ledger_txn_bi",
    "cya_inv_receipt_bi",
    "cya_inv_receipt_bu",
    "cya_inv_receipt_evt_bi",
    "cya_inv_count_bi",
    "cya_inv_count_bu",
    "cya_inv_count_evt_bi",
    "cya_inv_count_line_bi",
    "cya_inv_count_group_bi",
    "cya_stock_threshold_bi",
    "cya_stock_threshold_event_bi",
)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def _latest():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


@tag("migration_rollback")
class ImportMigrationTests(ImportCase):
    def trigger_definitions(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT TRIGGER_NAME, ACTION_STATEMENT FROM information_schema.TRIGGERS"
                f" WHERE TRIGGER_SCHEMA = DATABASE() AND TRIGGER_NAME IN"
                f" ({','.join(['%s'] * len(TRIGGERS))})",
                list(TRIGGERS),
            )
            return dict(cursor.fetchall())

    def test_reverse_restores_the_previous_subsystem_triggers(self):
        latest = self.trigger_definitions()
        try:
            _migrate(BEFORE)
            earlier = self.trigger_definitions()
            self.assertEqual(set(earlier), set(TRIGGERS))
            self.assertNotEqual(earlier, latest)
            self.assertNotIn("inventory_import_record", connection.introspection.table_names())
        finally:
            _migrate(_latest())
        self.assertEqual(self.trigger_definitions(), latest)

    def test_reverse_is_refused_once_an_import_record_exists(self):
        data = self.files(
            catalog=[
                {
                    "item_internal_id": "NEW-1",
                    "name": "Synthetic new item",
                    "base_unit": "each",
                    "kind": "INVENTORY",
                    "tracking_mode": "CONSUMABLE",
                    "lot_policy": "OPTIONAL",
                    "expiry_policy": "OPTIONAL",
                    "active": "TRUE",
                }
            ]
        )
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        self.confirm(data, plan.token)
        try:
            with self.assertRaisesRegex(RuntimeError, "cannot reverse inventory imports"):
                _migrate(BEFORE)
        finally:
            _migrate(_latest())
        self.assertTrue(InventoryImportRecord.objects.exists())
