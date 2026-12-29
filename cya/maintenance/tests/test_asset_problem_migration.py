"""Undo of the migrations that let a problem be about an asset (issue #836).

A core test, because it needs Vehicle checks, Equipment maintenance and Inventory together.
"""

# ruff: noqa: E402
from cya.testing.installed import require_full_install_for_tests

require_full_install_for_tests()

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import tag

from cya.deficiencies.models import Deficiency
from cya.maintenance.tests.test_asset_problem_database import (
    LINKS,
    RULES,
    AssetProblemDatabaseCase,
)

BEFORE = [
    ("cya_module_links", "0009_equipment_checklists"),
    ("cya_deficiencies", "0003_maintenance_file_purge_delivery"),
]
TABLES = ("deficiency", *(table for table, _name in RULES.CHILDREN))
TRIGGERS = (*RULES.CHANGED, *LINKS.CHANGED)


@tag("migration_rollback")
class AssetProblemMigrationTests(AssetProblemDatabaseCase):
    def migrate(self, targets=None):
        executor = MigrationExecutor(connection)
        executor.migrate(targets or executor.loader.graph.leaf_nodes())

    def definitions(self):
        """The changed tables, each with its parts in order of name, and the changed triggers."""
        found = {}
        with connection.cursor() as cursor:
            for table in TABLES:
                cursor.execute(f"SHOW CREATE TABLE `{table}`")
                found[table] = sorted(line.strip(" ,") for line in cursor.fetchone()[1].split("\n"))
            for name in TRIGGERS:
                cursor.execute(f"SHOW CREATE TRIGGER `{name}`")
                found[name] = cursor.fetchone()[2]
        return found

    def test_the_undo_round_trips_and_keeps_the_problems_of_vehicles(self):
        problem = self.problem(vehicle=self.vehicles[0])
        latest = self.definitions()
        try:
            self.migrate(BEFORE)
            earlier = self.definitions()
        finally:
            self.migrate()
        self.assertNotIn("asset", str(earlier))
        self.assertEqual(self.definitions(), latest)
        self.assertEqual(Deficiency.objects.get().pk, problem.pk)

    def test_a_problem_about_an_asset_is_not_dropped(self):
        problem = self.problem(**self.monitor[1][0])
        for target in BEFORE:
            try:
                with self.assertRaisesRegex(RuntimeError, "while a problem is about an asset"):
                    self.migrate([target])
            finally:
                self.migrate()
        self.assertEqual(Deficiency.all_subjects.get().pk, problem.pk)
