"""Undo of the migrations that let a session and a check be about an asset (issue #837).

A core test, because it needs Vehicle checks, Equipment maintenance and Inventory together.
"""

# ruff: noqa: E402
from cya.testing.installed import require_full_install_for_tests

require_full_install_for_tests()

import importlib

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import tag

from cya.checks.commands import record_check
from cya.checks.models import CheckRecord
from cya.inspections.commands import open_or_join_session
from cya.inspections.models import InspectionSession
from cya.maintenance.tests.test_asset_check_database import AssetCheckDatabaseCase
from cya.maintenance.tests.test_asset_problem_database import VERIFICATION

SESSIONS = importlib.import_module("cya.inspections.migrations.0004_asset_sessions")
CHECKS = importlib.import_module("cya.checks.migrations.0005_asset_checks")
LINKS = importlib.import_module("cya.module_links.migrations.0011_asset_checks")
BEFORE = [
    ("cya_module_links", "0010_asset_problems"),
    ("cya_deficiencies", "0005_asset_problem_rules"),
    ("cya_checks", "0004_vehicle_officer_roles"),
    ("cya_inspections", "0003_vehicle_officer_roles"),
]
TABLES = tuple(LINKS.SUBJECTS)
TRIGGERS = (*SESSIONS.CHANGED, CHECKS.NAME, *VERIFICATION.CHANGED)


@tag("migration_rollback")
class AssetCheckMigrationTests(AssetCheckDatabaseCase):
    def migrate(self, targets=None):
        executor = MigrationExecutor(connection)
        executor.migrate(targets or executor.loader.graph.leaf_nodes())

    def definitions(self):
        """Both tables, each with its parts in order of name, and every trigger concerned."""
        found = {}
        with connection.cursor() as cursor:
            for table in TABLES:
                cursor.execute(f"SHOW CREATE TABLE `{table}`")
                found[table] = sorted(line.strip(" ,") for line in cursor.fetchone()[1].split("\n"))
            cursor.execute(
                "SELECT trigger_name, action_statement FROM information_schema.triggers"
                " WHERE trigger_schema=DATABASE()"
            )
            found["triggers"] = {
                name: text
                for name, text in cursor.fetchall()
                if name in TRIGGERS or name in LINKS.TRIGGERS
            }
        return found

    def rows(self):
        """The stored vehicle rows, without the columns that only an asset's row fills."""
        found = []
        with connection.cursor() as cursor:
            for table in TABLES:
                cursor.execute(f"SELECT * FROM `{table}` ORDER BY id")
                names = [column[0] for column in cursor.description]
                found += [
                    {
                        name: value
                        for name, value in zip(names, row, strict=True)
                        if value is not None
                    }
                    for row in cursor.fetchall()
                ]
        return found

    def test_the_undo_round_trips_and_keeps_the_checks_of_vehicles(self):
        version = self.published_version()
        vehicle_id = str(self.vehicles[0].pk)
        session = open_or_join_session(
            vehicle_id=vehicle_id, template_id=str(self.template.pk), **self.context(self.crew)
        ).body["session_id"]
        record_check(
            vehicle_id=vehicle_id,
            item_id=str(self.suction.pk),
            checklist_version_id=version,
            outcome="PASSED",
            session_id=session,
            **self.context(self.crew),
        )
        latest, rows = self.definitions(), self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(set(latest["triggers"]), {*TRIGGERS, *LINKS.TRIGGERS})
        try:
            self.migrate(BEFORE)
            earlier, kept = self.definitions(), self.rows()
        finally:
            self.migrate()
        self.assertEqual(kept, rows)
        self.assertEqual(self.rows(), rows)
        self.assertEqual(set(earlier["triggers"]), set(TRIGGERS))
        for table in TABLES:
            self.assertNotIn("asset", str(earlier[table]))
        self.assertEqual(self.definitions(), latest)

    def test_a_row_about_an_asset_is_not_dropped(self):
        """Every undo starts with that of cya_module_links, so the other guards are asked directly."""
        session = self.start(**self.subject(self.monitor))
        self.refused("while a session is about an asset", SESSIONS, LINKS)
        check = self.check(self.power)
        self.refused("while a check is about an asset", CHECKS, VERIFICATION)
        try:
            with self.assertRaisesRegex(RuntimeError, "is about an asset"):
                self.migrate(BEFORE)
        finally:
            self.migrate()
        self.assertEqual(InspectionSession.all_subjects.get().pk, session.pk)
        self.assertEqual(CheckRecord.all_subjects.get().pk, check.pk)

    def refused(self, message, *undone):
        for migration in undone:
            with (
                self.subTest(migration.__name__),
                self.assertRaisesRegex(RuntimeError, message),
                connection.schema_editor() as editor,
            ):
                migration.refuse_reverse_with_rows(None, editor)
