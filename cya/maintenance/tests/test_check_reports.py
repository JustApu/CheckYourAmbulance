"""Reports of the checks and problems of assets, and their export (SPEC RPT-12, issue #844)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import csv
import io
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.http import Http404
from django.test import RequestFactory
from django.utils import timezone
from openpyxl import load_workbook

from cya.core.models import AuditEvent, CommandReceipt
from cya.deficiencies import closure, commands
from cya.equipment_maintenance import check_report_pages, check_reports
from cya.maintenance import assets, reports
from cya.maintenance.tests import test_asset_obligation_commands as base
from cya.testing.agency_case import other_agency


class ReportCase(base.DueCase):
    """Daily at 07:00 UTC from day 0, an hour each side, with the power check and the leads."""

    def run_report(self, kind, *when, user=None, **values):
        with self.at(*when), timezone.override(ZoneInfo("UTC")):
            return check_reports.run_report(user or self.admin, kind, values)

    def rows(self, kind, *when, **values):
        return self.run_report(kind, *when, **values).rows

    def column(self, name, kind, *when, **values):
        return [row[name] for row in self.rows(kind, *when, **values)]

    def local(self, *when):
        return self.when(*when).strftime("%Y-%m-%dT%H:%M")

    def day(self, day):
        return self.when(day).date().isoformat()

    def move(self, *when, name):
        with self.at(*when):
            record = assets.asset_contexts(self.admin, [self.asset_id])[self.asset_id]
            assets.move_equipment_asset(
                asset_id=self.asset_id,
                revision=record.revision,
                place_kind="NAMED",
                place_name=name,
                **self.context(self.admin),
            )


class ChecksReportTests(ReportCase):
    def test_each_result_has_its_own_row_and_words(self):
        self.check(0, 7)
        self.check(0, 7, 5, pin=self.leads, outcome="FAILED")
        self.check(1, 9, outcome="UNABLE_TO_INSPECT")
        rows = self.rows("checks", 2)
        self.assertEqual(
            [(row["result"], row["late"], row["standing"]) for row in rows],
            [("Unable to Inspect", "Late", ""), ("Failed", "", ""), ("Passed", "", "")],
        )
        self.assertEqual(rows[0]["due_at"], f"{self.day(1)} 07:00")
        self.assertEqual(rows[0]["note"], "Synthetic")
        self.assertEqual(rows[2]["person"], self.crew.display_name)
        self.assertNotEqual(rows[1]["item"], rows[2]["item"])

    def test_a_check_that_nothing_was_due_for_says_so(self):
        self.check(0, 3)
        [row] = self.rows("checks", 1)
        self.assertEqual((row["due_at"], row["late"]), ("", ""))

    def test_one_made_before_its_obligation_counts_by_its_time(self):
        """Day 4 is further ahead than anything that was created with the schedule."""
        self.check_after_a_failed_run(4, 9)
        self.reconcile(4, 10)
        [row] = self.rows("checks", 4, 11)
        self.assertEqual((row["due_at"], row["late"]), (f"{self.day(4)} 07:00", "Late"))

    def test_a_correction_and_an_invalidation_stay_beside_the_check(self):
        first = self.check(0, 7, outcome="UNABLE_TO_INSPECT")["check_id"]
        with self.at(0, 8):
            second = self.correct_check(first, outcome="PASSED", explanation="Seen")["check_id"]
        with self.at(0, 9):
            self.invalidate(second)

        def told(*when, **values):
            return [(row["kind"], row["standing"]) for row in self.rows("checks", *when, **values)]

        self.assertEqual(told(1), [("Correction", "Invalidated"), ("Check", "Corrected")])
        # As of an earlier time, what came later is not known (REG-6), or it is asked for.
        self.assertEqual(told(1, as_of=self.local(0, 7, 30)), [("Check", "")])
        self.assertEqual(told(1, as_of=self.local(0, 7, 30), later="1"), [("Check", "Corrected")])
        self.assertEqual(
            told(1, as_of=self.local(0, 8, 30)), [("Correction", ""), ("Check", "Corrected")]
        )

    def test_the_place_is_the_one_of_then(self):
        self.check(0, 7)
        self.move(0, 8, name="Training room")
        self.check(0, 9, pin=self.leads)
        self.assertEqual(self.column("place", "checks", 1), ["Training room", "Not recorded"])
        self.assertEqual(
            self.column("place", "checks", 1, place="Training room"), ["Training room"]
        )

    def test_the_filters(self):
        self.check(0, 7)
        self.check(1, 7, actor=self.admin, outcome="FAILED")
        record = assets.asset_contexts(self.admin, [self.asset_id])[self.asset_id]
        for values, results in (
            ({"asset": self.asset_id}, ["Failed", "Passed"]),
            ({"asset": self.other_asset()}, []),
            ({"category": record.category}, ["Failed", "Passed"]),
            ({"category": "None of these"}, []),
            ({"person": str(self.crew.pk)}, ["Passed"]),
            ({"result": "FAILED"}, ["Failed"]),
            ({"from": self.day(1)}, ["Failed"]),
            ({"to": self.day(0)}, ["Passed"]),
            ({"from": self.day(0), "to": self.day(1)}, ["Failed", "Passed"]),
        ):
            with self.subTest(**values):
                self.assertEqual(self.column("result", "checks", 2, **values), results)

    def other_asset(self):
        return next(
            row.pk for row in assets.asset_subjects(str(self.org.pk)) if row.pk != self.asset_id
        )

    def test_a_wrong_filter_is_named(self):
        for field, value in (
            ("asset", "nonsense"),
            ("asset", str(uuid4())),
            ("person", "nonsense"),
            ("result", "NOT_APPLICABLE"),
            ("from", "2026-2-1"),
            ("to", "9999-12-31"),
            ("as_of", "yesterday"),
            ("as_of", self.local(2)),
        ):
            with self.subTest(field, value=value):
                with self.assertRaises(check_reports.InvalidFilter) as caught:
                    self.run_report("checks", 1, **{field: value})
                self.assertEqual(caught.exception.field, field)
        with self.assertRaises(check_reports.InvalidFilter) as caught:
            self.run_report("checks", 1, **{"from": self.day(1), "to": self.day(0)})
        self.assertEqual(caught.exception.field, "from")

    def test_too_many_records_are_refused_and_not_cut(self):
        self.check(0, 7)
        self.check(0, 7, pin=self.leads)
        with patch.object(check_reports, "MAX_SOURCE_ROWS", 1):
            with self.assertRaises(reports.ReportTooLarge):
                self.run_report("checks", 1)

    def test_the_number_of_queries_does_not_grow_with_the_checks(self):
        self.check(0, 7)
        with self.assertNumQueries(FuzzyInt(1, 40)) as one:
            self.rows("checks", 5)
        for day in range(1, 4):
            self.check(day, 7)
            self.check(day, 7, pin=self.leads)
        with self.assertNumQueries(len(one.captured_queries)):
            self.rows("checks", 5)


class FuzzyInt(int):
    """Equal to every number from ``low`` to ``high``."""

    def __new__(cls, low, high):
        found = super().__new__(cls, high)
        found.low, found.high = low, high
        return found

    def __eq__(self, other):
        return self.low <= other <= self.high

    __hash__ = int.__hash__


class PeopleReportTests(ReportCase):
    def test_who_checked_what_how_often(self):
        self.check(0, 7)
        self.check(0, 7, 10, pin=self.leads)
        self.check(1, 7)
        self.check(1, 7, 10, pin=self.leads, actor=self.admin)
        rows = {row["person"]: row for row in self.rows("people", 2)}
        crew = rows[self.crew.display_name]
        self.assertEqual((crew["checks"], crew["items"]), (3, 2))
        self.assertEqual(
            (crew["first_at"], crew["last_at"]), (f"{self.day(0)} 07:00", f"{self.day(1)} 07:00")
        )
        self.assertEqual(rows[self.admin.display_name]["checks"], 1)

    def test_a_correction_is_no_further_check_and_an_invalidated_one_is_none(self):
        first = self.check(0, 7, outcome="UNABLE_TO_INSPECT")["check_id"]
        with self.at(0, 8):
            self.correct_check(first, outcome="PASSED", explanation="Seen")
        self.assertEqual(self.column("checks", "people", 1), [1])
        second = self.check(1, 7)["check_id"]
        with self.at(1, 8):
            self.invalidate(second)
        self.assertEqual(self.column("checks", "people", 2), [1])
        self.assertEqual(self.column("checks", "people", 2, as_of=self.local(1, 7, 30)), [2])


class ProblemsReportTests(ReportCase):
    def test_a_problem_as_it_was_at_each_moment(self):
        self.move(0, 5, name="Bay 1")
        with self.at(0, 6):
            problem_id = self.in_progress(item_id=self.power["asset_item_id"])
        self.move(0, 7, name="Bay 2")
        with self.at(0, 8):
            self.do(commands.record_correction, problem_id, self.crew)
        with self.at(0, 9):
            self.do(closure.close_administrator, problem_id, self.admin, explanation="Done")
        with self.at(0, 10):
            self.do(closure.reopen_administrator, problem_id, self.admin, explanation="Again")

        def told(*when):
            [row] = self.rows("problems", 2, as_of=self.local(*when))
            return row["status"], row["corrected_at"][-5:], row["closed_at"][-5:]

        self.assertEqual(told(0, 6), ("In Progress", "", ""))
        self.assertEqual(told(0, 8), ("Pending Verification", "08:00", ""))
        self.assertEqual(told(0, 9), ("Closed — Administrator", "08:00", "09:00"))
        self.assertEqual(told(0, 10), ("Open", "", ""))
        [row] = self.rows("problems", 2)
        self.assertEqual((row["place"], row["status"]), ("Bay 1", "Open"))
        self.assertEqual(row["assignee"], self.crew.display_name)
        self.assertEqual(self.rows("problems", 2, as_of=self.local(0, 5)), ())
        self.assertEqual(self.rows("problems", 2, status="PENDING_VERIFICATION"), ())

    def test_past_its_deadline_it_is_overdue(self):
        with self.at(0, 6):
            self.report(self.admin, deadline=self.when(0, 12))
        self.assertEqual(self.column("overdue", "problems", 0, 11), [""])
        self.assertEqual(self.column("overdue", "problems", 0, 13), ["Overdue"])


class AccessTests(ReportCase):
    def setUp(self):
        super().setUp()
        self.check(0, 7)

    def get(self, view, user=None, groups=None, **values):
        request = RequestFactory().get("/equipment-maintenance/check-reports/", values)
        request.cya_user = user or self.admin
        with self.at(1), timezone.override(ZoneInfo("UTC")):
            if groups is None:
                return view(request)
            with patch("cya.maintenance.check_policy.user_groups", return_value=frozenset(groups)):
                return view(request)

    def export(self, **values):
        values = {"report": "checks", "format": "csv", "operation_id": str(uuid4()), **values}
        return self.get(check_report_pages.export, **values)

    def test_check_equipment_or_view_is_enough(self):
        for groups, status in (
            (("check_equipment",), 200),
            (("view",), 200),
            (("manage_checks",), 403),
            ((), 403),
        ):
            for call in (self.get, self.export):
                with self.subTest(groups=groups, call=call.__name__):
                    values = {"groups": groups}
                    if call == self.get:
                        page = self.get(check_report_pages.report_page, run="1", **values)
                    else:
                        page = self.export(**values)
                    self.assertEqual(page.status_code, status)

    def test_someone_of_another_agency_sees_nothing_of_it(self):
        _other, stranger = other_agency()
        with self.assertRaises(reports.ReportAccessDenied):
            self.run_report("checks", 1, user=stranger)

    def test_the_page_shows_the_report_and_keeps_the_filters(self):
        page = self.get(check_report_pages.report_page, report="checks", run="1", result="PASSED")
        self.assertContains(page, "1 row.")
        self.assertContains(page, '<option value="PASSED" selected>Passed</option>', html=True)
        self.assertContains(page, "result=PASSED")
        page = self.get(check_report_pages.report_page, run="1", as_of="nonsense")
        self.assertContains(page, "Enter a valid date and time.", status_code=400)
        self.assertContains(
            page,
            'type="datetime-local" value="nonsense" aria-invalid="true"',
            status_code=400,
        )
        page = self.get(check_report_pages.report_page, report="nonsense")
        self.assertEqual(page.status_code, 400)

    def test_an_export_is_recorded_with_its_filters(self):
        operation_id = str(uuid4())
        page = self.export(operation_id=operation_id, result="PASSED")
        self.assertEqual(page.status_code, 200)
        note, heading, row = list(csv.reader(io.StringIO(page.content.decode())))
        self.assertTrue(note[0].startswith("As recorded by "))
        self.assertEqual((heading[0], row[4]), ("Asset", "Passed"))
        receipt = CommandReceipt.objects.get(operation_id=operation_id)
        event = AuditEvent.objects.get(command=receipt)
        values = event.new_snapshot["values"]
        self.assertEqual((values["rows"], values["filters"]), (1, {"result": "PASSED"}))
        # The same request answers again, and another one can't use its id.
        again = self.export(operation_id=operation_id, result="PASSED")
        self.assertEqual(again.content, page.content)
        self.assertEqual(self.export(operation_id=operation_id).status_code, 409)
        self.assertEqual(self.export(operation_id="nonsense").status_code, 400)
        self.assertEqual(self.export(format="pdf").status_code, 400)

    def test_a_refused_export_is_recorded(self):
        self.assertEqual(self.export(result="nonsense").status_code, 400)
        self.assertTrue(
            AuditEvent.objects.filter(
                organization=self.org, outcome="FAILED", reason_code="INVALID_FILTER"
            ).exists()
        )

    def test_a_cell_is_never_a_formula(self):
        self.check(0, 8, outcome="FAILED", explanation="=1+1")
        rows = list(csv.reader(io.StringIO(self.export().content.decode())))
        self.assertIn("'=1+1", rows[2])
        book = load_workbook(io.BytesIO(self.export(format="xlsx").content))
        self.assertIn("'=1+1", [cell.value for cell in book.active[3]])

    def test_until_equipment_checks_are_open_nothing_is_reachable(self):
        with patch("cya.maintenance.check_gate._OPEN", False):
            for view in (check_report_pages.report_page, check_report_pages.export):
                with self.assertRaises(Http404):
                    self.get(view)
