"""Inventory report definitions, permissions, exports and saved filters (issue #604)."""

import datetime
import io
from uuid import uuid4

from django.test import RequestFactory
from django.test.signals import template_rendered
from openpyxl import load_workbook

from cya.core.models import AuditEvent
from cya.inventory import reports
from cya.inventory.access import current_role_ids
from cya.inventory.models import SavedFilter
from cya.inventory.report_views import report_export, report_page, saved_filter_save
from cya.inventory.reports import ReportAccessDenied, ReportError
from cya.inventory.tests.test_imports import ImportCase
from cya.routing.modules import INVENTORY, test_agency_modules


class ReportTests(ImportCase):
    def call(self, view, user, method="get", data=None, path="/inventory/reports/"):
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

    def test_stock_and_as_of_reports_respect_location_grants(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        self.post("RECEIPT", [self.line(self.cabinet, 3)])
        result = reports.run_report(
            self.admin,
            "stock",
            {
                "filters": {},
                "columns": ["item_internal_id", "location_path", "quantity"],
            },
        )
        quantities = {row["location_path"]: row["quantity"] for row in result.rows}
        self.assertEqual(quantities["Synthetic supply shelf"], 5)
        self.assertEqual(quantities["Synthetic cabinet"], 3)

        yesterday = self.today() - datetime.timedelta(days=1)
        result = reports.run_report(
            self.admin,
            "stock",
            {"filters": {"as_of": yesterday.isoformat()}, "columns": ["quantity"]},
        )
        self.assertEqual(sum(row["quantity"] for row in result.rows), 0)
        tomorrow = self.today() + datetime.timedelta(days=1)
        result = reports.run_report(
            self.admin,
            "stock",
            {"filters": {"as_of": tomorrow.isoformat()}, "columns": ["quantity"]},
        )
        self.assertEqual(sum(row["quantity"] for row in result.rows), 8)

        self.allow("view_stock", self.shelf, role="SUPERVISOR")
        result = reports.run_report(
            self.supervisor,
            "stock",
            {"filters": {}, "columns": ["location_path", "quantity"]},
        )
        self.assertEqual({row["location_path"] for row in result.rows}, {"Synthetic supply shelf"})
        self.assertEqual(sum(row["quantity"] for row in result.rows), 5)

    def test_every_available_report_runs_with_its_default_definition(self):
        self.post("RECEIPT", [self.line(self.shelf, 2)])
        self.post("WITHDRAWAL", [self.line(self.shelf, 1)])
        for kind in reports.available_reports(self.admin):
            with self.subTest(kind=kind):
                result = reports.run_report(self.admin, kind)
                self.assertTrue(result.columns)
                self.assertLessEqual(len(result.rows), result.total)

    def test_financial_columns_and_valuation_follow_financial_view(self):
        self.allow("view_stock", self.shelf, role="SUPERVISOR")
        self.allow("manage_stock", self.shelf, role="SUPERVISOR")
        self.allow("financial_manage", self.shelf, role="SUPERVISOR")
        self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="3.00")])
        self.assertIn("unit_cost", reports.columns_for(self.admin, "ledger"))
        self.assertNotIn("unit_cost", reports.columns_for(self.supervisor, "ledger"))
        result = reports.run_report(
            self.supervisor,
            "ledger",
            {"filters": {}, "columns": ["item_internal_id", "unit_cost", "value"]},
        )
        self.assertNotIn("unit_cost", result.columns)
        self.assertNotIn("value", result.columns)
        with self.assertRaises(ReportAccessDenied):
            reports.run_report(self.supervisor, "valuation")
        valued = reports.run_report(
            self.admin,
            "valuation",
            {"filters": {}, "columns": ["item_internal_id", "known_value"]},
        )
        self.assertTrue(valued.rows)
        self.assertTrue(any(row["known_value"] for row in valued.rows))

    def test_grouping_sorting_and_bounded_exports(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        self.post("WITHDRAWAL", [self.line(self.shelf, 2)])
        result = reports.run_report(
            self.admin,
            "ledger",
            {
                "filters": {},
                "columns": ["transaction_type", "base_quantity"],
                "group_by": "transaction_type",
                "sort": "count",
                "direction": "desc",
            },
        )
        self.assertIn("count", result.columns)
        self.assertTrue(all("count" in row for row in result.rows))
        text = reports.render_csv(result.columns, result.rows).decode()
        self.assertIn("transaction_type", text.splitlines()[0])
        self.assertIn("RECEIPT", text)
        workbook = load_workbook(io.BytesIO(reports.render_xlsx(result.columns, result.rows)))
        self.assertEqual(workbook.active.title, "report")
        self.assertEqual(workbook.active.max_row, len(result.rows) + 1)
        stock_book = load_workbook(
            io.BytesIO(
                reports.render_xlsx(result.columns, result.rows, sheet_name=reports.LABELS["stock"])
            )
        )
        self.assertEqual(stock_book.active.title, "Current - as-of stock")
        memory = load_workbook(
            io.BytesIO(reports.render_xlsx(result.columns, result.rows, in_memory=True))
        )
        self.assertEqual(memory.active.max_row, len(result.rows) + 1)
        self.assertIn(
            "'=SUM(1)", reports.render_csv(["formula"], [{"formula": "=SUM(1)"}]).decode()
        )

    def test_lot_trace_requires_an_exact_lot(self):
        self.post("RECEIPT", [self.line(self.shelf, 2, lot="TRACE-LOT")])
        with self.assertRaises(ReportError):
            reports.run_report(self.admin, "lot_trace", {"filters": {}})
        result = reports.run_report(self.admin, "lot_trace", {"filters": {"lot": "TRACE-LOT"}})
        self.assertTrue(result.rows)
        self.assertEqual({row["lot"] for row in result.rows}, {"TRACE-LOT"})

    def test_saved_filters_are_audited_shared_and_deactivated(self):
        roles = sorted(current_role_ids(self.admin))
        definition = {
            "filters": {"lot": "L1"},
            "columns": ["item_internal_id", "quantity"],
            "group_by": "item_internal_id",
            "sort": "quantity",
            "direction": "desc",
        }
        created = reports.save_filter(
            name="My stock",
            report_kind="stock",
            definition=definition,
            shared_roles=roles[:1],
            **self.context(self.admin),
        )
        filter_id = created.body["filter_id"]
        saved = SavedFilter.objects.get(pk=filter_id)
        self.assertTrue(saved.active)
        self.assertEqual(saved.revision, 1)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="INVENTORY_SAVED_FILTER_SAVE", target_type="ORGANIZATION"
            ).exists()
        )
        self.assertIsNotNone(reports.saved_filter_for(self.admin, filter_id))
        self.assertIsNone(reports.saved_filter_for(self.supervisor, filter_id))
        updated = reports.save_filter(
            name="Renamed stock",
            report_kind="stock",
            definition=definition,
            shared_roles=roles[:1],
            filter_id=filter_id,
            revision=1,
            **self.context(self.admin),
        )
        self.assertEqual(updated.body["revision"], 2)
        saved.refresh_from_db()
        self.assertEqual((saved.name, saved.revision), ("Renamed stock", 2))
        reports.remove_filter(filter_id=filter_id, revision=2, **self.context(self.admin))
        saved.refresh_from_db()
        self.assertFalse(saved.active)
        self.assertEqual(saved.revision, 3)
        self.assertIsNone(reports.saved_filter_for(self.admin, filter_id))
        self.assertTrue(
            AuditEvent.objects.filter(
                action="INVENTORY_SAVED_FILTER_REMOVE", target_type="ORGANIZATION"
            ).exists()
        )

    def test_report_page_and_export_are_permission_checked_and_audited(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        response = self.call(
            report_page,
            self.admin,
            data={"report": "stock", "run": "1", "column": ["item_internal_id", "quantity"]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("result", response.context_data)
        self.assertTrue(response.context_data["result"].rows)
        self.assertEqual(self.call(report_page, self.crew).status_code, 403)

        operation = str(uuid4())
        response = self.call(
            report_export,
            self.admin,
            data={
                "report": "stock",
                "format": "csv",
                "operation_id": operation,
                "column": ["item_internal_id", "quantity"],
            },
            path="/inventory/reports/export/",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(response["X-Report-Truncated"], "false")
        self.assertIn(b"item_internal_id", response.content)
        event = AuditEvent.objects.get(action="INVENTORY_REPORT_EXPORT")
        self.assertEqual(event.new_snapshot["values"]["report"], "stock")
        self.assertEqual(event.new_snapshot["values"]["format"], "csv")
        self.assertGreater(event.new_snapshot["values"]["row_count"], 0)

    def test_location_financial_view_sees_paid_prices_without_root_access(self):
        self.allow("view_stock", self.shelf, role="SUPERVISOR")
        self.allow("financial_view", self.shelf, role="SUPERVISOR")
        self.post("RECEIPT", [self.line(self.shelf, 2, unit_cost="3.00")])
        available = reports.available_reports(self.supervisor)
        self.assertIn("supplier_prices", available)
        result = reports.run_report(self.supervisor, "supplier_prices")
        self.assertIn("unit_cost", result.columns)
        self.assertNotIn("price", result.columns)
        self.assertTrue(any(row["record_type"] == "PAID" for row in result.rows))

    def test_user_activity_and_supplier_prices_need_root_permissions(self):
        self.assertIn("user_activity", reports.available_reports(self.admin))
        self.assertIn("supplier_prices", reports.available_reports(self.admin))
        self.allow("view_stock", self.shelf, role="SUPERVISOR")
        self.assertNotIn("user_activity", reports.available_reports(self.supervisor))
        self.assertNotIn("supplier_prices", reports.available_reports(self.supervisor))

    def test_saved_definition_post_uses_operation_id_replay(self):
        operation = str(uuid4())
        response = self.call(
            saved_filter_save,
            self.admin,
            "post",
            {
                "report": "stock",
                "name": "Saved stock",
                "operation_id": operation,
                "column": ["item_internal_id", "quantity"],
            },
            path="/inventory/reports/save/",
        )
        self.assertEqual(response.status_code, 302)
        saved = SavedFilter.objects.get(name="Saved stock")
        again = self.call(
            saved_filter_save,
            self.admin,
            "post",
            {
                "report": "stock",
                "name": "Saved stock",
                "operation_id": operation,
                "column": ["item_internal_id", "quantity"],
            },
            path="/inventory/reports/save/",
        )
        self.assertEqual(again.status_code, 302)
        self.assertEqual(SavedFilter.objects.filter(name="Saved stock").count(), 1)
        self.assertIn(str(saved.pk), again["Location"])
