"""Undo of the migration that keeps the events of the email about checks (issue #843)."""

# ruff: noqa: E402
from cya.testing.installed import require_full_install_for_tests

require_full_install_for_tests()

from unittest.mock import patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import tag
from django.utils import timezone

from cya.equipment_maintenance import check_alerts
from cya.equipment_maintenance.models import EquipmentCheckAlert, EquipmentCheckAlertEvent
from cya.equipment_maintenance.tests.test_schedules import ScheduleCase
from cya.maintenance.alerts import AlertReport

MODELS = (EquipmentCheckAlertEvent, EquipmentCheckAlert)
TABLES = ("equipment_check_alert_event", "equipment_check_alert")


@tag("migration_rollback")
class AlertMigrationTests(ScheduleCase):
    def migrate(self, name=None):
        executor = MigrationExecutor(connection)
        executor.migrate(
            [("cya_equipment_maintenance", name)] if name else executor.loader.graph.leaf_nodes()
        )

    def definitions(self):
        found = {}
        with connection.cursor() as cursor:
            for table in TABLES:
                cursor.execute(f"SHOW CREATE TABLE `{table}`")
                found[table] = sorted(line.strip(" ,") for line in cursor.fetchone()[1].split("\n"))
                for suffix in ("bi", "bu", "bd"):
                    cursor.execute(f"SHOW CREATE TRIGGER `cya_{table}_{suffix}`")
                    found[table, suffix] = cursor.fetchone()[2]
        return found

    def tell(self):
        """One event of an overdue check, as the daily job writes it."""
        text = {"asset_name": "MONITOR-3", "check_name": "check due", "state": "overdue"}
        key = (self.asset_id, timezone.now(), None, None, None)
        report = AlertReport()
        with patch.object(
            check_alerts, "alerts_now", return_value={key: (self.checklist_id, text)}
        ):
            check_alerts.notify_check_alerts(str(self.org.pk), report)
        self.assertEqual((report.errors, report.transitions), (0, 1))

    def test_the_undo_round_trips_until_there_is_an_event(self):
        latest = self.definitions()
        try:
            self.migrate("0007_schedule_zone_change")
            self.assertFalse(set(TABLES) & set(connection.introspection.table_names()))
        finally:
            self.migrate()
        self.assertEqual(self.definitions(), latest)
        self.tell()
        rows = [list(model.objects.order_by("pk").values()) for model in MODELS]
        self.assertTrue(all(rows))
        with self.assertRaisesRegex(RuntimeError, "while event history exists"):
            self.migrate("0007_schedule_zone_change")
        self.assertEqual(self.definitions(), latest)
        self.assertEqual([list(model.objects.order_by("pk").values()) for model in MODELS], rows)
