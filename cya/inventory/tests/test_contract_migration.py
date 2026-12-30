"""Undo of the migrations that add warranties and service contracts (issue #813).

It is here, with the asset round trips, so that CI's Inventory lane runs it whenever a migration
changes.
"""

import uuid
from datetime import date, timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import tag
from django.utils import timezone

from cya.authorization.inventory_bootstrap import bootstrap_supplier_access
from cya.core.expiry_warnings import set_expiry_warnings
from cya.core.models import ExpiryWarningSetting
from cya.inventory import suppliers
from cya.maintenance import contract_alerts, contract_files, files, work
from cya.maintenance.alerts import AlertReport
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.contracts import ContractText, CoverChange, TermChange, create_contract
from cya.maintenance.models import (
    MaintenanceContract,
    MaintenanceContractAlertEvent,
    MaintenanceFile,
)
from cya.maintenance.subjects import VEHICLE_SCOPE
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

BEFORE = [
    ("cya_module_links", "0007_maintenance_assets"),
    ("cya_maintenance", "0013_equipment_alerts"),
    ("cya_core", "0005_inventory_expiry_scope"),
]


FILE = {
    "kind": "PDF",
    "original_sha256": "0" * 64,
    "content_hash": "0" * 64,
    "size_bytes": 1,
    "invoice": False,
}


@tag("migration_rollback")
@requires_full_install
class ContractMigrationTests(InventoryAuditCleanup, AgencyCase):
    """The undo gives back the earlier tables, and never drops a contract or what belongs to it."""

    def setUp(self):
        super().setUp()
        modules = {VEHICLE_CHECKS, INVENTORY, VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE}
        self.enterContext(test_agency_modules(modules))
        self.enterContext(test_agency_modules(modules, agency_id=str(self.org.pk)))
        with before_equipment_checks():  # their groups refuse the undo of a later migration
            for module in (VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE):
                bootstrap_maintenance_access(str(self.org.pk), module)
        bootstrap_supplier_access(str(self.org.pk))
        self.vehicle = Vehicle.objects.create(organization=self.org, display_name="Synthetic 1")

    def create(self, end_on=None):
        vendor = suppliers.create_supplier(
            values={"name": "Synthetic Garage", "service_vendor": True}, **self.context()
        ).body
        return create_contract(
            scope=VEHICLE_SCOPE,
            text=ContractText(
                kind="SERVICE", name="Synthetic plan", vendor_id=vendor["supplier_id"]
            ),
            terms=(TermChange(date(2026, 1, 1), end_on),),
            cover=(CoverChange("vehicle", (str(self.vehicle.pk),)),),
            **self.context(),
        ).body["contract_id"]

    def add_file(self, command, **owner):
        file = {**FILE, "stored_file_id": str(uuid.uuid4())}
        return command(scope=VEHICLE_SCOPE, **owner, **file, **self.context()).body["file_id"]

    def migrate(self, targets=None):
        executor = MigrationExecutor(connection)
        executor.migrate(targets or executor.loader.graph.leaf_nodes())

    def definitions(self):
        """The changed tables, each with its parts in order of name, and the changed trigger."""
        found = {}
        with connection.cursor() as cursor:
            for table in ("maintenance_file", "expiry_warning_setting"):
                cursor.execute(f"SHOW CREATE TABLE `{table}`")
                found[table] = sorted(line.strip(" ,") for line in cursor.fetchone()[1].split("\n"))
            cursor.execute("SHOW CREATE TRIGGER `cya_maintenance_file_bi`")
            found["trigger"] = cursor.fetchone()[2]
        return found

    def refuses(self, reason, target):
        """The undo stops before the migration that holds the rows, which stays applied."""
        try:
            with self.assertRaisesRegex(RuntimeError, reason):
                self.migrate([target])
        finally:
            self.migrate()

    def test_without_contracts_the_undo_round_trips_and_keeps_the_files_of_work(self):
        draft_id = work.save_draft(
            vehicle_id=str(self.vehicle.pk), text=work.WorkText("REPAIR"), **self.context()
        ).body["draft_id"]
        file_id = self.add_file(files.add_file, draft_id=draft_id)
        latest = self.definitions()
        try:
            self.migrate(BEFORE)
            earlier = self.definitions()
            with connection.cursor() as cursor:
                cursor.execute("SHOW TABLES LIKE 'maintenance\\_contract%'")
                left = cursor.fetchall()
                cursor.execute("SELECT id FROM maintenance_file")
                kept = cursor.fetchall()
        finally:
            self.migrate()
        self.assertEqual((left, kept), ((), ((file_id,),)))
        self.assertNotIn("contract", str(earlier))
        self.assertEqual(self.definitions(), latest)
        self.assertEqual(str(MaintenanceFile.objects.get().draft_id), draft_id)

    def test_a_contract_is_not_dropped(self):
        contract_id = self.create()
        self.refuses(
            "while there are maintenance contracts", ("cya_module_links", "0007_maintenance_assets")
        )
        self.assertEqual(str(MaintenanceContract.objects.get().pk), contract_id)

    def test_a_file_of_a_contract_is_not_dropped(self):
        file_id = self.add_file(
            contract_files.add_contract_file, contract_id=self.create(), about="vehicle"
        )
        self.refuses("the files of contracts", ("cya_maintenance", "0015_contract_rules"))
        self.assertEqual(str(MaintenanceFile.objects.get(contract__isnull=False).pk), file_id)

    def test_a_contract_alert_is_not_dropped(self):
        end = timezone.now() + timedelta(days=7)
        self.create(end.date())
        contract_alerts.notify_contract_alerts(
            str(self.org.pk), VEHICLE_SCOPE, AlertReport(), now=end + timedelta(days=1)
        )
        event = MaintenanceContractAlertEvent.objects.first()
        self.assertIsNotNone(event)
        self.refuses(
            "contract alerts while event history", ("cya_maintenance", "0016_contract_files")
        )
        self.assertTrue(MaintenanceContractAlertEvent.objects.filter(pk=event.pk).exists())
        self.assertIn(
            ("cya_maintenance", "0017_contract_alerts"),
            MigrationRecorder(connection).applied_migrations(),
        )

    def test_a_maintenance_warning_setting_is_not_dropped(self):
        set_expiry_warnings(scope="VEHICLE_MAINTENANCE", days=[30], **self.context())
        self.refuses("maintenance expiration warning", ("cya_core", "0005_inventory_expiry_scope"))
        self.assertTrue(ExpiryWarningSetting.objects.filter(scope="VEHICLE_MAINTENANCE").exists())
