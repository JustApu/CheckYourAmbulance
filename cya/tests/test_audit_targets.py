"""SyncAuditTargetGuard on MariaDB: no DDL when in step, replace when it differs, reverse
(issue #767)."""

from unittest import mock

from django.db import connection, connections
from django.test import TransactionTestCase

from cya.core import audit_targets
from cya.core.audit_guard_operation import (
    CHECK_NAME,
    TRIGGER_NAME,
    SyncAuditTargetGuard,
    installed_modules,
)
from cya.routing.management.commands.schema_fingerprint import _collect_rows
from tools.schema_fingerprint import generate_fingerprint

FULL = ("vehicle_checks", "inventory")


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

    def test_a_reversal_stops_naming_the_tables_it_is_about_to_drop(self):
        operation = SyncAuditTargetGuard(reverse_drops=("PROPERTY_CONFIRMATION_POLICY",))
        self.assertEqual(self._run(operation), [])
        self.assertTrue(self._run(operation, backwards=True))
        check, body = self._stored()
        self.assertNotIn("PROPERTY_CONFIRMATION_POLICY", check)
        self.assertNotIn("property_confirmation_policy", body)
        # Every other target stays, the rest of the module included.
        self.assertIn("LEGAL_HOLD", check)
        self.assertIn("legal_hold", body)

    def test_a_reversal_leaves_out_a_target_whose_table_is_already_gone(self):
        tables = connection.introspection.table_names()
        tables.remove("property_confirmation_policy")
        with mock.patch.object(connection.introspection, "table_names", return_value=tables):
            self.assertTrue(self._run(SyncAuditTargetGuard(), backwards=True))
        check, _body = self._stored()
        self.assertNotIn("PROPERTY_CONFIRMATION_POLICY", check)
        self.assertIn("LEGAL_HOLD", check)

    def test_the_operation_deconstructs_for_a_migration_file(self):
        name, args, kwargs = SyncAuditTargetGuard(
            modules=("inventory",), reverse_modules=FULL
        ).deconstruct()
        self.assertEqual((name, args), ("SyncAuditTargetGuard", []))
        self.assertEqual(kwargs, {"modules": ("inventory",), "reverse_modules": FULL})
        kwargs = SyncAuditTargetGuard(reverse_drops=("LEGAL_HOLD",)).deconstruct()[2]
        self.assertEqual(kwargs, {"reverse_drops": ("LEGAL_HOLD",)})


class SyncAuditTargetGuardRoutingTests(TransactionTestCase):
    """The router refuses agency apps on the routing database (TEN-4): no read, no DDL there."""

    databases = {"default", "routing"}

    def _statements(self, operation, *, backwards=False):
        statements = []

        def record(execute, sql, params, many, context):
            statements.append(sql)
            return execute(sql, params, many, context)

        routing = connections["routing"]
        with routing.execute_wrapper(record), routing.schema_editor() as editor:
            run = operation.database_backwards if backwards else operation.database_forwards
            run("cya_inventory", editor, None, None)
        return statements

    def test_the_routing_database_runs_no_introspection_and_no_ddl_forwards(self):
        self.assertEqual(self._statements(SyncAuditTargetGuard(modules=("inventory",))), [])

    def test_the_routing_database_runs_no_introspection_and_no_ddl_backwards(self):
        operation = SyncAuditTargetGuard(modules=("inventory",), reverse_modules=FULL)
        self.assertEqual(self._statements(operation, backwards=True), [])
