"""Safe reversal of equipment alert persistence (SPEC 19.0.0 MAL-3, issue #812)."""

from datetime import UTC, date, datetime

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import tag

from cya.maintenance import alerts, assets, rules
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.models import MaintenanceAlertEvent
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup
from cya.testing.equipment_checks import before_equipment_checks
from cya.testing.installed import requires_full_install
from cya.vehicle_checks.testing import Vehicle

YEARLY = rules.RuleText(name="Synthetic yearly alert test", time_amount=1, time_unit="years")


@tag("migration_rollback")
@requires_full_install
class EquipmentAlertMigrationTests(InventoryAuditCleanup, AgencyCase):
    def setUp(self):
        super().setUp()
        with before_equipment_checks():  # their groups refuse the undo of a later migration
            for module in (VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE):
                bootstrap_maintenance_access(str(self.org.pk), module)
        self.vehicle = Vehicle.objects.create(organization=self.org, display_name="Synthetic 1")

    def use_modules(self, modules):
        self.enterContext(test_agency_modules(modules))
        self.enterContext(test_agency_modules(modules, agency_id=str(self.org.pk)))

    def migrate(self, targets=None):
        executor = MigrationExecutor(connection)
        executor.migrate(targets or executor.loader.graph.leaf_nodes())

    def _create_due_asset_event(self):
        self.use_modules({EQUIPMENT_MAINTENANCE})
        made = assets.create_equipment_asset(
            values={"asset_tag": "SYN-ALERT-ROLLBACK", "name": "Synthetic monitor"},
            **self.context(),
        )
        rules.create_rule(
            asset_id=made.body["asset_id"],
            text=YEARLY,
            start=rules.Start(date(2025, 12, 15)),
            **self.context(),
        )
        alerts.notify_due_alerts(
            str(self.org.pk),
            ASSET_SCOPE,
            now=datetime(2026, 12, 15, 12, tzinfo=UTC),
        )

    def test_equipment_alert_event_refuses_reversal_before_schema_changes(self):
        self._create_due_asset_event()
        (event,) = MaintenanceAlertEvent.objects.filter(module=EQUIPMENT_MAINTENANCE)

        try:
            with self.assertRaisesRegex(
                RuntimeError, "cannot reverse equipment alert support while equipment events remain"
            ):
                self.migrate([("cya_maintenance", "0012_asset_subjects")])
            applied = MigrationRecorder(connection).applied_migrations()
        finally:
            self.migrate()  # The later migrations were undone first.

        self.assertIn(("cya_maintenance", "0013_equipment_alerts"), applied)
        self.assertTrue(MaintenanceAlertEvent.objects.filter(pk=event.pk).exists())

    def test_vehicle_alert_event_round_trips_through_vehicle_only_schema(self):
        self.use_modules({VEHICLE_MAINTENANCE})
        rules.create_rule(
            vehicle_id=str(self.vehicle.pk),
            text=YEARLY,
            start=rules.Start(date(2025, 12, 15)),
            **self.context(),
        )
        alerts.notify_due_alerts(
            str(self.org.pk),
            VEHICLE_SCOPE,
            now=datetime(2026, 12, 15, 12, tzinfo=UTC),
        )
        (event,) = MaintenanceAlertEvent.objects.filter(module=VEHICLE_MAINTENANCE)

        try:
            self.migrate([("cya_maintenance", "0012_asset_subjects")])
            self.assertTrue(MaintenanceAlertEvent.objects.filter(pk=event.pk).exists())
        finally:
            self.migrate()

        restored = MaintenanceAlertEvent.objects.get(pk=event.pk)
        self.assertEqual((restored.module, restored.subject_kind), (VEHICLE_MAINTENANCE, "vehicle"))
