"""The audit target list renders today's guard text and agrees with the module registries
(issue #767)."""

import importlib
import re

from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase

from cya.core import audit_targets
from cya.core.audit_guard_operation import (
    CHECK_NAME,
    TRIGGER_NAME,
    SyncAuditTargetGuard,
    installed_modules,
)
from cya.routing import registries
from cya.routing.management.commands.schema_fingerprint import _collect_rows
from tools.schema_fingerprint import generate_fingerprint

LATEST = importlib.import_module("cya.inventory.migrations.0068_backdating_window_rules")
FULL = ("vehicle_checks", "inventory")
# Table names of each module that the other module's render must not mention.
INVENTORY_ONLY_TABLES = audit_targets.tables_of("inventory")
VEHICLE_CHECKS_ONLY_TABLES = audit_targets.tables_of("vehicle_checks")


def _names(text, tables):
    return [t for t in tables if re.search(rf"(?<![a-z_]){re.escape(t)}(?![a-z_])", text)]


class AuditTargetRenderTests(SimpleTestCase):
    def test_the_full_render_equals_inventory_0068_byte_for_byte(self):
        self.assertEqual(audit_targets.render_check(FULL), LATEST.AUDIT_TARGET_CHECK)
        self.assertEqual(audit_targets.render_guard(FULL), LATEST.CREATE_AUDIT_TARGET_GUARD)

    def test_the_list_has_35_unique_targets(self):
        types = [target.target_type for target in audit_targets.AUDIT_TARGETS]
        self.assertEqual(len(types), 35)
        self.assertEqual(len(set(types)), 35)

    def test_core_shared_and_inventory_name_no_ambulance_checks_table(self):
        for text in (
            audit_targets.render_check(("inventory",)),
            audit_targets.render_guard(("inventory",)),
        ):
            self.assertEqual(_names(text, VEHICLE_CHECKS_ONLY_TABLES), [])
        self.assertNotIn("'DEFICIENCY'", audit_targets.render_check(("inventory",)))

    def test_core_shared_and_ambulance_checks_name_no_inventory_table(self):
        for text in (
            audit_targets.render_check(("vehicle_checks",)),
            audit_targets.render_guard(("vehicle_checks",)),
        ):
            self.assertEqual(_names(text, INVENTORY_ONLY_TABLES), [])
        self.assertNotIn("'CATALOG_ITEM'", audit_targets.render_check(("vehicle_checks",)))

    def test_core_and_shared_alone_keep_the_core_and_stored_file_targets(self):
        check = audit_targets.render_check(())
        for target_type in ("USER", "ORGANIZATION", "COMMAND_RECEIPT", "STORED_FILE"):
            self.assertIn(f"'{target_type}'", check)
        self.assertNotIn("'DEFICIENCY'", check)

    def test_every_owner_is_core_shared_or_a_module_with_a_registry(self):
        owners = {target.module for target in audit_targets.AUDIT_TARGETS}
        self.assertLessEqual(
            owners, {"core", "shared", "vehicle_checks", "inventory"}, "unknown owner"
        )

    def test_the_list_and_the_registries_name_the_same_audit_targets(self):
        inventory = set(importlib.import_module("cya.inventory.registry").AUDIT_TARGET_MODELS)
        vehicle_checks = set(
            importlib.import_module("cya.vehicle_checks.registry").AUDIT_TARGET_MODELS
        )
        listed = {
            module: {t.target_type for t in audit_targets.AUDIT_TARGETS if t.module == module}
            for module in ("core", "shared", "vehicle_checks", "inventory")
        }
        self.assertEqual(listed["inventory"], inventory)
        self.assertEqual(listed["vehicle_checks"] | listed["shared"], vehicle_checks)
        self.assertEqual(listed["core"], {"USER", "ORGANIZATION", "COMMAND_RECEIPT"})
        # The collected registries (core and every installed module) cover the whole list.
        merged = set(registries.merged_mapping("AUDIT_TARGET_MODELS"))
        self.assertLessEqual(merged, {t.target_type for t in audit_targets.AUDIT_TARGETS})


class SyncAuditTargetGuardTests(TransactionTestCase):
    databases = {"default"}

    def setUp(self):
        self.original = (
            audit_targets.render_check(FULL),
            audit_targets.render_guard(FULL),
        )
        self.addCleanup(self._restore)

    def _restore(self):
        self._run(SyncAuditTargetGuard(modules=FULL))

    def _run(self, operation, *, backwards=False):
        statements = []

        def record(execute, sql, params, many, context):
            statements.append(sql)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record), connection.schema_editor() as editor:
            if backwards:
                operation.database_backwards("cya_core", editor, None, None)
            else:
                operation.database_forwards("cya_core", editor, None, None)
        return [s for s in statements if s.lstrip().upper().startswith(("ALTER", "DROP", "CREATE"))]

    def _fingerprint(self):
        with connection.cursor() as cursor:
            return generate_fingerprint(_collect_rows(cursor))

    def _stored(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS WHERE "
                "CONSTRAINT_SCHEMA = DATABASE() AND CONSTRAINT_NAME = %s",
                [CHECK_NAME],
            )
            check = cursor.fetchone()[0]
            cursor.execute(
                "SELECT ACTION_STATEMENT FROM information_schema.TRIGGERS WHERE "
                "TRIGGER_SCHEMA = DATABASE() AND TRIGGER_NAME = %s",
                [TRIGGER_NAME],
            )
            return check, cursor.fetchone()[0]

    def test_the_migrated_database_already_matches_the_full_render(self):
        before = self._fingerprint()
        self.assertEqual(installed_modules(connection), FULL)
        self.assertEqual(self._run(SyncAuditTargetGuard()), [])
        self.assertEqual(self._fingerprint()["hash"], before["hash"])

    def test_a_matching_guard_runs_no_ddl_and_keeps_its_fingerprint(self):
        before = self._fingerprint()
        self.assertEqual(self._run(SyncAuditTargetGuard(modules=FULL)), [])
        self.assertEqual(self._fingerprint()["hash"], before["hash"])

    def test_a_guard_that_differs_is_replaced_and_reverses_cleanly(self):
        before = self._fingerprint()
        statements = self._run(SyncAuditTargetGuard(modules=("inventory",)))
        self.assertTrue(statements)
        check, body = self._stored()
        self.assertNotIn("DEFICIENCY", check)
        self.assertNotIn("deficiency", body)
        self.assertNotEqual(self._fingerprint()["hash"], before["hash"])

        operation = SyncAuditTargetGuard(modules=("inventory",), reverse_modules=FULL)
        self.assertTrue(self._run(operation, backwards=True))
        self.assertEqual(self._fingerprint()["hash"], before["hash"])
        self.assertEqual(self._stored()[0], audit_targets.render_check(FULL))

    def test_the_operation_deconstructs_for_a_migration_file(self):
        name, args, kwargs = SyncAuditTargetGuard(
            modules=("inventory",), reverse_modules=FULL
        ).deconstruct()
        self.assertEqual((name, args), ("SyncAuditTargetGuard", []))
        self.assertEqual(kwargs, {"modules": ("inventory",), "reverse_modules": FULL})
