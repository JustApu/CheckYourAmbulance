"""Filtered maintenance reports and formula-safe exports (SPEC MRP-1, RPT-2)."""

import csv
from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
from types import SimpleNamespace
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse

from cya.core.models import AuditEvent
from cya.maintenance import report_pages, reports
from cya.maintenance.costs import WorkCosts
from cya.maintenance.due_state import PartResult, RuleResult
from cya.maintenance.tests.test_work import WorkCase
from cya.maintenance.tests.test_work_pages import WorkPageCase
from cya.routing.modules import INVENTORY, VEHICLE_MAINTENANCE, test_agency_modules
from cya.testing.role_http import real_collaborator_settings


@override_settings(**real_collaborator_settings())
class ReportTests(WorkCase):
    def test_vehicle_report_runs_with_inventory_and_without_vehicle_checks(self):
        with (
            test_agency_modules({INVENTORY, VEHICLE_MAINTENANCE}),
            test_agency_modules({INVENTORY, VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)),
        ):
            self.post(
                actor=self.admin,
                text=self.text(description="Inventory profile service", kind="REPAIR", rule_ids=()),
            )
            result = reports.run_report(self.admin, reports.VEHICLE_SCOPE, "work")

        self.assertEqual(result.total, 1)
        self.assertEqual(result.rows[0]["description"], "Inventory profile service")

    def test_reports_are_filtered_and_costs_require_the_costs_group(self):
        self.post(text=self.text(description="Oil and filter"))
        due = reports.run_report(
            self.officer, reports.VEHICLE_SCOPE, "due", {"vehicle": str(self.medic1.pk)}
        )
        self.assertEqual(due.kind, "due")
        self.assertEqual(due.scope, reports.VEHICLE_SCOPE)
        self.assertTrue(all(row["vehicle"] == self.medic1.display_name for row in due.rows))
        self.assertNotIn("costs", reports.available_reports(self.officer, reports.VEHICLE_SCOPE))
        with self.assertRaises(reports.ReportAccessDenied):
            reports.run_report(self.officer, reports.VEHICLE_SCOPE, "costs")
        with self.assertRaises(TypeError):
            reports.run_report(self.admin, "vehicle_maintenance", "due")

        paid = self.post(
            actor=self.admin,
            costs=WorkCosts(tax=Decimal("7.25")),
            text=self.text(description="Brake service", kind="REPAIR", rule_ids=()),
        )
        result = reports.run_report(
            self.admin,
            reports.VEHICLE_SCOPE,
            "costs",
            {"vehicle": str(self.medic1.pk)},
        )
        self.assertEqual(result.total, 2)
        self.assertEqual(result.unknown_costs, 1)
        known = next(row for row in result.rows if row["cost_status"] == "Known")
        self.assertEqual(known["total"], Decimal("7.25"))
        self.assertEqual(known["cost_status"], "Known")
        subject_total = next(row for row in result.summaries if row["group"] == "subject")
        self.assertEqual(subject_total["known_total"], Decimal("7.25"))
        self.assertEqual(subject_total["unknown"], 1)
        month_total = next(row for row in result.summaries if row["group"] == "period")
        self.assertEqual(month_total["records"], 2)
        self.assertEqual(month_total["unknown"], 1)
        performer_total = next(row for row in result.summaries if row["group"] == "performer")
        self.assertEqual(performer_total["name"], "Station 1 garage")
        exported = list(csv.reader(StringIO(reports.render_csv(result).decode())))
        self.assertEqual(exported[0][2], "Done by")
        self.assertIn(["Done by", "Station 1 garage", "7.25", "2", "1"], exported)
        self.assertIn("7.25", [row[4] for row in exported[1:3]])
        unknown_row = next(row for row in exported[1:3] if row[5] == "Unknown")
        self.assertEqual(unknown_row[4], "")
        self.assertNotIn("None", reports.render_csv(result).decode())
        context = report_pages._context(
            self.admin, reports.VEHICLE_SCOPE, "costs", {}, result=result
        )
        amount_by_status = {row[5]["value"]: row[4]["value"] for row in context["display_rows"]}
        self.assertEqual(amount_by_status, {"Known": "7.25", "Unknown": "Unknown"})
        self.assertTrue(all(row[1]["nowrap"] for row in context["display_rows"]))
        performer_context = next(row for row in context["summaries"] if row["group"] == "performer")
        self.assertEqual(performer_total["name"], performer_context["name"])
        self.assertEqual(performer_context["group_label"], "Done by")
        self.assertEqual(performer_context["known_total_label"], "7.25")
        book = reports.render_xlsx(result)
        from openpyxl import load_workbook

        sheet = load_workbook(BytesIO(book), read_only=True).worksheets[0]
        excel_rows = list(sheet.iter_rows())
        known_excel_row = next(row for row in excel_rows if row[5].value == "Known")
        self.assertEqual(known_excel_row[4].data_type, "n")
        self.assertEqual(known_excel_row[4].value, 7.25)
        unknown_excel_row = next(row for row in excel_rows if row[5].value == "Unknown")
        self.assertIsNone(unknown_excel_row[4].value)
        self.assertIn("costs", reports.available_reports(self.admin, reports.VEHICLE_SCOPE))
        self.assertTrue(paid["work_id"])

    def test_history_keeps_revisions_but_cost_report_uses_only_effective_work(self):
        work_id = self.post(
            actor=self.admin,
            costs=WorkCosts(total=Decimal("25")),
            text=self.text(description="Repair"),
        )["work_id"]
        self.correct(work_id, self.text(description="Corrected repair"), actor=self.admin)
        history = reports.run_report(self.admin, reports.VEHICLE_SCOPE, "work")
        self.assertEqual([row["revision"] for row in history.rows], [2, 1])
        self.assertEqual(history.rows[0]["reason"], "Wrong day")
        self.assertEqual(history.rows[1]["reason"], "")
        costs = reports.run_report(self.admin, reports.VEHICLE_SCOPE, "costs")
        self.assertEqual(costs.total, 1)
        self.assertEqual(costs.rows[0]["description"], "Corrected repair")
        self.void(work_id, revision=2)
        self.assertEqual(reports.run_report(self.admin, reports.VEHICLE_SCOPE, "costs").total, 0)

    def test_rules_report_keeps_inactive_vehicle_rules_while_due_list_omits_them(self):
        self.rule(vehicle=self.medic2)
        type(self.medic2).objects.filter(pk=self.medic2.pk).update(active=False)
        rules = reports.run_report(self.admin, reports.VEHICLE_SCOPE, "rules")
        due = reports.run_report(self.admin, reports.VEHICLE_SCOPE, "due")
        self.assertTrue(any(row["vehicle"] == self.medic2.display_name for row in rules.rows))
        self.assertFalse(any(row["vehicle"] == self.medic2.display_name for row in due.rows))

    def test_bad_or_foreign_shaped_filters_are_refused_and_dates_are_strict(self):
        with self.assertRaises(reports.ReportError):
            reports.run_report(self.admin, reports.VEHICLE_SCOPE, "work", [])
        for filters in (
            {"unexpected": "value"},
            {"vehicle": "bad"},
            {"state": "almost_due"},
            {"from": "2026-2-01"},
            {"from": "2026-03-02", "to": "2026-03-01"},
            {"vendor": "bad"},
        ):
            with self.subTest(filters=filters), self.assertRaises(reports.ReportError):
                reports.run_report(self.admin, reports.VEHICLE_SCOPE, "work", filters)

    def test_due_basis_explains_usage_readings_and_unknown_actions(self):
        item = SimpleNamespace(
            result=RuleResult(
                "overdue",
                (
                    PartResult(
                        "overdue",
                        "usage",
                        "engine_hours",
                        due_value=Decimal("800"),
                        current_value=Decimal("825"),
                        reading_on=date(2026, 1, 12),
                    ),
                ),
            )
        )
        self.assertEqual(
            reports._due_basis(item),
            "Due at 800 engine hours; current 825 engine hours on 2026-01-12",
        )
        item.result = RuleResult(
            "unknown",
            (PartResult("unknown", "usage", "mi", next_action="Enter a reading."),),
        )
        self.assertEqual(reports._due_basis(item), "Enter a reading.")

    def test_csv_and_xlsx_export_neutralize_untrusted_text(self):
        result = reports.ReportResult(
            reports.VEHICLE_SCOPE,
            "work",
            {},
            (("description", "Description"),),
            ({"description": "=1+1"},),
            1,
        )
        csv_data = reports.render_csv(result).decode()
        self.assertIn("'=1+1", csv_data)
        self.assertNotIn("\n=1+1", csv_data)
        self.assertTrue(reports.render_xlsx(result).startswith(b"PK"))

    def test_time_due_basis_is_short_and_not_due_has_no_repeated_message(self):
        item = SimpleNamespace(
            result=RuleResult(
                "due_soon",
                (PartResult("due_soon", "time", "years", due_on=date(2026, 1, 5)),),
            )
        )
        self.assertEqual(reports._due_basis(item), "Due 2026-01-05")
        item.result = RuleResult(
            "not_due",
            (PartResult("not_due", "time", "years", due_on=date(2027, 1, 5)),),
        )
        self.assertEqual(reports._due_basis(item), "")


@override_settings(**real_collaborator_settings())
class ReportPageTests(WorkPageCase):
    def test_report_page_and_cost_export_are_permission_checked_and_audited(self):
        self.post_work()
        page = self.client.get(reverse("vehicle-maintenance-reports") + "?report=work&run=1")
        self.assertContains(page, "Work history")
        self.assertContains(page, "Oil")
        self.assertNotContains(page, "<b>and</b>")
        self.assertContains(page, 'role="region" aria-label="Work history report" tabindex="0"')
        self.assertContains(page, "Posted")
        denied = self.client.get(
            reverse("vehicle-maintenance-report-export"),
            {"report": "costs", "format": "csv", "operation_id": str(uuid4())},
        )
        self.assertEqual(denied.status_code, 403)

        admin = self.harness.sign_in("admin")[0]
        answer = admin.get(
            reverse("vehicle-maintenance-report-export"),
            {"report": "costs", "format": "csv", "operation_id": str(uuid4())},
        )
        self.assertEqual(answer.status_code, 200)
        self.assertTrue(answer["Content-Disposition"].endswith('"vehicle-maintenance-costs.csv"'))
        self.assertTrue(AuditEvent.objects.filter(action="MAINTENANCE_REPORT_EXPORT").exists())

    def test_reversed_dates_have_one_specific_accessible_error(self):
        admin = self.harness.sign_in("admin")[0]
        answer = admin.get(
            reverse("vehicle-maintenance-reports"),
            {
                "report": "work",
                "run": "1",
                "from": "2026-03-02",
                "to": "2026-03-01",
            },
        )
        self.assertEqual(answer.status_code, 400)
        self.assertContains(
            answer,
            'id="filter-from" name="from" type="date" value="2026-03-02" '
            'aria-invalid="true" aria-describedby="report-date-range-error"',
            status_code=400,
            html=False,
        )
        self.assertContains(
            answer,
            'id="filter-to" name="to" type="date" value="2026-03-01" '
            'aria-invalid="true" aria-describedby="report-date-range-error"',
            status_code=400,
            html=False,
        )
        date_error = (
            "The Performed on or after filter must not be later than "
            "the Performed on or before filter."
        )
        self.assertContains(answer, date_error, status_code=400)
        self.assertNotContains(answer, "Nothing was changed.", status_code=400)
        self.assertEqual(answer.content.count(date_error.encode()), 1)

    def test_cost_report_shows_unknown_and_formats_known_amounts_and_dates(self):
        self.post_work()
        admin = self.harness.sign_in("admin")[0]
        answer = admin.get(
            reverse("vehicle-maintenance-reports"),
            {"report": "costs", "run": "1"},
        )
        self.assertContains(answer, "Unknown")
        self.assertNotContains(answer, "None")
        self.assertContains(answer, 'class="maintenance-date">2026-01-10</td>', html=False)

    def post_work(self):
        self.post(
            reverse("vehicle-maintenance-work-new", args=[str(self.medic1.pk)]),
            {
                "kind": "REPAIR",
                "performed_at": "2026-01-10T07:30",
                "description": "Oil <b>and</b> filter",
                "performed_by": "Station 1 garage",
                "reason": "",
                "do": "post",
            },
        )
