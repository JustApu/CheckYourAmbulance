"""The setup page of an asset's check schedule (SPEC §11.12 EQC-8, EQC-16, issue #834)."""

import re
from datetime import time, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.http import Http404
from django.test import RequestFactory, SimpleTestCase
from django.utils import timezone

from cya.core.models import AuditEvent
from cya.equipment_maintenance import asset_pages, checklist_commands, checklist_pages, schedules
from cya.equipment_maintenance import schedule_pages as pages
from cya.equipment_maintenance.schedule_words import duration_text, repetition_text
from cya.equipment_maintenance.tests.test_schedules import KINDS, ScheduleCase
from cya.maintenance import assets
from cya.maintenance.check_schedule import DAY, HOUR
from cya.testing.equipment_checks import open_equipment_checks

MONTHLY = {
    "repeat": "months",
    "every": "1",
    "first_date": "2027-01-31",
    "due_time": "08:00",
    "window_amount": "",
    "window_unit": "hours",
    "grace_amount": "",
    "grace_unit": "hours",
    "effective_at": "",
}


class WordTests(SimpleTestCase):
    def test_durations(self):
        for seconds, text in (
            (0, "no time"),
            (60, "1 minute"),
            (HOUR, "1 hour"),
            (90 * 60, "90 minutes"),
            (36 * HOUR, "36 hours"),
            (3 * DAY, "3 days"),
            (61, "61 seconds"),
        ):
            self.assertEqual(duration_text(seconds), text)

    def test_repetitions(self):
        def text(**values):
            schedule = schedules.build_schedule(**values)
            return repetition_text(SimpleNamespace(**schedules.schedule_columns(schedule, "UTC")))

        self.assertEqual(text(**KINDS["every day"]), "Every day")
        self.assertEqual(text(**KINDS["chosen days"]), "Every Monday, Thursday and Sunday")
        self.assertEqual(text(**{**KINDS["chosen days"], "weekdays": [1]}), "Every Tuesday")
        self.assertEqual(
            text(**{**KINDS["chosen days"], "weekdays": [1, 4]}), "Every Tuesday and Friday"
        )
        self.assertEqual(text(**KINDS["days"]), "Every 10 days")
        self.assertEqual(text(**KINDS["months"]), "Every month")
        self.assertEqual(text(**{**KINDS["months"], "every": 3}), "Every 3 months")


class SchedulePageTests(ScheduleCase):
    def request(self, view, user=None, method="get", path="", **data):
        base = f"/equipment-maintenance/assets/{self.asset_id}/checklist/schedule/"
        request = getattr(RequestFactory(), method)(base + path, data)
        request.cya_user = user or self.admin
        # As the middleware does for the agency: a test before this one may have left another zone.
        with timezone.override(ZoneInfo(self.org.station_zone)):
            return view(request, data.get("asset_id", self.asset_id))

    def page(self, user=None, **query):
        return self.request(pages.schedule, user, **query)

    def references(self, revision=0):
        return {
            "operation_id": str(uuid4()),
            "checklist_id": self.checklist_id,
            "expected_revision": str(revision),
        }

    def post_set(self, user=None, revision=0, **values):
        data = {**self.references(revision), **MONTHLY, **values}
        return self.confirmed(pages.set_schedule, user, "set/", data)

    def confirmed(self, view, user, path, data):
        """What the page answers once the step that shows the effect was confirmed, if it came."""
        page = self.request(view, user, "post", path, **data)
        shown = re.search(r'name="effect" value="(\w+)"', page.content.decode())
        if shown is None:
            return page
        return self.request(view, user, "post", path, **data, effect=shown[1])

    def post_end(self, user=None, revision=1, **values):
        data = {
            **self.references(revision),
            "reason": "Stored for the winter",
            "end_effective_at": "",
            **values,
        }
        return self.confirmed(pages.end_schedule, user, "end/", data)

    def test_closed_the_page_does_not_exist(self):
        with open_equipment_checks(False):
            for view, method in (
                (pages.schedule, "get"),
                (pages.set_schedule, "post"),
                (pages.end_schedule, "post"),
            ):
                with self.subTest(view.__name__), self.assertRaises(Http404):
                    self.request(view, method=method)

    def test_an_unknown_asset_is_not_found(self):
        for asset_id in (str(uuid4()), "monitor"):
            with self.subTest(asset_id), self.assertRaises(Http404):
                self.page(asset_id=asset_id)

    def test_without_any_group_the_page_is_refused_and_audited(self):
        with patch("cya.maintenance.check_policy.user_groups", return_value=frozenset()):
            self.assertEqual(self.page(self.crew).status_code, 403)
            self.assertEqual(self.post_set(self.crew).status_code, 403)
        denied = AuditEvent.objects.filter(organization=self.org, outcome="DENIED")
        self.assertEqual(denied.count(), 2)
        request = RequestFactory().get("/")
        request.cya_user = None
        self.assertEqual(pages.schedule(request, self.asset_id).status_code, 302)

    def test_someone_who_may_only_check_reads_it(self):
        self.set()
        page = self.page(self.crew)
        self.assertContains(page, "Every day")
        self.assertContains(page, "From 1 hour before to 1 hour after")
        self.assertNotContains(page, 'class="admin-form"')
        refused = self.post_end(self.crew)
        self.assertContains(refused, "Not permitted.", status_code=403)
        self.assertEqual(len(self.rows()), 1)

    def test_an_empty_time_is_the_usual_one_and_an_entered_one_is_kept(self):
        page = self.post_set()
        self.assertEqual(page.status_code, 302)
        self.assertTrue(page.url.endswith("/checklist/schedule/?result=set"))
        row = self.rows()[0]
        self.assertEqual((row.window_seconds, row.grace_seconds), (3 * DAY, 3 * DAY))
        self.post_set(revision=1, window_amount="90", window_unit="minutes")
        row = self.rows()[1]
        self.assertEqual((row.window_seconds, row.grace_seconds), (90 * 60, 3 * DAY))
        self.post_set(revision=2, window_amount="0", grace_amount="2", grace_unit="days")
        row = self.rows()[2]
        self.assertEqual((row.window_seconds, row.grace_seconds), (0, 2 * DAY))

    def test_the_page_shows_the_schedule_what_waits_and_what_is_next(self):
        self.post_set()
        shown = self.page(result="set")
        self.assertContains(shown, "Schedule saved.")
        self.assertContains(shown, "Every month")
        self.assertContains(shown, "From 3 days before to 3 days after")
        self.assertContains(shown, 'value="2027-01-31"')
        first, second = (
            due.due_at for due in schedules.next_due_times(self.rows(), timezone.now(), 2)
        )
        self.assertContains(shown, first.strftime("%Y-%m-%d 08:00"))
        self.assertContains(shown, second.strftime("%Y-%m-%d 08:00"))
        later = timezone.now() + timedelta(days=400)
        self.post_end(end_effective_at=later.strftime("%Y-%m-%dT%H:%M"))
        shown = self.page()
        self.assertContains(shown, f"The schedule ends {later:%Y-%m-%d %H:%M}.")
        self.assertContains(shown, "Stored for the winter")
        self.assertContains(shown, "Set a schedule")
        self.assertNotContains(shown, 'id="end-heading"')

    def test_a_first_schedule_that_waits_is_not_called_none(self):
        never = "no check is ever due, overdue or missed"
        self.assertContains(self.page(), never)
        starts = timezone.now() + timedelta(days=30)
        self.post_set(effective_at=starts.strftime("%Y-%m-%dT%H:%M"))
        shown = self.page()
        self.assertNotContains(shown, never)
        self.assertContains(shown, "Nothing is due before the one below takes effect")
        self.assertContains(shown, f"From {starts:%Y-%m-%d %H:%M}: Every month at 08:00")
        self.assertContains(shown, "Next due")
        self.post_end(end_effective_at=(starts + timedelta(days=60)).strftime("%Y-%m-%dT%H:%M"))
        self.assertNotContains(self.page(), never)

    def test_the_page_never_contradicts_the_state_of_the_asset(self):
        """Every sentence about being due or checked, for each state and kind of schedule."""
        any_time = "can be checked at any time"
        never = "ever due, overdue or missed"
        not_before = "Nothing is due before the one below takes effect"
        blocked = "Any other change has to apply after that time"
        waits = (timezone.now() + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M")
        shown_by_schedule = {
            "none": {any_time, never},
            "in force": set(),
            "waiting": {any_time, not_before, blocked},
        }
        for state in ("in use", "retired", "ended"):
            for name, active in shown_by_schedule.items():
                with self.subTest(state, schedule=name):
                    self.asset_id = self.new_asset(uuid4().hex[:8], "Suction pump")
                    self.checklist_id = self.publish(self.asset_id)
                    if name != "none":
                        applies = waits if name == "waiting" else ""
                        self.assertEqual(self.post_set(effective_at=applies).status_code, 302)
                    asset = {"asset_id": self.asset_id, "reason": "No longer used"}
                    if state == "retired":
                        self.run_as(self.admin, assets.retire_equipment_asset, revision=1, **asset)
                    elif state == "ended":
                        asset["checklist_id"] = self.checklist_id
                        self.run_as(self.admin, checklist_commands.end_checklist, **asset)
                    page = self.page().content.decode()
                    expected = active if state == "in use" else set()
                    found = {
                        text for text in (any_time, never, not_before, blocked) if text in page
                    }
                    self.assertEqual(found, expected)
                    self.assertEqual("Next due" in page, state == "in use" and name != "none")
                    self.assertEqual("never applied" in page, (state, name) == ("ended", "waiting"))
                    self.assertEqual("Every month at 08:00" in page, name != "none")

    def test_the_form_opens_with_the_schedule_that_was_set(self):
        self.set(**KINDS["chosen days"], effective_at=None)
        shown = self.page().content.decode()
        for day, checked in (("0", True), ("1", False), ("3", True), ("6", True)):
            box = f'name="weekdays" value="{day}"' + (" checked" if checked else "") + ">"
            self.assertIn(box, shown)
        self.assertIn('<option value="days_of_week" selected>', shown)
        self.assertIn('name="due_time" value="07:00"', shown)
        self.assertIn('name="window_amount" value="1"', shown)
        self.assertIn('name="expected_revision" value="1"', shown)
        self.assertEqual(shown.count("<h1"), 1)

    def test_a_wrong_value_is_placed_and_what_was_typed_stays(self):
        for name, value, field in (
            ("repeat", "hourly", "repeat"),
            ("weekdays", ["1"], "weekdays"),
            ("weekdays", ["x"], "weekdays"),
            ("every", "", "every"),
            ("every", "1.5", "every"),
            ("every", "1201", "every"),
            ("first_date", "31 January", "first_date"),
            ("first_date", "1800-01-01", "first_date"),
            ("due_time", "8", "due_time"),
            ("due_time", "08:00:30", "due_time"),
            ("window_amount", "-1", "window_seconds"),
            ("window_unit", "weeks", "window_seconds"),
            ("grace_amount", "99999999", "grace_seconds"),
            ("effective_at", "tomorrow", "effective_at"),
            ("effective_at", "2027-02-30T08:00", "effective_at"),
        ):
            with self.subTest(name, value=value):
                shown = self.post_set(**{name: value, "grace_unit": "days"})
                self.assertContains(shown, pages.FIELD_MESSAGES[field], status_code=400)
                self.assertContains(shown, ' aria-invalid="true"', count=1, status_code=400)
                self.assertContains(shown, '<option value="months"', status_code=400)
                self.assertNotContains(shown, "Load the latest schedule", status_code=400)
        self.assertEqual(self.rows(), [])
        shown = self.post_set(
            every="3", grace_amount="60", grace_unit="days", window_amount="40", window_unit="days"
        )
        self.assertContains(shown, "would reach the time before the next one", status_code=400)
        self.assertContains(shown, 'name="grace_amount" value="60"', status_code=400)

    def test_a_refused_form_keeps_its_own_references(self):
        """Saving twice after a refusal never takes over what someone else did meanwhile."""
        self.post_set()
        self.set(revision=1, due_time=time(9))
        first = self.post_set(revision=1, every="2")
        self.assertContains(first, "Someone else changed this schedule", status_code=409)
        for _again in range(2):
            self.assertContains(first, 'name="expected_revision" value="1"', status_code=409)
            self.assertContains(first, 'name="every" value="2"', status_code=409)
            self.assertContains(first, "Load the latest schedule", status_code=409)
            first = self.post_set(revision=1, every="2")
        wrong = self.post_set(revision=1, every="x")
        self.assertContains(wrong, 'name="expected_revision" value="1"', status_code=400)
        self.assertContains(wrong, "Load the latest schedule", status_code=400)
        ended = self.post_end(revision=1, reason="Typed before")
        self.assertContains(ended, 'name="expected_revision" value="1"', status_code=409)
        self.assertContains(ended, "Typed before", status_code=409)
        self.assertEqual(len(self.rows()), 2)

    def test_a_refused_end_is_placed_in_its_own_form(self):
        self.post_set()
        shown = self.post_end(end_effective_at="soon")
        self.assertContains(
            shown, 'aria-describedby="form-error end-help"', count=1, status_code=400
        )
        shown = self.post_end(reason=" ")
        self.assertContains(shown, pages.FIELD_MESSAGES["reason"], status_code=400)
        self.assertEqual(self.post_end().status_code, 302)
        self.assertContains(self.page(result="ended"), "Schedule ended.")

    def test_a_form_that_is_not_this_pages_is_refused(self):
        for values in (
            {"section": "Bag"},
            {"kit": "Airway"},
            {"expected_revision": "x"},
            {"expected_revision": ""},
        ):
            with self.subTest(**values):
                self.assertEqual(self.post_set(**values).status_code, 400)
        self.assertEqual(self.post_set(operation_id="1").status_code, 400)
        self.assertEqual(self.post_end(weekdays="1").status_code, 400)

    def test_a_second_press_of_the_confirmation_answers_as_the_first(self):
        data = {**self.references(), **MONTHLY}
        step = self.request(pages.set_schedule, None, "post", "set/", **data).content.decode()
        self.assertEqual(self.rows(), [])
        self.assertNotIn(data["operation_id"], step)
        data["effect"] = re.search(r'name="effect" value="(\w+)"', step)[1]
        for every, status in (("1", 302), ("1", 302), ("2", 409)):
            data["every"] = every
            page = self.request(pages.set_schedule, None, "post", "set/", **data)
            self.assertEqual(page.status_code, status)
        self.assertEqual(len(self.rows()), 1)

    def test_without_a_checklist_in_use_there_is_no_form(self):
        self.post_set()
        self.run_as(
            self.admin,
            checklist_commands.end_checklist,
            asset_id=self.asset_id,
            checklist_id=self.checklist_id,
            reason="Replaced",
        )
        shown = self.page()
        self.assertContains(shown, "The checklist ended")
        self.assertContains(shown, "History")
        self.assertNotContains(shown, "Next due")
        self.assertNotContains(shown, 'class="admin-form"')
        self.asset_id = self.new_asset("PUMP-1", "Suction pump 1")
        shown = self.page()
        self.assertContains(shown, "has no published checklist")
        self.assertNotContains(shown, 'class="admin-form"')

    def test_a_retired_asset_shows_its_schedule_without_a_form(self):
        self.post_set()
        self.run_as(
            self.admin,
            assets.retire_equipment_asset,
            asset_id=self.asset_id,
            revision=1,
            reason="Broken",
        )
        shown = self.page()
        self.assertContains(shown, "retired or written off")
        self.assertContains(shown, "Every month")
        self.assertNotContains(shown, "Next due")
        self.assertNotContains(shown, 'class="admin-form"')

    def with_groups(self, *groups):
        """The crew member's own groups in the module, whatever the starting grants are."""
        held = patch("cya.maintenance.check_policy.user_groups", return_value=frozenset(groups))
        self.enterContext(held)
        self.enterContext(
            patch(
                "cya.equipment_maintenance.asset_pages.user_groups",
                return_value=frozenset(groups),
            )
        )

    def test_with_only_view_the_asset_links_to_it(self):
        self.with_groups("view")
        link = f"/equipment-maintenance/assets/{self.asset_id}/checklist/schedule/"
        self.assertContains(self.request(asset_pages.asset_detail, self.crew), link)
        shown = self.page(self.crew)
        self.assertContains(shown, "Back to Cardiac monitor 3")
        with open_equipment_checks(False):
            self.assertNotContains(self.request(asset_pages.asset_detail, self.crew), link)

    def test_with_only_check_equipment_it_offers_the_check_only_asset_page(self):
        """Check-only access shows the asset and check entry without maintenance details (MAZ-1)."""
        self.with_groups("check_equipment")
        asset_page = self.request(asset_pages.asset_detail, self.crew)
        self.assertEqual(asset_page.status_code, 200)
        self.assertContains(asset_page, "Check this asset")
        self.assertNotContains(asset_page, "Maintenance of this asset")
        shown = self.page(self.crew)
        self.assertContains(shown, "Cardiac monitor 3")
        links = re.findall(r'href="(/equipment-maintenance/[^"]*)"', shown.content.decode())
        # The pages of the module that this person may open (EQC-16, issues #836 and #844).
        self.assertEqual(
            set(links),
            {
                "/equipment-maintenance/assets/",
                "/equipment-maintenance/problems/",
                "/equipment-maintenance/check-reports/",
            },
        )
        with open_equipment_checks(False), self.assertRaises(Http404):
            self.page(self.crew)

    def test_the_asset_and_its_checklist_link_to_it_only_while_open(self):
        link = f"/equipment-maintenance/assets/{self.asset_id}/checklist/schedule/"
        self.assertContains(self.request(checklist_pages.checklist_settings), link)
        self.assertContains(self.request(asset_pages.asset_detail), link)
        with open_equipment_checks(False):
            self.assertNotContains(self.request(asset_pages.asset_detail), link)
