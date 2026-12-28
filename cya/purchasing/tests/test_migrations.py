"""Purchasing's tables go and come back when empty, and stay while they hold rows (issue #622)."""

# ruff: noqa: E402
from cya.testing.installed import require_full_install_for_tests

require_full_install_for_tests()

from importlib import import_module

from django.apps import apps
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import tag

from cya.purchasing.models import PurchasingListValue
from cya.purchasing.tests.support import PurchasingCase

TABLES = (
    "purchasing_list_value",
    "purchasing_list_value_version",
    "purchase_allocation",
    "purchase_allocation_part",
)


def rules():
    """Every rule the database holds on the tables, and the tables themselves."""
    names = ", ".join(f"'{table}'" for table in TABLES)
    found = []
    with connection.cursor() as cursor:
        for table, column in (
            ("TABLES", "TABLE_NAME"),
            ("TRIGGERS", "TRIGGER_NAME"),
            ("TABLE_CONSTRAINTS", "CONSTRAINT_NAME"),
            ("STATISTICS", "INDEX_NAME"),
        ):
            schema = {"TRIGGERS": "TRIGGER_SCHEMA"}.get(table, "TABLE_SCHEMA")
            on = {"TRIGGERS": "EVENT_OBJECT_TABLE"}.get(table, "TABLE_NAME")
            cursor.execute(
                f"SELECT '{table}', {on}, {column} FROM information_schema.{table} "
                f"WHERE {schema}=DATABASE() AND {on} IN ({names})"
            )
            found += cursor.fetchall()
    return sorted(set(found))


@tag("migration_rollback")
class RoundTripTests(PurchasingCase):
    def test_empty_tables_are_removed_and_built_again_as_they_were(self):
        before = rules()
        self.assertEqual({table for kind, table, _name in before if kind == "TABLES"}, set(TABLES))
        try:
            MigrationExecutor(connection).migrate(
                [("cya_module_links", "0007_maintenance_assets"), ("cya_purchasing", None)]
            )
            self.assertEqual(rules(), [])
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
        self.assertEqual(rules(), before)


class ReverseGuardTests(PurchasingCase):
    def reverse(self, path):
        guard = import_module(path).refuse_reverse_with_rows
        with connection.schema_editor() as schema_editor:
            guard(apps, schema_editor)

    def test_the_rules_stay_while_a_table_holds_a_row(self):
        self.reverse("cya.purchasing.migrations.0002_database_rules")
        self.add("CATEGORY", "Fuel")
        with self.assertRaisesRegex(RuntimeError, "hold rows"):
            self.reverse("cya.purchasing.migrations.0002_database_rules")
        # The keys to other modules may go while nothing names their records.
        self.reverse("cya.module_links.migrations.0008_purchasing_references")
        self.assertEqual(PurchasingListValue.objects.count(), 1)
