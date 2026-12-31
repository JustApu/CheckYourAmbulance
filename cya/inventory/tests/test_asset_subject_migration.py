"""Undo of the migrations that let a maintenance record name an asset (issue #812).

It is here, with the property asset's other round trips, so that CI's Inventory lane runs it
whenever a migration changes.
"""

from datetime import date

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import tag
from django.utils import timezone

from cya.maintenance import assets, rules, work
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.models import MaintenanceRule
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup
from cya.testing.equipment_checks import before_equipment_checks
from cya.testing.installed import requires_full_install
from cya.vehicle_checks.testing import Vehicle

YEARLY = rules.RuleText(name="Synthetic yearly test", time_amount=1, time_unit="years")
START = rules.Start(date(2026, 1, 1))


@tag("migration_rollback")
@requires_full_install
class AssetSubjectMigrationTests(InventoryAuditCleanup, AgencyCase):
    """The undo gives back the vehicle-only tables, and never drops an asset's row."""

    before = [
        ("cya_module_links", "0006_maintenance_files"),
        ("cya_maintenance", "0011_maintenance_alerts"),
    ]
    tables = ("maintenance_rule", "maintenance_work", "maintenance_work_draft")
    triggers = (
        "cya_maintenance_rule_version_bi",
        "cya_maintenance_completion_bi",
        "cya_maintenance_work_draft_bu",
    )

    def setUp(self):
        super().setUp()
        modules = {VEHICLE_CHECKS, INVENTORY, VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE}
        self.enterContext(test_agency_modules(modules))
        self.enterContext(test_agency_modules(modules, agency_id=str(self.org.pk)))
        with before_equipment_checks():  # their groups refuse the undo of a later migration
            for module in (VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE):
                bootstrap_maintenance_access(str(self.org.pk), module)
        self.vehicle = Vehicle.objects.create(organization=self.org, display_name="Synthetic 1")

    def definitions(self):
        """Each table with its parts in order of name: a key may be listed in another place."""
        found = {}
        with connection.cursor() as cursor:
            for table in self.tables:
                cursor.execute(f"SHOW CREATE TABLE `{table}`")
                found[table] = sorted(line.strip(" ,") for line in cursor.fetchone()[1].split("\n"))
            for trigger in self.triggers:
                cursor.execute(f"SHOW CREATE TRIGGER `{trigger}`")
                found[trigger] = cursor.fetchone()[2]
        return found

    def migrate(self, targets=None):
        executor = MigrationExecutor(connection)
        executor.migrate(targets or executor.loader.graph.leaf_nodes())

    def test_the_vehicle_only_shape_round_trips_with_its_rows(self):
        vehicle_id = str(self.vehicle.pk)
        rules.create_rule(vehicle_id=vehicle_id, text=YEARLY, start=START, **self.context())
        latest = self.definitions()
        try:
            self.migrate(self.before)
            earlier = self.definitions()
        finally:
            self.migrate()
        for table in self.tables:
            self.assertNotIn("asset", "\n".join(earlier[table]))
            (column,) = (line for line in earlier[table] if line.startswith("`vehicle_id`"))
            self.assertIn("COLLATE ascii_bin NOT NULL", column)
        for trigger in self.triggers:
            self.assertNotIn("asset", earlier[trigger])
        self.assertEqual(self.definitions(), latest)
        self.assertEqual(MaintenanceRule.objects.get().vehicle_id, vehicle_id)

    def test_an_assets_row_blocks_the_undo_before_anything_changes(self):
        def asset(tag_name):
            values = {"asset_tag": tag_name, "name": "Synthetic monitor"}
            created = assets.create_equipment_asset(values=values, **self.context())
            return {"asset_id": created.body["asset_id"], **self.context()}

        done = work.WorkText("REPAIR", timezone.now(), "Battery replaced", "Station 1")
        latest = self.definitions()
        for table, create in (
            (
                "maintenance_work_draft",
                lambda: work.save_draft(text=work.WorkText("REPAIR"), **asset("SYN-1")),
            ),
            ("maintenance_work", lambda: work.post_work(text=done, **asset("SYN-2"))),
            (
                "maintenance_rule",
                lambda: rules.create_rule(text=YEARLY, start=START, **asset("SYN-3")),
            ),
        ):
            with self.subTest(table=table):
                create()
                # The guard reads the tables in one order; each new row is in an earlier one.
                with self.assertRaisesRegex(RuntimeError, f"while {table} names assets"):
                    self.migrate(self.before)
                self.assertEqual(self.definitions(), latest)
