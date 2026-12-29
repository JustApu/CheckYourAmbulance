"""Undo of the migrations that let an obligation be about an asset (issue #838).

A core test, because it needs Vehicle checks, Equipment maintenance and Inventory together.
"""

# ruff: noqa: E402
from cya.testing.installed import require_full_install_for_tests

require_full_install_for_tests()

import importlib

from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import tag

from cya.checks.models import CheckObligationLink
from cya.maintenance.tests.test_asset_obligation_database import (
    AssetObligationDatabaseCase,
)
from cya.obligations.models import Obligation
from cya.obligations.tests.support import ObligationCase

OBLIGATIONS = importlib.import_module("cya.obligations.migrations.0004_asset_obligations")
CONDITIONS = importlib.import_module("cya.conditions.migrations.0003_asset_determinations")
CHECKS = importlib.import_module("cya.checks.migrations.0006_asset_links")
LINKS = importlib.import_module("cya.module_links.migrations.0012_asset_obligations")
BEFORE = [
    ("cya_module_links", "0011_asset_checks"),
    ("cya_checks", "0005_asset_checks"),
    ("cya_conditions", "0002_database_rules"),
    ("cya_obligations", "0003_vehicle_officer_roles"),
]
TABLES = ("obligation", "obligation_selection")
TRIGGERS = (*OBLIGATIONS.CHANGED, CONDITIONS.NAME, CHECKS.NAME, CHECKS.COMPLETION)


@tag("migration_rollback")
class UndoMixin:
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
                    {n: v for n, v in zip(names, row, strict=True) if v is not None}
                    for row in cursor.fetchall()
                ]
        return found


@tag("migration_rollback")
class VehicleObligationsSurviveTests(UndoMixin, ObligationCase):
    def test_the_undo_round_trips_and_keeps_the_obligations_of_vehicles(self):
        self.published_version()
        self.publish_schedule("test-0600")
        self.bind(reconcile=False)
        self.generate()
        latest, rows = self.definitions(), self.rows()
        self.assertTrue(rows)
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
        # The check that belongs to the type of the column stays, both ways.
        for found, null in ((latest, "DEFAULT NULL"), (earlier, "NOT NULL")):
            [column] = [row for row in found["obligation"] if row.startswith("`late_seconds`")]
            self.assertIn(null, column)
            self.assertIn("CHECK (`late_seconds` >= 0)", column)
        self.assertEqual(self.definitions(), latest)


@tag("migration_rollback")
class AssetObligationsRefuseTests(UndoMixin, AssetObligationDatabaseCase):
    def test_a_row_about_an_asset_is_not_dropped(self):
        """Every undo starts with that of cya_module_links, so the other guards are asked directly."""
        row, chosen = self.owed()
        self.refused("while an obligation is about an asset", OBLIGATIONS, LINKS)
        self.linked(row, 11)
        self.refused("while a link is about an asset", CHECKS)
        with transaction.atomic():
            stamp = self.job(12)
            ended = self.supersede(stamp, row)
            self.select(stamp, row, chosen, selected=False, supersession_determination=ended)
        self.refused("while a determination is about an asset", CONDITIONS)
        try:
            with self.assertRaisesRegex(RuntimeError, "is about an asset"):
                self.migrate(BEFORE)
        finally:
            self.migrate()
        self.assertEqual(Obligation.all_subjects.get().pk, row.pk)
        self.assertEqual(CheckObligationLink.objects.get().obligation_id, row.pk)

    def refused(self, message, *undone):
        for migration in undone:
            with (
                self.subTest(migration.__name__),
                self.assertRaisesRegex(RuntimeError, message),
                connection.schema_editor() as editor,
            ):
                migration.refuse_reverse_with_rows(None, editor)
