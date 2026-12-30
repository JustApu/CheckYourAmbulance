"""Reports of the checks and problems of assets, and their export (SPEC RPT-12, issue #844)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import csv
import io
from collections import Counter
from datetime import time
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.http import Http404
from django.test import RequestFactory
from django.utils import timezone
from openpyxl import load_workbook

from cya.accounts.models import User
from cya.attention.readiness import fleet_readiness
from cya.conditions import asset_uti
from cya.core import admin_pages
from cya.core.models import AuditEvent, CommandReceipt
from cya.core.row_budget import RowBudget
from cya.deficiencies import closure, commands, expansion, suspension
from cya.deficiencies.models import DeficiencyEvent
from cya.equipment_maintenance import check_report_pages, check_reports, check_templates
from cya.maintenance import assets, reports
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.tests import test_asset_obligation_commands as base
from cya.obligations import asset_obligations
from cya.obligations.models import Obligation
from cya.routing.modules import EQUIPMENT_MAINTENANCE, test_agency_modules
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

    def read(self, kind, *when, **values):
        """({model: how many of its stored rows the report took}, the rows of the report).

        One row less than all of them together, and it is refused.
        """
        taken = Counter()

        def take(budget, rows):
            found = original(budget, rows)
            taken[rows.model.__name__] += len(found)
            return found

        original = RowBudget.take
        with patch.object(RowBudget, "take", take):
            rows = self.rows(kind, *when, **values)
        total = sum(taken.values())
        with patch.object(check_reports, "MAX_SOURCE_ROWS", total):
            self.assertEqual(self.rows(kind, *when, **values), rows)
        with patch.object(check_reports, "MAX_SOURCE_ROWS", total - 1):
            with self.assertRaises(reports.ReportTooLarge):
                self.run_report(kind, *when, **values)
        return {model: count for model, count in taken.items() if count}, rows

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
        taken, _rows = self.read("checks", 1)
        self.assertEqual(taken, {"CheckRecord": 2, "CheckObligationLink": 2})

    def test_what_was_decided_about_the_checks_counts_as_well(self):
        first = self.check(0, 7, outcome="UNABLE_TO_INSPECT")["check_id"]
        with self.at(0, 8):
            self.correct_check(first, outcome="PASSED", explanation="Seen")
        taken, _rows = self.read("checks", 1)
        self.assertEqual(taken, {"CheckRecord": 2, "CheckEvent": 1, "CheckObligationLink": 2})

    def test_what_a_check_without_a_link_counts_for_is_bounded_too(self):
        """Only what was created after its window had opened is read, not all that was due."""
        self.check_after_a_failed_run(4, 9)
        self.reconcile(4, 10)
        rows = Obligation.all_subjects.filter(asset_id=self.asset_id)
        late = rows.filter(recorded_at=self.when(4, 10), early_at__lte=self.when(4, 9)).count()
        self.assertLess(late, rows.count())
        taken, _rows = self.read("checks", 4, 11)
        # The check of the report, and the same as the first check of what it counts for.
        self.assertEqual(taken, {"CheckRecord": 2, "Obligation": late})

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


class DueReportTests(ReportCase):
    def due(self, *when, **values):
        """[(item, day due, state, result, checked, by)], the newest due time first."""
        return [
            (
                row["item"],
                row["due_at"][:10],
                row["state"],
                row["result"],
                row["checked_at"][-5:],
                row["person"],
            )
            for row in self.rows("due", *when, **values)
        ]

    def name(self, pin):
        key = str(pin["asset_item_version_id"]), str(pin["asset_item_id"])
        return check_reports.item_names(self.org.pk, {key})[key]

    def states(self, *when, **values):
        """{day due: state} of the power check."""
        name = self.name(self.power)
        return {
            row["due_at"]: row["state"]
            for row in self.rows("due", *when, **values)
            if row["item"] == name
        }

    def on(self, day):
        return f"{self.day(day)} 07:00"

    def status(self, status, *when):
        revision = assets.asset_contexts(self.admin, [self.asset_id])[self.asset_id].revision
        with self.at(*when):
            assets.set_equipment_asset_status(
                asset_id=self.asset_id,
                revision=revision,
                reason="Synthetic",
                status=status,
                **self.context(self.admin),
            )

    def test_an_unmet_check_goes_through_its_states(self):
        self.reconcile(0, 6)
        for when, state in (
            ((0, 5, 59), None),
            ((0, 6), "Open, not due yet"),
            ((0, 7), "Due"),
            ((0, 9), "Overdue"),
            ((1, 6), "Missed"),
        ):
            with self.subTest(when=when):
                self.assertEqual(self.states(*when).get(self.on(0)), state)

    def test_on_time_late_and_unable_are_told_apart(self):
        self.check(0, 7)
        self.check(1, 9, outcome="FAILED")
        self.check(2, 7, outcome="UNABLE_TO_INSPECT")
        crew = self.crew.display_name
        found = self.due(2, 7, 30)
        power = [row[1:] for row in found if row[0] == self.name(self.power)]
        leads = [row[2] for row in found if row[0] == self.name(self.leads)]
        self.assertEqual(
            power,
            [
                (self.day(2), "Due", "Unable to Inspect", "07:00", crew),
                (self.day(1), "Done late", "Failed", "09:00", crew),
                (self.day(0), "Done on time", "Passed", "07:00", crew),
            ],
        )
        self.assertEqual(leads, ["Due", "Missed", "Missed"])

    def test_a_correction_keeps_the_time_and_person_of_the_first_check(self):
        first = self.check(0, 7, outcome="UNABLE_TO_INSPECT")["check_id"]
        with self.at(0, 9):
            self.correct_check(first, actor=self.crew, outcome="PASSED", explanation="Seen")
        [row] = [row for row in self.due(0, 10) if row[3]]
        self.assertEqual(row[2:5], ("Done on time", "Passed", "07:00"))
        [row] = [row for row in self.due(0, 10, as_of=self.local(0, 7, 30)) if row[3]]
        self.assertEqual(row[2:5], ("Due", "Unable to Inspect", "07:00"))

    def test_one_completed_after_unable_is_named_apart(self):
        unable = self.check(0, 6, outcome="UNABLE_TO_INSPECT")
        with self.at(0, 7):
            asset_uti.complete_unable_asset_obligation(
                obligation_id=unable["obligation_id"],
                check_id=unable["check_id"],
                explanation="Synthetic",
                **self.context(self.admin),
            )
        [row] = [row for row in self.due(0, 8) if row[3]]
        self.assertEqual(
            row[2:],
            (
                "Done on time",
                "Completed by supervisor — unable to inspect",
                "07:00",
                self.admin.display_name,
            ),
        )

    def test_exempt_is_never_done_and_paused_is_not_overdue(self):
        self.reconcile(0, 6)
        self.status("OUT_OF_SERVICE", 0, 9)
        self.assertEqual(self.states(0, 10)[self.on(0)], "Not done, checks paused")
        # The next one is exempt only if the asset is still out then.
        self.assertNotIn(self.on(1), self.states(1, 6, 30))
        self.check(1, 7)
        self.status("IN_SERVICE", 1, 9)
        rows = {row[1:4] for row in self.due(1, 10)}
        self.assertEqual(
            rows,
            {
                (self.day(1), "Exempt — out of service", ""),
                (self.day(0), "Missed", ""),
            },
        )

    def test_a_suspended_item_has_its_own_state(self):
        with self.at(0, 5):
            problem_id = self.in_progress(item_id=self.power["asset_item_id"])
            self.do(
                suspension.suspend_checks,
                problem_id,
                explanation="Synthetic",
                items=[{"item_id": self.power["asset_item_id"]}],
            )
        self.assertEqual(self.states(0, 9)[self.on(0)], "Known Problem — Check Suspended")

    def test_nothing_is_owed_for_any_break_before_the_moment(self):
        """Not only for the last one (EQC-17)."""
        self.reconcile(0, 6)
        self.reconcile(2, 0)
        self.reconcile(4, 0)
        with self.broken((0, 12), (1, 12), (2, 12), (3, 12)):
            owed = {self.on(0): "Missed", self.on(2): "Missed", self.on(4): "Overdue"}
            self.assertEqual(self.states(4, 9), owed)
            # As of a moment between the two, what is due in the later one was still to come.
            self.assertEqual(
                self.states(4, 9, as_of=self.local(2, 9)),
                {self.on(0): "Missed", self.on(2): "Overdue"},
            )

    def test_the_place_is_that_of_the_check_or_of_the_due_time(self):
        self.check(0, 6)
        self.move(0, 6, 30, name="Bay 1")
        self.move(0, 8, name="Bay 2")
        self.assertEqual(
            {(row["result"], row["place"]) for row in self.rows("due", 0, 9)},
            {("Passed", "Not recorded"), ("", "Bay 1")},
        )
        self.assertEqual(len(self.rows("due", 0, 9, place="Bay 1")), 1)
        self.assertEqual(self.rows("due", 0, 9, place="Bay 2"), ())

    def test_the_filters(self):
        self.check(0, 7)
        self.reconcile(1, 7)
        for values, states in (
            ({"asset": self.asset_id}, ["Due", "Due", "Done on time", "Missed"]),
            ({"category": "None of these"}, []),
            ({"state": "MISSED"}, ["Missed"]),
            ({"state": "ON_TIME"}, ["Done on time"]),
            ({"from": self.day(1)}, ["Due", "Due"]),
            ({"to": self.day(0)}, ["Done on time", "Missed"]),
        ):
            with self.subTest(**values):
                self.assertEqual(
                    sorted(self.column("state", "due", 1, 7, **values)), sorted(states)
                )
        with self.assertRaises(check_reports.InvalidFilter):
            self.run_report("due", 1, state="COMPLIANT")

    def test_without_a_first_day_it_starts_a_month_back_and_says_so(self):
        self.reconcile(0, 7)
        shown = self.run_report("due", 31, 12)
        self.assertIn(f"Due times from {self.day(0)}, because", shown.note)
        self.assertEqual(self.states(31, 12)[self.on(0)], "Missed")
        self.assertNotIn(self.on(0), self.states(32, 12))
        self.assertNotIn("because", self.run_report("due", 32, 12, **{"from": self.day(0)}).note)

    def test_too_many_are_refused(self):
        with patch.object(check_reports, "MAX_SOURCE_ROWS", 1):
            with self.assertRaises(reports.ReportTooLarge):
                self.run_report("due", 1)

    def test_a_long_history_of_places_is_refused_only_within_the_chosen_days(self):
        for hour in range(12):
            self.move(1, hour, 30, name=f"Bay {hour}")
        self.reconcile(2, 0)
        # Day 1 at 07:00 and day 2 at 07:00, with the change before and the five in between.
        taken, rows = self.read("due", 2, 9, **{"from": self.day(1), "to": self.day(2)})
        self.assertEqual({row["place"] for row in rows}, {"Bay 6", "Bay 11"})
        self.assertEqual(taken["PropertyAssetEvent"], 6)
        # Day 2 alone needs one change, however many came before it.
        taken, rows = self.read("due", 2, 9, **{"from": self.day(2)})
        self.assertEqual({row["place"] for row in rows}, {"Bay 11"})
        self.assertEqual(taken["PropertyAssetEvent"], 1)

    def test_what_was_done_about_a_due_time_counts_as_well(self):
        first = self.check(0, 7, outcome="UNABLE_TO_INSPECT")["check_id"]
        with self.at(0, 8):
            self.correct_check(first, outcome="PASSED", explanation="Seen")
        taken, _rows = self.read("due", 0, 9)
        owed = taken.pop("ObligationSelection")
        self.assertGreater(owed, 1)
        self.assertEqual(
            taken,
            {"CheckRecord": 2, "CheckEvent": 1, "CheckObligationLink": 2, "PropertyAssetEvent": 1},
        )

    def test_too_many_changes_of_status_are_refused(self):
        self.reconcile(0, 6)
        self.status("OUT_OF_SERVICE", 0, 9)
        with patch("cya.inventory.shared_assets.STATUS_ROWS", 1):
            with self.assertRaises(reports.ReportTooLarge):
                self.run_report("due", 0, 10)

    def second_asset(self):
        """The id of a second asset that is due at the same time."""
        with self.at(0, 5):
            pump = assets.create_equipment_asset(
                values={"asset_tag": "PUMP-8", "name": "Suction pump"}, **self.context(self.admin)
            ).body["asset_id"]
            template = check_templates.save_template(
                user=self.admin,
                name="Pump",
                items=[{"name": "Case", "kind": "condition"}],
                schedule={
                    "repeat": "daily",
                    "every": None,
                    "weekdays": [],
                    "due_time": time(7),
                    "window_seconds": 3600,
                    "grace_seconds": 3600,
                },
                **admin_pages.context_ids(self.admin),
            ).body
            check_templates.apply_template(
                user=self.admin,
                template_id=template["template_id"],
                expected_revision=1,
                asset_ids=[pump],
                skipped={},
                first_date=self.first_day,
                **admin_pages.context_ids(self.admin),
            )
        return pump

    def test_many_assets_take_as_many_queries_as_one(self):
        """Each asset keeps its own states."""
        self.check(0, 7)
        self.check(0, 7, pin=self.leads, outcome="UNABLE_TO_INSPECT")
        second = self.second_asset()
        with self.at(0, 9):
            asset_obligations.reconcile_asset(self.org.pk, second)
        self.check(1, 7)
        alone, queries = [], []
        for asset_id in (self.asset_id, second):
            with self.assertNumQueries(FuzzyInt(1, 60)) as one:
                alone.append(self.rows("due", 1, 9, asset=asset_id))
            queries.append(len(one.captured_queries))
        with self.assertNumQueries(FuzzyInt(1, max(queries))):
            rows = self.rows("due", 1, 9)
        self.assertEqual([len(of) for of in alone], [4, 2])
        for of in alone:
            self.assertEqual([row for row in rows if row["asset"] == of[0]["asset"]], list(of))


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
        item = [{"item_id": self.leads["asset_item_id"]}]
        with self.at(0, 8, 20):
            self.do(expansion.expand_scope, problem_id, explanation="Also", items=item)
        with self.at(0, 8, 40):
            self.do(suspension.suspend_checks, problem_id, explanation="Out", items=item)
        with self.at(0, 9):
            self.do(closure.close_administrator, problem_id, self.admin, explanation="Done")
        with self.at(0, 10):
            self.do(closure.reopen_administrator, problem_id, self.admin, explanation="Again")

        def told(*when):
            [row] = self.rows("problems", 2, as_of=self.local(*when))
            return row["status"], row["corrected_at"][-5:], row["closed_at"][-5:]

        self.assertEqual(told(0, 6), ("In Progress", "", ""))
        self.assertEqual(told(0, 8), ("Pending Verification", "08:00", ""))
        # What happens while it waits for its verification leaves the correction in effect.
        self.assertEqual(told(0, 8, 20), ("Pending Verification", "08:00", ""))
        self.assertEqual(told(0, 8, 40), ("Pending Verification", "08:00", ""))
        self.assertEqual(told(0, 9), ("Closed — Administrator", "08:00", "09:00"))
        self.assertEqual(told(0, 10), ("Open", "", ""))
        [row] = self.rows("problems", 2)
        self.assertEqual((row["place"], row["status"]), ("Bay 1", "Open"))
        self.assertEqual(row["assignee"], self.crew.display_name)
        self.assertEqual(self.rows("problems", 2, as_of=self.local(0, 5)), ())
        self.assertEqual(self.rows("problems", 2, status="PENDING_VERIFICATION"), ())

    def test_a_long_history_of_a_problem_is_refused_and_not_cut(self):
        with self.at(0, 6):
            problem_id = self.in_progress(item_id=self.power["asset_item_id"])
        for minute, person in enumerate((self.supervisor, self.crew) * 3):
            with self.at(0, 7, minute):
                self.do(commands.assign_deficiency, problem_id, assignee_id=str(person.pk))
        events = DeficiencyEvent.objects.filter(deficiency_id=problem_id).count()
        taken, [row] = self.read("problems", 1)
        self.assertEqual(taken["DeficiencyEvent"], events)
        self.assertEqual((row["status"], row["assignee"]), ("In Progress", self.crew.display_name))

    def test_a_long_history_of_places_does_not_hide_where_a_problem_was(self):
        for hour in range(6):
            self.move(0, hour, name=f"Bay {hour}")
        with self.at(0, 6):
            self.report(self.admin)
        for hour in range(7, 12):
            self.move(0, hour, name=f"Bay {hour}")
        taken, [row] = self.read("problems", 1)
        self.assertEqual((taken["PropertyAssetEvent"], row["place"]), (1, "Bay 5"))

    def test_past_its_deadline_it_is_overdue(self):
        with self.at(0, 6):
            self.report(self.admin, deadline=self.when(0, 12))
        self.assertEqual(self.column("overdue", "problems", 0, 11), [""])
        self.assertEqual(self.column("overdue", "problems", 0, 13), ["Overdue"])


class VehicleTests(ReportCase):
    def test_the_readiness_of_vehicles_counts_nothing_of_an_asset_on_one(self):
        """RPT-5, RPT-5a: not now, and not as of an earlier time."""

        def readiness():
            now = self.when(2, 12)
            return [
                fleet_readiness(str(self.org.pk), as_of=as_of, now=now)
                for as_of in (None, self.when(2))
            ]

        with self.at(0, 5):
            revision = assets.asset_contexts(self.admin, [self.asset_id])[self.asset_id].revision
            assets.move_equipment_asset(
                asset_id=self.asset_id,
                revision=revision,
                place_kind="VEHICLE",
                vehicle_id=str(self.vehicles[0].pk),
                **self.context(self.admin),
            )
        before = readiness()
        self.assertIn(str(self.vehicles[0].pk), {row.vehicle_id for row in before[0].vehicles})
        self.check(0, 7, outcome="FAILED")
        self.check(1, 7, outcome="UNABLE_TO_INSPECT")
        self.reconcile(2, 9)
        states = {row["state"] for row in self.rows("due", 2, 9)}
        self.assertEqual(states, {"Done on time", "Missed", "Overdue"})
        self.assertEqual(readiness(), before)


class AccessTests(ReportCase):
    def setUp(self):
        super().setUp()
        self.check(0, 7)

    def get(self, view, user=None, groups=None, when=(1,), **values):
        request = RequestFactory().get("/equipment-maintenance/check-reports/", values)
        request.cya_user = user or self.admin
        with self.at(*when), timezone.override(ZoneInfo("UTC")):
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

    def test_a_filter_that_names_something_of_another_agency_is_refused_at_its_field(self):
        other, stranger = other_agency()
        with test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(other.pk)), self.at(0, 5):
            bootstrap_maintenance_access(str(other.pk), EQUIPMENT_MAINTENANCE)
            asset_id = assets.create_equipment_asset(
                values={"asset_tag": "OTHER-1", "name": "Synthetic other pump"},
                **{**self.context(stranger), "organization_id": str(other.pk)},
            ).body["asset_id"]
        foreign = {"asset": asset_id, "person": str(stranger.pk)}
        for kind, names in check_reports.FILTERS.items():
            for name in foreign.keys() & set(names):
                with self.subTest(kind=kind, name=name):
                    with self.assertRaises(check_reports.InvalidFilter) as refused:
                        self.run_report(kind, 1, **{name: foreign[name]})
                    self.assertEqual(refused.exception.field, name)
        values = {"report": "checks", "person": foreign["person"]}
        page = self.get(check_report_pages.report_page, run="1", **values)
        self.assertContains(page, "Person: Choose one from the list.", status_code=400)
        self.assertEqual(self.export(**values).status_code, 400)

    def test_the_page_shows_the_report_and_keeps_the_filters(self):
        page = self.get(check_report_pages.report_page, report="checks", run="1", result="PASSED")
        self.assertContains(page, "1 row.")
        # The form leads to the result, which is below the filters.
        self.assertContains(page, '/check-reports/#result-heading"')
        self.assertContains(page, '<h2 id="result-heading">')
        self.assertContains(page, '<td class="report-words">Not recorded</td>', html=True)
        self.assertContains(page, '<option value="PASSED" selected>Passed</option>', html=True)
        self.assertContains(page, "result=PASSED")
        page = self.get(check_report_pages.report_page, run="1", as_of="nonsense")
        self.assertContains(page, "As of: Enter a valid date and time.", status_code=400)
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

    def test_the_same_request_later_gives_the_file_of_the_first_time(self):
        for kind in check_reports.LABELS:
            with self.subTest(kind=kind):
                asked = {"report": kind, "operation_id": str(uuid4())}
                first = self.export(**asked)
                self.assertEqual(self.export(when=(1, 0, 30), **asked).content, first.content)
        asked = {"operation_id": str(uuid4())}
        first = self.export(**asked)
        self.check(1, 7)
        self.assertEqual(self.export(when=(2,), **asked).content, first.content)
        self.assertNotEqual(self.export(when=(2,)).content, first.content)
        # A name is read as it is now, so the file would be another one.
        User.objects.filter(pk=self.crew.pk).update(display_name="Renamed")
        self.assertEqual(self.export(when=(2,), **asked).status_code, 409)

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
