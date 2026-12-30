"""Safe reversal of the groups for equipment checks (SPEC 22.0.0 MAZ-1, issue #832)."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import tag

from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.models import MaintenanceGrant
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup
from cya.testing.equipment_checks import before_equipment_checks
from cya.testing.installed import requires_full_install

BEFORE = [("cya_maintenance", "0017_contract_alerts")]
THIS = ("cya_maintenance", "0018_equipment_check_groups")


@tag("migration_rollback")
@requires_full_install
class EquipmentCheckGroupMigrationTests(InventoryAuditCleanup, AgencyCase):
    def give_starting_grants(self):
        for module in (VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE):
            bootstrap_maintenance_access(str(self.org.pk), module)

    def migrate(self, targets=None):
        executor = MigrationExecutor(connection)
        executor.migrate(targets or executor.loader.graph.leaf_nodes())

    def rows(self):
        return list(MaintenanceGrant.objects.order_by("id").values())

    def test_it_is_not_reversed_while_a_grant_names_a_new_group(self):
        self.give_starting_grants()
        before = self.rows()
        with self.assertRaisesRegex(RuntimeError, "cannot reverse the equipment check groups"):
            self.migrate(BEFORE)
        self.assertIn(THIS, MigrationRecorder(connection).applied_migrations())
        self.assertEqual(self.rows(), before)

    def test_older_grants_go_back_and_forward_unchanged(self):
        with before_equipment_checks():
            self.give_starting_grants()
        before = self.rows()
        try:
            self.migrate(BEFORE)
            self.assertEqual(self.rows(), before)
        finally:
            self.migrate()
        self.assertEqual(self.rows(), before)
