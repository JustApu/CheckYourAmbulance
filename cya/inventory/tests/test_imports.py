"""Inventory import preview and command tests (SPEC IRP-4, issue #605)."""

from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import RequestFactory
from django.test.signals import template_rendered

from cya.core.audit_commands import CommandRefused
from cya.core.models import AuditEvent
from cya.inventory.import_exports import export_kinds, export_records
from cya.inventory.import_planner import build_plan, import_inventory
from cya.inventory.import_views import export_page, import_page, import_templates
from cya.inventory.imports import parse_upload, render_csv_zip, render_xlsx
from cya.inventory.models import (
    CatalogItem,
    InventoryCount,
    InventoryCountLine,
    InventoryImportRecord,
    InventoryReceipt,
    LedgerLine,
    LedgerTransaction,
    StockThreshold,
    StorageLocation,
    Supplier,
)
from cya.inventory.tests.test_allocation import AllocationCase
from cya.inventory.tests.test_ledger import LATER
from cya.routing.modules import INVENTORY, test_agency_modules


class ImportCase(AllocationCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.conf import settings

        if getattr(settings, "CYA_TEST_WITHOUT_IMPORT_TRIGGERS", False):
            with connection.cursor() as cursor:
                cursor.execute("SHOW TRIGGERS")
                triggers = [row[0] for row in cursor.fetchall()]
                for trigger in triggers:
                    cursor.execute(f"DROP TRIGGER IF EXISTS `{trigger}`")
                cursor.execute("SET FOREIGN_KEY_CHECKS=0")
                for table, index in (
                    ("inventory_receipt_event", "inv_receipt_evt_command"),
                    ("inventory_count_event", "inv_count_evt_command"),
                ):
                    cursor.execute(f"SHOW INDEX FROM {table} WHERE Key_name = %s", [index])
                    if cursor.fetchone():
                        cursor.execute(f"ALTER TABLE {table} DROP INDEX {index}")
                cursor.execute("SET FOREIGN_KEY_CHECKS=1")
        cls._temporary_import_table = False
        with connection.cursor() as cursor:
            present = "inventory_import_record" in connection.introspection.table_names(cursor)
        if not present:
            with connection.schema_editor() as editor:
                editor.create_model(InventoryImportRecord)
            cls._temporary_import_table = True

    @classmethod
    def tearDownClass(cls):
        if cls._temporary_import_table:
            with connection.schema_editor() as editor:
                editor.delete_model(InventoryImportRecord)
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        from cya.inventory.receipt_types import ensure_default_receipt_types

        ensure_default_receipt_types(str(self.org.pk))

    def files(self, **records):
        return render_csv_zip(records)

    def preview(self, data, actor=None, filename="import.zip"):
        parsed = parse_upload(filename, data)
        self.assertTrue(parsed.ok, parsed.errors)
        return build_plan(actor or self.admin, parsed)

    def confirm(self, data, token, actor=None, filename="import.zip"):
        with test_agency_modules({INVENTORY}):
            return import_inventory(
                data=data,
                filename=filename,
                token=token,
                **self.context(actor),
            )


class ImportPreviewTests(ImportCase):
    def test_preview_writes_nothing_and_reports_permission_denials(self):
        catalog = {
            "item_internal_id": "NEW-1",
            "name": "Synthetic new item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        data = self.files(catalog=[catalog])
        before = (
            CatalogItem.objects.count(),
            AuditEvent.objects.count(),
            InventoryImportRecord.objects.count(),
        )
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.counts["CREATE"], 1)
        self.assertEqual(
            before,
            (
                CatalogItem.objects.count(),
                AuditEvent.objects.count(),
                InventoryImportRecord.objects.count(),
            ),
        )
        denied = self.preview(data, self.supervisor)
        self.assertIn("PERMISSION_DENIED", {error.code for error in denied.errors})

    def test_catalog_locations_units_barcodes_and_suppliers_apply(self):
        catalog = {
            "item_internal_id": "NEW-1",
            "name": "Synthetic new item",
            "base_unit": "each",
            "description": "Synthetic description",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        variant = {
            "item_internal_id": "NEW-1",
            "variant_internal_id": "NEW-1-S",
            "attributes": '{"Size":"S"}',
            "active": "TRUE",
        }
        location = {
            "parent_path": "[]",
            "name": "Synthetic new shelf",
            "kind": "ORDINARY",
            "state": "ACTIVE",
        }
        supplier = {"name": "Synthetic new supplier", "active": "TRUE"}
        unit = {
            "item_internal_id": "NEW-1",
            "variant_internal_id": "NEW-1-S",
            "unit": "box",
            "base_quantity": "10",
            "state": "ACTIVE",
        }
        barcode = {
            "code": "00012345678905",
            "item_internal_id": "NEW-1",
            "variant_internal_id": "NEW-1-S",
            "unit": "box",
            "state": "ACTIVE",
        }
        data = self.files(
            catalog=[catalog],
            variants=[variant],
            locations=[location],
            suppliers=[supplier],
            units=[unit],
            barcodes=[barcode],
        )
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        result = self.confirm(data, plan.token)
        self.assertEqual(result.body["counts"]["CREATE"], 6)
        item = CatalogItem.objects.get(internal_id="NEW-1")
        self.assertEqual(item.variants.get().internal_id, "NEW-1-S")
        self.assertEqual(item.unit_conversions.get().base_quantity, 10)
        self.assertEqual(item.barcodes.get().code, "00012345678905")
        self.assertTrue(Supplier.objects.filter(name="Synthetic new supplier").exists())
        self.assertTrue(StorageLocation.objects.filter(name="Synthetic new shelf").exists())
        self.assertEqual(InventoryImportRecord.objects.count(), 6)

    def test_opening_balances_receipts_counts_prices_and_thresholds_apply(self):
        self.post("RECEIPT", [self.line(self.shelf, 5, lot="COUNT-LOT")])
        opening = {
            "opening_key": "OPEN-1",
            "item_internal_id": "GLV-1",
            "location_path": '["Synthetic supply shelf"]',
            "quantity": "5",
            "lot": "L1",
            "expiry": LATER,
            "unit_cost": "2.50",
        }
        threshold = {
            "scope": "DIRECT",
            "location_path": '["Synthetic supply shelf"]',
            "item_internal_id": "GLV-1",
            "minimum": "1",
            "target": "5",
            "clear": "FALSE",
        }
        receipt = {
            "receipt_key": "RCPT-1",
            "source_type": "OTHER",
            "source_text": "Synthetic donation",
            "receipt_type": "Other",
            "received_on": "2026-12-01",
        }
        receipt_line = {
            "receipt_key": "RCPT-1",
            "line_number": "1",
            "item_internal_id": "GLV-1",
            "quantity": "3",
            "location_path": '["Synthetic supply shelf"]',
            "lot": "L2",
            "expiry": LATER,
        }
        count = {
            "count_key": "COUNT-1",
            "scope_location_path": '["Synthetic supply shelf"]',
            "title": "Synthetic imported count",
        }
        count_line = {
            "count_key": "COUNT-1",
            "line_number": "1",
            "location_path": '["Synthetic supply shelf"]',
            "item_internal_id": "GLV-1",
            "lot": "COUNT-LOT",
            "expiry": LATER,
            "counted_quantity": "4",
            "finding": "COUNTED",
        }
        supplier = {"name": "Synthetic supplier", "active": "TRUE"}
        price = {
            "supplier_name": "Synthetic supplier",
            "item_internal_id": "GLV-1",
            "supplier_item_code": "SUP-1",
            "price": "1.25",
            "quoted_on": "2026-12-01",
        }
        data = self.files(
            opening_balances=[opening],
            thresholds=[threshold],
            receipts=[receipt],
            receipt_lines=[receipt_line],
            counts=[count],
            count_lines=[count_line],
            suppliers=[supplier],
            supplier_prices=[price],
        )
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        result = self.confirm(data, plan.token)
        self.assertEqual(result.body["counts"]["CREATE"], 6)
        self.assertEqual(
            LedgerTransaction.objects.filter(transaction_type="OPENING_BALANCE").count(), 1
        )
        self.assertEqual(InventoryReceipt.objects.count(), 1)
        self.assertEqual(InventoryCount.objects.get().status, "FINISHED")
        self.assertEqual(StockThreshold.objects.count(), 1)
        line = InventoryCountLine.objects.get()
        self.assertEqual(line.counter_id, self.admin.pk)
        self.assertEqual(
            line.counted_at, InventoryImportRecord.objects.get(kind="counts").recorded_at
        )
        self.assertEqual(
            AuditEvent.objects.filter(action="INVENTORY_IMPORT", outcome="SUCCEEDED").count(),
            1,
        )
        exported = export_records(
            self.admin,
            set(__import__("cya.inventory.imports", fromlist=["IMPORT_ORDER"]).IMPORT_ORDER),
        )
        exported_xlsx = render_xlsx(exported)
        again = self.preview(exported_xlsx, filename="export.xlsx")
        self.assertTrue(again.ok, again.errors)
        self.assertEqual({record.action for record in again.records}, {"UNCHANGED"})
        result = self.confirm(exported_xlsx, again.token, filename="export.xlsx")
        self.assertEqual(result.body["counts"]["UNCHANGED"], len(again.records))

    def test_one_file_can_create_and_reference_every_record_type(self):
        records = {
            "catalog": [
                {
                    "item_internal_id": "NEW-1",
                    "name": "Synthetic imported item",
                    "base_unit": "each",
                    "kind": "INVENTORY",
                    "tracking_mode": "CONSUMABLE",
                    "lot_policy": "OPTIONAL",
                    "expiry_policy": "OPTIONAL",
                    "active": "TRUE",
                }
            ],
            "variants": [
                {
                    "item_internal_id": "NEW-1",
                    "variant_internal_id": "NEW-1-S",
                    "attributes": '{"Size":"S"}',
                    "active": "TRUE",
                }
            ],
            "locations": [
                {
                    "parent_path": "[]",
                    "name": "Imported shelf",
                    "kind": "ORDINARY",
                    "state": "ACTIVE",
                }
            ],
            "suppliers": [{"name": "Imported supplier", "active": "TRUE"}],
            "units": [
                {
                    "item_internal_id": "NEW-1",
                    "variant_internal_id": "NEW-1-S",
                    "unit": "box",
                    "base_quantity": "2",
                    "state": "ACTIVE",
                }
            ],
            "barcodes": [
                {
                    "code": "00012345678905",
                    "item_internal_id": "NEW-1",
                    "variant_internal_id": "NEW-1-S",
                    "unit": "box",
                    "state": "ACTIVE",
                }
            ],
            "opening_balances": [
                {
                    "opening_key": "OPEN-NEW",
                    "item_internal_id": "NEW-1",
                    "variant_internal_id": "NEW-1-S",
                    "location_path": '["Imported shelf"]',
                    "quantity": "5",
                    "lot": "OPEN",
                    "expiry": LATER,
                    "unit_cost": "1.25",
                }
            ],
            "thresholds": [
                {
                    "scope": "DIRECT",
                    "location_path": '["Imported shelf"]',
                    "item_internal_id": "NEW-1",
                    "minimum": "1",
                    "target": "5",
                    "clear": "FALSE",
                }
            ],
            "receipts": [
                {
                    "receipt_key": "RCPT-NEW",
                    "source_type": "SUPPLIER",
                    "supplier_name": "Imported supplier",
                    "receipt_type": "Other",
                    "received_on": "2026-12-01",
                }
            ],
            "receipt_lines": [
                {
                    "receipt_key": "RCPT-NEW",
                    "line_number": "1",
                    "item_internal_id": "NEW-1",
                    "variant_internal_id": "NEW-1-S",
                    "quantity": "3",
                    "location_path": '["Imported shelf"]',
                    "lot": "OPEN",
                    "expiry": LATER,
                    "unit_cost": "1.10",
                }
            ],
            "counts": [
                {
                    "count_key": "COUNT-NEW",
                    "scope_location_path": '["Imported shelf"]',
                    "item_internal_id": "NEW-1",
                    "variant_internal_id": "NEW-1-S",
                    "title": "Imported count",
                }
            ],
            "count_lines": [
                {
                    "count_key": "COUNT-NEW",
                    "line_number": "1",
                    "location_path": '["Imported shelf"]',
                    "item_internal_id": "NEW-1",
                    "variant_internal_id": "NEW-1-S",
                    "lot": "OPEN",
                    "expiry": LATER,
                    "counted_quantity": "4",
                    "finding": "COUNTED",
                }
            ],
            "supplier_prices": [
                {
                    "supplier_name": "Imported supplier",
                    "item_internal_id": "NEW-1",
                    "variant_internal_id": "NEW-1-S",
                    "supplier_item_code": "SUP-NEW",
                    "price": "1.25",
                    "quoted_on": "2026-12-01",
                },
                {
                    "supplier_name": "Imported supplier",
                    "item_internal_id": "NEW-1",
                    "variant_internal_id": "NEW-1-S",
                    "supplier_item_code": "SUP-NEW",
                    "price": "1.50",
                    "quoted_on": "2026-12-02",
                },
            ],
        }
        data = self.files(**records)
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        result = self.confirm(data, plan.token)
        self.assertEqual(result.body["counts"]["CREATE"], 12)
        item = CatalogItem.objects.get(internal_id="NEW-1")
        self.assertEqual(item.variants.get().internal_id, "NEW-1-S")
        self.assertEqual(item.unit_conversions.get().base_quantity, 2)
        self.assertEqual(item.barcodes.get().code, "00012345678905")
        self.assertTrue(StorageLocation.objects.filter(name="Imported shelf").exists())
        supplier = Supplier.objects.get(name="Imported supplier")
        self.assertTrue(supplier.active)
        self.assertEqual(supplier.catalog_items.get().supplier_item_code, "SUP-NEW")
        self.assertEqual(supplier.catalog_items.get().quotes.count(), 2)
        self.assertEqual(InventoryReceipt.objects.get().status, "POSTED")
        self.assertEqual(InventoryCount.objects.get().status, "FINISHED")
        self.assertEqual(InventoryCountLine.objects.get().counter_id, self.admin.pk)
        self.assertEqual(
            StockThreshold.objects.get(item=item, location__name="Imported shelf").scope,
            "DIRECT",
        )
        self.assertEqual(
            LedgerTransaction.objects.filter(transaction_type="OPENING_BALANCE").count(), 1
        )

    def test_expired_opening_balance_uses_planned_location_rules_at_preview(self):
        expired = "2020-01-01"
        catalog = {
            "item_internal_id": "EXP-1",
            "name": "Synthetic expiring item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        location = {
            "parent_path": "[]",
            "name": "Synthetic expired-stock shelf",
            "kind": "ORDINARY",
            "state": "ACTIVE",
        }
        opening = {
            "opening_key": "OPEN-EXPIRED",
            "item_internal_id": "EXP-1",
            "location_path": '["Synthetic expired-stock shelf"]',
            "quantity": "2",
            "lot": "OLD",
            "expiry": expired,
        }
        data = self.files(catalog=[catalog], locations=[location], opening_balances=[opening])
        parsed = parse_upload("import.zip", data)
        self.assertTrue(parsed.ok, parsed.errors)
        plan = build_plan(self.admin, parsed)
        self.assertFalse(plan.ok)
        error = next(error for error in plan.errors if error.kind == "opening_balances")
        self.assertEqual((error.code, error.source.row), ("STOCK_EXPIRED", 2))

        location["kind"] = "QUARANTINE"
        data = self.files(catalog=[catalog], locations=[location], opening_balances=[opening])
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        result = self.confirm(data, plan.token)
        self.assertEqual(result.body["counts"]["CREATE"], 3)
        self.assertTrue(
            StorageLocation.objects.filter(
                name="Synthetic expired-stock shelf", kind="QUARANTINE"
            ).exists()
        )

    def test_planned_packaging_unit_and_policy_changes_are_used_by_preview(self):
        catalog = {
            "item_internal_id": "NEW-UNIT-ITEM",
            "name": "Synthetic boxed item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "REQUIRED",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        unit = {
            "item_internal_id": "NEW-UNIT-ITEM",
            "unit": "box",
            "base_quantity": "6",
            "state": "ACTIVE",
        }
        location = {
            "parent_path": "[]",
            "name": "Synthetic unit shelf",
            "kind": "ORDINARY",
            "state": "ACTIVE",
        }
        opening = {
            "opening_key": "OPEN-BOX",
            "item_internal_id": "NEW-UNIT-ITEM",
            "location_path": '["Synthetic unit shelf"]',
            "quantity": "3",
            "unit": "box",
            "lot": "BOX-LOT",
            "expiry": LATER,
        }
        data = self.files(
            catalog=[catalog], units=[unit], locations=[location], opening_balances=[opening]
        )
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        self.confirm(data, plan.token)
        line = LedgerLine.objects.get(ledger_transaction__transaction_type="OPENING_BALANCE")
        self.assertEqual((line.base_quantity, line.unit), (18, "box"))

        self.create_item(internal_id="POLICY-ITEM", lot_policy="OPTIONAL", expiry_policy="OPTIONAL")
        changed = {
            **catalog,
            "item_internal_id": "POLICY-ITEM",
            "name": "Synthetic policy item",
            "lot_policy": "NOT_TRACKED",
            "expiry_policy": "NOT_TRACKED",
        }
        with_values = {
            **opening,
            "opening_key": "OPEN-POLICY",
            "item_internal_id": "POLICY-ITEM",
            "location_path": '["Synthetic supply shelf"]',
            "unit": "",
            "lot": "BOX-LOT",
            "expiry": LATER,
        }
        data = self.files(catalog=[changed], opening_balances=[with_values])
        plan = self.preview(data)
        self.assertIn("LOT_NOT_TRACKED", {error.code for error in plan.errors})

    def test_expired_receipt_line_for_planned_location_is_a_row_error(self):
        expired = "2020-01-01"
        catalog = {
            "item_internal_id": "EXP-R",
            "name": "Synthetic expiring receipt item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        location = {
            "parent_path": "[]",
            "name": "Synthetic receipt expired shelf",
            "kind": "ORDINARY",
            "state": "ACTIVE",
        }
        receipt = {
            "receipt_key": "RCPT-EXP",
            "source_type": "OTHER",
            "source_text": "Synthetic expired receipt",
            "receipt_type": "Other",
            "received_on": "2026-12-01",
        }
        line = {
            "receipt_key": "RCPT-EXP",
            "line_number": "1",
            "item_internal_id": "EXP-R",
            "quantity": "1",
            "location_path": '["Synthetic receipt expired shelf"]',
            "lot": "OLD",
            "expiry": expired,
        }
        data = self.files(
            catalog=[catalog],
            locations=[location],
            receipts=[receipt],
            receipt_lines=[line],
        )
        parsed = parse_upload("import.zip", data)
        self.assertTrue(parsed.ok, parsed.errors)
        plan = build_plan(self.admin, parsed)
        self.assertFalse(plan.ok)
        error = next(error for error in plan.errors if error.kind == "receipt_lines")
        self.assertEqual((error.code, error.source.row), ("STOCK_EXPIRED", 2))

    def test_preview_groups_show_identity_changes_and_error_details(self):
        from cya.inventory.import_preview import build_preview
        from cya.inventory.import_views import REFUSALS

        changed = {
            "item_internal_id": "GLV-1",
            "name": "Synthetic renamed glove",
            "base_unit": "each",
            "category": "Trauma",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "REQUIRED",
            "active": "TRUE",
        }
        data = self.files(catalog=[changed])
        parsed = parse_upload("import.zip", data)
        self.assertTrue(parsed.ok, parsed.errors)
        plan = build_plan(self.admin, parsed)
        self.assertTrue(plan.ok, plan.errors)
        summary, groups = build_preview(plan, parsed, REFUSALS)
        self.assertEqual(summary["CHANGE"], 1)
        group = next(group for group in groups if group["kind"] == "catalog")
        row = next(row for row in group["rows"] if row["action"] == "CHANGE")
        self.assertIn("Synthetic renamed glove (GLV-1)", row["identity"])
        self.assertIn("Trauma", row["identity"])
        self.assertIn(("Name", "Synthetic exam glove", "Synthetic renamed glove"), row["changes"])

        invalid = self.files(
            catalog=[
                {
                    "item_internal_id": "EXP-GROUP",
                    "name": "Synthetic expired group item",
                    "base_unit": "each",
                    "kind": "INVENTORY",
                    "tracking_mode": "CONSUMABLE",
                    "lot_policy": "OPTIONAL",
                    "expiry_policy": "OPTIONAL",
                    "active": "TRUE",
                }
            ],
            locations=[
                {
                    "parent_path": "[]",
                    "name": "Synthetic group shelf",
                    "kind": "ORDINARY",
                    "state": "ACTIVE",
                }
            ],
            opening_balances=[
                {
                    "opening_key": "OPEN-GROUP",
                    "item_internal_id": "EXP-GROUP",
                    "location_path": '["Synthetic group shelf"]',
                    "quantity": "1",
                    "lot": "OLD",
                    "expiry": "2020-01-01",
                }
            ],
        )
        parsed = parse_upload("import.zip", invalid)
        plan = build_plan(self.admin, parsed)
        summary, groups = build_preview(plan, parsed, REFUSALS)
        self.assertEqual((summary["errors"], summary["warnings"]), (1, 0))
        group = next(group for group in groups if group["kind"] == "opening_balances")
        error = next(row for row in group["rows"] if row["issue"] == "error")
        self.assertEqual((error["action"], error["source"].row), ("ERROR", 2))
        self.assertIn("EXP-GROUP", error["identity"])
        self.assertIn("already expired", dict(error["details"])["Problem"])
        self.assertIn("STOCK_EXPIRED", dict(error["details"])["Support code"])

    def test_large_mixed_preview_is_grouped_and_expandable(self):
        from cya.inventory.import_preview import build_preview
        from cya.inventory.import_views import REFUSALS

        catalogs = [
            {
                "item_internal_id": f"BULK-{number}",
                "name": f"Synthetic bulk item {number}",
                "base_unit": "each",
                "category": "Bulk",
                "kind": "INVENTORY",
                "tracking_mode": "CONSUMABLE",
                "lot_policy": "OPTIONAL",
                "expiry_policy": "OPTIONAL",
                "active": "TRUE",
            }
            for number in range(120)
        ]
        location = {
            "parent_path": "[]",
            "name": "Synthetic bulk shelf",
            "kind": "ORDINARY",
            "state": "ACTIVE",
        }
        openings = [
            {
                "opening_key": f"OPEN-BULK-{number}",
                "item_internal_id": f"BULK-{number}",
                "location_path": '["Synthetic bulk shelf"]',
                "quantity": "1",
            }
            for number in range(60)
        ]
        data = self.files(catalog=catalogs, locations=[location], opening_balances=openings)
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        summary, groups = build_preview(plan, parse_upload("import.zip", data), REFUSALS)
        self.assertEqual(summary["records"], 181)
        self.assertEqual(summary["rows"], 181)
        by_kind = {group["kind"]: group for group in groups}
        self.assertEqual(by_kind["catalog"]["total"], 120)
        self.assertEqual(by_kind["locations"]["total"], 1)
        self.assertEqual(by_kind["opening_balances"]["total"], 60)
        self.assertGreater(by_kind["catalog"]["total"], 50)

    def test_warning_rows_are_distinct_from_blocking_errors(self):
        from types import SimpleNamespace

        from cya.inventory.import_planner import ImportPlan
        from cya.inventory.import_preview import build_preview
        from cya.inventory.import_views import REFUSALS
        from cya.inventory.imports import Source

        warning = SimpleNamespace(
            kind="catalog",
            source=Source("catalog.csv", 2),
            code="REVIEW",
            message="Check this row before applying.",
        )
        plan = ImportPlan(
            (),
            (),
            "",
            {"CREATE": 0, "CHANGE": 0, "UNCHANGED": 0},
            (warning,),
        )
        summary, groups = build_preview(plan, SimpleNamespace(rows=()), REFUSALS)
        self.assertEqual((summary["errors"], summary["warnings"]), (0, 1))
        group = next(group for group in groups if group["kind"] == "catalog")
        self.assertEqual((group["errors"], group["warnings"]), (0, 1))
        self.assertEqual(group["rows"][0]["issue"], "warning")

    def test_preview_financial_fields_follow_planner_visibility(self):
        from cya.inventory.import_preview import build_preview
        from cya.inventory.import_views import REFUSALS

        self.allow("manage_stock", self.shelf, role="SUPERVISOR")
        self.allow("financial_manage", self.shelf, role="SUPERVISOR")
        opening = {
            "opening_key": "OPEN-COST",
            "item_internal_id": "GLV-1",
            "location_path": '["Synthetic supply shelf"]',
            "quantity": "1",
            "lot": "COST",
            "expiry": LATER,
            "unit_cost": "2.50",
        }
        data = self.files(opening_balances=[opening])
        parsed = parse_upload("import.zip", data)
        supervisor_plan = self.preview(data, actor=self.supervisor)
        self.assertTrue(supervisor_plan.ok, supervisor_plan.errors)
        _summary, groups = build_preview(supervisor_plan, parsed, REFUSALS)
        row = next(
            row for group in groups if group["kind"] == "opening_balances" for row in group["rows"]
        )
        self.assertNotIn("Unit cost", dict(row["details"]))
        self.assertNotIn("2.50", row["search"])

        admin_plan = self.preview(data)
        _summary, groups = build_preview(admin_plan, parsed, REFUSALS)
        row = next(
            row for group in groups if group["kind"] == "opening_balances" for row in group["rows"]
        )
        self.assertIn("Unit cost", dict(row["details"]))

    def test_preview_page_has_grouped_accessible_filters_and_rows(self):
        data = self.files(
            catalog=[
                {
                    "item_internal_id": "NEW-1",
                    "name": "Synthetic new item",
                    "base_unit": "each",
                    "kind": "INVENTORY",
                    "tracking_mode": "CONSUMABLE",
                    "lot_policy": "OPTIONAL",
                    "expiry_policy": "OPTIONAL",
                    "active": "TRUE",
                }
            ]
        )
        response = self.call(
            import_page,
            self.admin,
            "post",
            {"action": "preview", "file": SimpleUploadedFile("import.zip", data)},
        )
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("data-import-search", content)
        self.assertIn("data-import-action", content)
        self.assertIn("data-import-issue", content)
        self.assertIn('aria-live="polite"', content)
        self.assertIn("data-import-group", content)
        self.assertIn("<summary>", content)
        self.assertIn('role="region"', content)
        self.assertIn('tabindex="0"', content)
        self.assertIn("Synthetic new item (NEW-1)", content)
        self.assertIn("catalog", content)

    def test_count_line_uses_planned_item_rules_at_preview(self):
        data = self.files(
            catalog=[
                {
                    "item_internal_id": "SERVICE-1",
                    "name": "Synthetic non-stock service",
                    "base_unit": "each",
                    "kind": "SERVICE",
                    "active": "TRUE",
                }
            ],
            locations=[
                {
                    "parent_path": "[]",
                    "name": "Synthetic count shelf",
                    "kind": "ORDINARY",
                    "state": "ACTIVE",
                }
            ],
            counts=[
                {
                    "count_key": "COUNT-BAD",
                    "scope_location_path": '["Synthetic count shelf"]',
                    "item_internal_id": "SERVICE-1",
                    "title": "Synthetic invalid count",
                }
            ],
            count_lines=[
                {
                    "count_key": "COUNT-BAD",
                    "line_number": "1",
                    "location_path": '["Synthetic count shelf"]',
                    "item_internal_id": "SERVICE-1",
                    "counted_quantity": "1",
                    "finding": "COUNTED",
                }
            ],
        )
        parsed = parse_upload("import.zip", data)
        self.assertTrue(parsed.ok, parsed.errors)
        plan = build_plan(self.admin, parsed)
        self.assertFalse(plan.ok)
        error = next(error for error in plan.errors if error.kind == "count_lines")
        self.assertEqual((error.code, error.source.row), ("ITEM_NOT_STOCKED", 2))

    def test_bulk_rows_share_a_command_without_duplicate_history(self):
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 5, lot="C1"),
                self.line(self.shelf, 5, lot="C2"),
            ],
        )
        data = self.files(
            suppliers=[
                {"name": "Bulk supplier", "active": "TRUE"},
                {"name": "Inactive supplier", "active": "FALSE"},
            ],
            opening_balances=[
                {
                    "opening_key": "OPEN-1",
                    "item_internal_id": "GLV-1",
                    "location_path": '["Synthetic supply shelf"]',
                    "quantity": "2",
                    "lot": "O1",
                    "expiry": LATER,
                },
                {
                    "opening_key": "OPEN-2",
                    "item_internal_id": "GLV-1",
                    "location_path": '["Synthetic supply shelf"]',
                    "quantity": "3",
                    "lot": "O2",
                    "expiry": LATER,
                },
            ],
            thresholds=[
                {
                    "scope": "DIRECT",
                    "location_path": '["Synthetic supply shelf"]',
                    "item_internal_id": "GLV-1",
                    "minimum": "1",
                    "target": "2",
                    "clear": "FALSE",
                },
                {
                    "scope": "DIRECT",
                    "location_path": '["Synthetic cabinet"]',
                    "item_internal_id": "GLV-1",
                    "minimum": "1",
                    "target": "2",
                    "clear": "FALSE",
                },
            ],
            receipts=[
                {
                    "receipt_key": "RCPT-1",
                    "source_type": "OTHER",
                    "source_text": "Synthetic first",
                    "receipt_type": "Other",
                    "received_on": "2026-12-01",
                },
                {
                    "receipt_key": "RCPT-2",
                    "source_type": "OTHER",
                    "source_text": "Synthetic second",
                    "receipt_type": "Other",
                    "received_on": "2026-12-01",
                },
            ],
            receipt_lines=[
                {
                    "receipt_key": "RCPT-1",
                    "line_number": "1",
                    "item_internal_id": "GLV-1",
                    "quantity": "1",
                    "location_path": '["Synthetic supply shelf"]',
                    "lot": "R1",
                    "expiry": LATER,
                },
                {
                    "receipt_key": "RCPT-2",
                    "line_number": "1",
                    "item_internal_id": "GLV-1",
                    "quantity": "1",
                    "location_path": '["Synthetic supply shelf"]',
                    "lot": "R2",
                    "expiry": LATER,
                },
            ],
            counts=[
                {
                    "count_key": "COUNT-1",
                    "scope_location_path": '["Synthetic supply shelf"]',
                    "title": "First imported count",
                },
                {
                    "count_key": "COUNT-2",
                    "scope_location_path": '["Synthetic supply shelf"]',
                    "title": "Second imported count",
                },
            ],
            count_lines=[
                {
                    "count_key": "COUNT-1",
                    "line_number": "1",
                    "location_path": '["Synthetic supply shelf"]',
                    "item_internal_id": "GLV-1",
                    "lot": "C1",
                    "expiry": LATER,
                    "counted_quantity": "5",
                    "finding": "COUNTED",
                },
                {
                    "count_key": "COUNT-2",
                    "line_number": "1",
                    "location_path": '["Synthetic supply shelf"]',
                    "item_internal_id": "GLV-1",
                    "lot": "C2",
                    "expiry": LATER,
                    "counted_quantity": "5",
                    "finding": "COUNTED",
                },
            ],
        )
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        self.confirm(data, plan.token)
        self.assertEqual(InventoryReceipt.objects.count(), 2)
        self.assertEqual(InventoryReceipt.objects.filter(status="POSTED").count(), 2)
        self.assertEqual(InventoryCount.objects.filter(status="FINISHED").count(), 2)
        self.assertEqual(StockThreshold.objects.count(), 2)
        self.assertEqual(
            LedgerTransaction.objects.filter(transaction_type="OPENING_BALANCE").count(), 2
        )
        inactive = Supplier.objects.get(name="Inactive supplier")
        self.assertFalse(inactive.active)
        self.assertEqual(inactive.revision, 2)
        self.assertEqual(
            list(inactive.events.order_by("sequence").values_list("event_type", flat=True)),
            ["CREATED", "DEACTIVATED"],
        )

    def test_supplier_updates_and_new_price_links_are_ordered(self):
        from cya.inventory import suppliers as supplier_commands

        supplier = self.invoke(
            supplier_commands.create_supplier,
            values={"name": "Original supplier", "contact_person": "Before"},
        ).body["supplier_id"]
        updated = self.files(
            suppliers=[
                {
                    "name": "Original supplier",
                    "contact_person": "Synthetic changed contact",
                    "active": "TRUE",
                }
            ],
            supplier_prices=[
                {
                    "supplier_name": "Original supplier",
                    "item_internal_id": "GLV-1",
                    "supplier_item_code": "SUP-1",
                    "price": "1.25",
                    "quoted_on": "2026-12-01",
                },
                {
                    "supplier_name": "Original supplier",
                    "item_internal_id": "GLV-1",
                    "supplier_item_code": "SUP-1",
                    "price": "1.50",
                    "quoted_on": "2026-12-02",
                },
            ],
        )
        plan = self.preview(updated)
        self.assertTrue(plan.ok, plan.errors)
        self.confirm(updated, plan.token)
        supplier = Supplier.objects.get(pk=supplier)
        self.assertEqual(
            (supplier.contact_person, supplier.active, supplier.revision),
            ("Synthetic changed contact", True, 2),
        )
        self.assertEqual(
            list(supplier.events.order_by("sequence").values_list("event_type", flat=True)),
            ["CREATED", "UPDATED"],
        )
        self.assertEqual(supplier.catalog_items.count(), 1)
        self.assertEqual(supplier.catalog_items.get().quotes.count(), 2)
        self.assertEqual(
            supplier.catalog_items.get().item.events.filter(event_type="SOURCE_ADDED").count(), 1
        )

        doomed = self.invoke(
            supplier_commands.create_supplier,
            values={"name": "Deactivate me", "contact_person": "Synthetic"},
        ).body["supplier_id"]
        deactivated = self.files(
            suppliers=[
                {
                    "name": "Deactivate me",
                    "contact_person": "Synthetic",
                    "active": "FALSE",
                }
            ]
        )
        plan = self.preview(deactivated)
        self.assertTrue(plan.ok, plan.errors)
        self.confirm(deactivated, plan.token)
        supplier = Supplier.objects.get(pk=doomed)
        self.assertFalse(supplier.active)
        self.assertEqual(supplier.revision, 2)
        self.assertEqual(
            list(supplier.events.order_by("sequence").values_list("event_type", flat=True)),
            ["CREATED", "DEACTIVATED"],
        )

    def test_cost_hidden_export_reimports_unchanged_for_a_restricted_user(self):
        self.allow("view_stock", self.shelf, role="SUPERVISOR")
        self.allow("manage_stock", self.shelf, role="SUPERVISOR")
        self.post(
            "OPENING_BALANCE",
            [self.line(self.shelf, 3, lot="COST", unit_cost="2.50")],
        )
        exported = export_records(self.supervisor, {"opening_balances"})
        self.assertEqual(exported["opening_balances"][0]["unit_cost"], "")
        data = render_xlsx(exported)
        plan = self.preview(data, actor=self.supervisor, filename="export.xlsx")
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual([record.action for record in plan.records], ["UNCHANGED"])
        self.confirm(data, plan.token, actor=self.supervisor, filename="export.xlsx")
        again = self.preview(data, actor=self.supervisor, filename="export.xlsx")
        self.assertTrue(again.ok, again.errors)
        self.assertEqual([record.action for record in again.records], ["UNCHANGED"])

    def test_app_created_opening_and_receipt_reimport_without_a_new_ledger_fk(self):
        from cya.inventory import receiving
        from cya.inventory import suppliers as supplier_commands
        from cya.inventory.models import ReceiptType

        opening_id = self.post(
            "OPENING_BALANCE",
            [self.line(self.shelf, 4, lot="APP", unit_cost="1.25")],
        )
        supplier_id = self.invoke(
            supplier_commands.create_supplier,
            values={"name": "App receipt supplier"},
        ).body["supplier_id"]
        receipt_type = ReceiptType.objects.get(organization=self.org, seed_key="OTHER")
        receipt_id = self.invoke(
            receiving.create_receipt,
            header={
                "source_type": "SUPPLIER",
                "supplier_id": supplier_id,
                "receipt_type": str(receipt_type.pk),
                "received_on": "2026-12-01",
            },
            lines=[self.line(self.shelf, 2, lot="APP-R", unit_cost="2.00")],
        ).body["receipt_id"]
        self.invoke(receiving.post_receipt, receipt_id=receipt_id, revision=1)
        exported = export_records(self.admin, {"opening_balances", "receipts", "receipt_lines"})
        data = render_xlsx(exported)
        plan = self.preview(data, filename="export.xlsx")
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual({record.action for record in plan.records}, {"UNCHANGED"})
        result = self.confirm(data, plan.token, filename="export.xlsx")
        self.assertEqual(result.body["counts"]["UNCHANGED"], 2)
        self.assertEqual(InventoryImportRecord.objects.count(), 0)
        self.assertTrue(LedgerTransaction.objects.filter(pk=opening_id).exists())
        self.assertEqual(InventoryReceipt.objects.get().status, "POSTED")

    def test_variant_from_another_item_is_refused(self):
        item_a = self.create_item(internal_id="ITEM-A")
        self.create_item(internal_id="ITEM-B")
        self.add_variant(item_a, "VAR-X", {"Size": "S"})
        data = self.files(
            variants=[
                {
                    "item_internal_id": "ITEM-B",
                    "variant_internal_id": "VAR-X",
                    "attributes": '{"Size":"S"}',
                    "active": "TRUE",
                }
            ]
        )
        parsed = parse_upload("import.zip", data)
        self.assertTrue(parsed.ok, parsed.errors)
        plan = build_plan(self.admin, parsed)
        self.assertIn("VARIANT_NOT_OF_ITEM", {error.code for error in plan.errors})
        self.assertFalse(plan.records)

    def test_same_file_replay_does_not_overwrite_an_external_edit(self):
        from cya.inventory import catalog

        row = {
            "item_internal_id": "NEW-1",
            "name": "Synthetic new item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        data = self.files(catalog=[row])
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        self.confirm(data, plan.token)
        self.invoke(
            catalog.update_item,
            item_id=str(CatalogItem.objects.get(internal_id="NEW-1").pk),
            revision=1,
            values={
                "internal_id": "NEW-1",
                "name": "Externally edited name",
                "base_unit": "each",
                "kind": "INVENTORY",
                "tracking_mode": "CONSUMABLE",
                "lot_policy": "OPTIONAL",
                "expiry_policy": "OPTIONAL",
            },
        )
        again = self.preview(data)
        self.assertTrue(again.ok, again.errors)
        self.assertEqual([record.action for record in again.records], ["UNCHANGED"])
        self.confirm(data, again.token)
        self.assertEqual(
            CatalogItem.objects.get(internal_id="NEW-1").name, "Externally edited name"
        )

    def test_location_retirement_saves_before_its_history_event(self):
        from cya.inventory.models import StorageLocationEvent

        location_id = self.location("Retire this imported location")
        data = self.files(
            locations=[
                {
                    "parent_path": "[]",
                    "name": "Retire this imported location",
                    "kind": "ORDINARY",
                    "state": "RETIRED",
                }
            ]
        )
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        self.confirm(data, plan.token)
        location = StorageLocation.objects.get(pk=location_id)
        self.assertEqual(location.state, "RETIRED")
        event = StorageLocationEvent.objects.get(location=location, event_type="RETIRED")
        self.assertEqual((event.event_type, event.state), ("RETIRED", "RETIRED"))

    def test_replay_conflict_and_stale_preview(self):
        row = {
            "item_internal_id": "NEW-1",
            "name": "Synthetic new item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        data = self.files(catalog=[row])
        plan = self.preview(data)
        first = self.confirm(data, plan.token)
        self.assertFalse(first.replayed)
        again = self.preview(data)
        self.assertTrue(again.ok, again.errors)
        self.assertEqual(again.counts["UNCHANGED"], 1)
        second = self.confirm(data, again.token)
        self.assertEqual(second.body["counts"]["UNCHANGED"], 1)
        self.assertEqual(CatalogItem.objects.filter(internal_id="NEW-1").count(), 1)

        changed = {**row, "name": "Synthetic changed name"}
        conflict_data = self.files(catalog=[changed])
        conflict = self.preview(conflict_data)
        self.assertIn("IMPORT_KEY_CONFLICT", {error.code for error in conflict.errors})

        stale = self.preview(data)
        from cya.inventory import catalog

        self.invoke(
            catalog.update_item,
            item_id=str(CatalogItem.objects.get(internal_id="NEW-1").pk),
            revision=1,
            values={
                "internal_id": "NEW-1",
                "name": "Synthetic externally changed",
                "base_unit": "each",
                "kind": "INVENTORY",
                "tracking_mode": "CONSUMABLE",
                "lot_policy": "OPTIONAL",
                "expiry_policy": "OPTIONAL",
            },
        )
        with self.assertRaises(CommandRefused) as caught:
            self.confirm(data, stale.token)
        self.assertEqual(caught.exception.reason_code, "STALE_PREVIEW")

    def test_xlsx_confirm_uses_the_same_parser(self):
        row = {
            "item_internal_id": "NEW-1",
            "name": "Synthetic new item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        data = render_xlsx({"catalog": [row]})
        plan = self.preview(data, filename="import.xlsx")
        self.assertTrue(plan.ok, plan.errors)
        result = self.confirm(data, plan.token, filename="import.xlsx")
        self.assertEqual(result.body["counts"]["CREATE"], 1)

    def test_export_reimports_unchanged_and_hides_unpermitted_types(self):
        row = {
            "item_internal_id": "NEW-1",
            "name": "Synthetic new item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        data = self.files(catalog=[row])
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        self.confirm(data, plan.token)
        exported = export_records(self.admin, {"catalog"})
        self.assertIn("catalog", exported)
        round_trip = render_xlsx(exported)
        again = self.preview(round_trip, filename="export.xlsx")
        self.assertTrue(again.ok, again.errors)
        self.assertEqual(again.counts["UNCHANGED"], 2)
        result = self.confirm(round_trip, again.token, filename="export.xlsx")
        self.assertEqual(result.body["counts"]["UNCHANGED"], 2)
        self.assertEqual(CatalogItem.objects.filter(internal_id="NEW-1").count(), 1)
        self.assertNotIn("catalog", export_records(self.supervisor, {"catalog"}))
        self.assertNotIn("catalog", export_kinds(self.supervisor))


class ImportPageTests(ImportCase):
    def call(self, view, user, method="get", data=None, path="/inventory/imports/"):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, data or {})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        rendered = []

        def capture(sender, template, context, **kwargs):
            rendered.append(context)

        template_rendered.connect(capture)
        try:
            with test_agency_modules({INVENTORY}):
                response = view(request)
        finally:
            template_rendered.disconnect(capture)
        if rendered:
            response.context_data = rendered[-1]
        return response

    def test_confirmation_refusal_shows_row_and_commit_state(self):
        from unittest import mock

        expired = "2020-01-01"
        data = self.files(
            catalog=[
                {
                    "item_internal_id": "EXP-UI",
                    "name": "Synthetic expiring UI item",
                    "base_unit": "each",
                    "kind": "INVENTORY",
                    "tracking_mode": "CONSUMABLE",
                    "lot_policy": "OPTIONAL",
                    "expiry_policy": "OPTIONAL",
                    "active": "TRUE",
                }
            ],
            locations=[
                {
                    "parent_path": "[]",
                    "name": "Synthetic UI expired shelf",
                    "kind": "ORDINARY",
                    "state": "ACTIVE",
                }
            ],
            opening_balances=[
                {
                    "opening_key": "OPEN-UI",
                    "item_internal_id": "EXP-UI",
                    "location_path": '["Synthetic UI expired shelf"]',
                    "quantity": "1",
                    "lot": "OLD",
                    "expiry": expired,
                }
            ],
        )
        with mock.patch(
            "cya.inventory.import_views.import_inventory",
            side_effect=CommandRefused("STOCK_EXPIRED"),
        ):
            response = self.call(
                import_page,
                self.admin,
                "post",
                {
                    "action": "confirm",
                    "token": "not-a-valid-token",
                    "operation_id": str(uuid4()),
                    "file": SimpleUploadedFile("import.zip", data),
                },
            )
        self.assertEqual(response.status_code, 200)
        context = response.context_data
        self.assertEqual(context["error_code"], "STOCK_EXPIRED")
        self.assertFalse(context["committed"])
        self.assertEqual(context["commit_state"], "no")
        self.assertTrue(context["correlation_id"])
        self.assertEqual(context["error_rows"][0]["code"], "STOCK_EXPIRED")
        self.assertIn("EXP-UI", context["error_rows"][0]["identity"])
        content = response.content.decode()
        self.assertIn("already expired", content)
        self.assertIn("Nothing was committed.", content)

    def test_unexpected_confirmation_refusal_has_a_support_reference_only(self):
        from unittest import mock

        data = self.files(
            catalog=[
                {
                    "item_internal_id": "NEW-1",
                    "name": "Synthetic new item",
                    "base_unit": "each",
                    "kind": "INVENTORY",
                    "tracking_mode": "CONSUMABLE",
                    "lot_policy": "OPTIONAL",
                    "expiry_policy": "OPTIONAL",
                    "active": "TRUE",
                }
            ]
        )
        with mock.patch(
            "cya.inventory.import_views.import_inventory",
            side_effect=CommandRefused("INTERNAL_DATABASE_DETAIL"),
        ):
            response = self.call(
                import_page,
                self.admin,
                "post",
                {
                    "action": "confirm",
                    "token": "not-a-valid-token",
                    "operation_id": str(uuid4()),
                    "file": SimpleUploadedFile("import.zip", data),
                },
            )
        context = response.context_data
        self.assertTrue(context["unexpected"])
        self.assertEqual(context["error_code"], "")
        self.assertTrue(context["correlation_id"])
        self.assertNotIn("INTERNAL_DATABASE_DETAIL", context["error"])
        content = response.content.decode()
        self.assertIn("Support reference", content)
        self.assertNotIn("INTERNAL_DATABASE_DETAIL", content)

    def test_import_page_previews_and_confirms_with_the_same_file(self):
        row = {
            "item_internal_id": "NEW-1",
            "name": "Synthetic new item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        data = self.files(catalog=[row])
        upload = SimpleUploadedFile("import.zip", data)
        response = self.call(import_page, self.admin, "post", {"action": "preview", "file": upload})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context_data["plan"].ok)
        token = response.context_data["token"]
        operation = str(uuid4())
        response = self.call(
            import_page,
            self.admin,
            "post",
            {
                "action": "confirm",
                "token": token,
                "operation_id": operation,
                "file": SimpleUploadedFile("import.zip", data),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context_data["applied"])
        self.assertTrue(CatalogItem.objects.filter(internal_id="NEW-1").exists())
        self.assertEqual(self.call(import_page, self.supervisor).status_code, 403)

    def test_offboarding_export_is_served_read_only_and_audited_in_routing(self):
        from unittest import mock

        from cya.view_as.context import OffboardingContext, bind

        row = {
            "item_internal_id": "NEW-1",
            "name": "Synthetic new item",
            "base_unit": "each",
            "kind": "INVENTORY",
            "tracking_mode": "CONSUMABLE",
            "lot_policy": "OPTIONAL",
            "expiry_policy": "OPTIONAL",
            "active": "TRUE",
        }
        data = self.files(catalog=[row])
        plan = self.preview(data)
        self.assertTrue(plan.ok, plan.errors)
        self.confirm(data, plan.token)
        context = OffboardingContext(
            user_id=str(self.admin.pk),
            agency_id=str(self.org.pk),
            offboarding_id=str(uuid4()),
        )
        with (
            mock.patch("cya.routing.audit.record_change") as record,
            bind(context),
        ):
            response = self.call(
                export_page,
                self.admin,
                data={
                    "download": "1",
                    "operation_id": str(uuid4()),
                    "format": "xlsx",
                    "catalog": "1",
                },
                path="/inventory/exports/",
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(record.call_args.kwargs["action"], "INVENTORY_EXPORT")
        self.assertEqual(record.call_args.kwargs["agency"], str(self.org.pk))

    def test_template_download_and_audited_export(self):
        response = self.call(import_templates, self.admin, path="/inventory/imports/templates/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        operation_id = str(uuid4())
        response = self.call(
            export_page,
            self.admin,
            data={
                "download": "1",
                "operation_id": operation_id,
                "format": "xlsx",
                "catalog": "1",
            },
            path="/inventory/exports/",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertTrue(
            AuditEvent.objects.filter(action="INVENTORY_EXPORT", outcome="SUCCEEDED").exists()
        )
        replay = self.call(
            export_page,
            self.admin,
            data={
                "download": "1",
                "operation_id": operation_id,
                "format": "xlsx",
                "catalog": "1",
            },
            path="/inventory/exports/",
        )
        self.assertEqual(replay.status_code, 200)
        self.assertIn("attachment", replay["Content-Disposition"])
        self.assertEqual(
            AuditEvent.objects.filter(action="INVENTORY_EXPORT", outcome="SUCCEEDED").count(), 1
        )
