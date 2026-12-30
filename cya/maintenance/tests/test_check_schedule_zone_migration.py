"""Undo of the migration that lets a zone change write check schedules (issue #839).

A core test, because the zone change itself comes with Vehicle checks.
"""

# ruff: noqa: E402
from cya.testing.installed import require_full_install_for_tests

require_full_install_for_tests()

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import tag

from cya.equipment_maintenance.models import EquipmentCheckSchedule
from cya.equipment_maintenance.tests.test_schedules import ZoneScheduleCase


@tag("migration_rollback")
class ZoneMigrationTests(ZoneScheduleCase):
    def migrate(self, name=None):
        """To a migration of the module, or to the newest one of all."""
        executor = MigrationExecutor(connection)
        executor.migrate(
            [("cya_equipment_maintenance", name)] if name else executor.loader.graph.leaf_nodes()
        )

    def definition(self):
        with connection.cursor() as cursor:
            cursor.execute("SHOW CREATE TABLE `equipment_check_schedule`")
            table = sorted(line.strip(" ,") for line in cursor.fetchone()[1].split("\n"))
            cursor.execute("SHOW CREATE TRIGGER `cya_equipment_check_schedule_bi`")
            return table, cursor.fetchone()[2]

    def test_the_undo_round_trips_until_a_zone_change_wrote_a_revision(self):
        self.set()
        latest, rows = self.definition(), list(EquipmentCheckSchedule.objects.values())
        try:
            self.migrate("0006_check_template_rules")
            earlier = self.definition()
        finally:
            self.migrate()
        self.assertNotEqual(earlier, latest)
        self.assertNotIn("SCHEDULE_ZONE_CHANGE", earlier[1])
        self.assertEqual(self.definition(), latest)
        self.assertEqual(list(EquipmentCheckSchedule.objects.values()), rows)
        self.change()
        try:
            with self.assertRaisesRegex(RuntimeError, "a revision of a time zone change"):
                self.migrate("0006_check_template_rules")
        finally:
            self.migrate()  # Later migrations were undone before the refusal.
        self.assertEqual(self.definition(), latest)
        self.assertEqual(len(self.rows()), 2)
