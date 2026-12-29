"""The step that shows what a change does to what is owed (SPEC CFG-6, EQC-9, issue #839)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import re
from datetime import timedelta
from html import unescape
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.test import RequestFactory
from django.utils import timezone
from django.utils.html import strip_tags

from cya.core.audit_commands import CommandRefused
from cya.core.models import AuditEvent
from cya.equipment_maintenance import checklist_commands, checklist_pages, schedule_pages
from cya.equipment_maintenance.models import (
    EquipmentChecklistDraft,
    EquipmentChecklistEnd,
    EquipmentCheckSchedule,
)
from cya.maintenance.tests import test_asset_schedule_changes as base

VIEWS = {
    "set": schedule_pages.set_schedule,
    "end": schedule_pages.end_schedule,
    "publish": checklist_pages.publish_draft,
    "end checklist": checklist_pages.end_active_checklist,
}


class StepCase(base.ChangeCase):
    """Daily at 07:00 from day 0, an hour each side, with two items."""

    def post(self, kind, *when, user=None, **values):
        request = RequestFactory().post("/equipment-maintenance/", {**self.form(kind), **values})
        request.cya_user = user or self.admin
        with self.at(*when), timezone.override(ZoneInfo("UTC")):
            return VIEWS[kind](request, self.asset_id)

    def form(self, kind):
        found = {"operation_id": str(uuid4()), "checklist_id": self.checklist_id}
        if kind == "set":
            return {
                **found,
                "expected_revision": "1",
                "repeat": "daily",
                "every": "",
                "first_date": self.first_day.isoformat(),
                "due_time": "12:00",
                "window_amount": "1",
                "window_unit": "hours",
                "grace_amount": "1",
                "grace_unit": "hours",
                "effective_at": "",
            }
        if kind == "end":
            return {
                **found,
                "expected_revision": "1",
                "reason": "Stored <b>away</b>",
                "end_effective_at": "",
            }
        if kind == "publish":
            draft = EquipmentChecklistDraft.objects.get(asset_id=self.asset_id)
            return {
                "operation_id": str(uuid4()),
                "expected_revision": str(draft.revision),
                "expected_draft_id": str(draft.pk),
                "effective_at": "",
            }
        return {**found, "reason": "Replaced"}

    def text(self, page):
        """The words of the page, and the fields of its form."""
        html = page.content.decode()
        fields = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', html))
        return " ".join(unescape(strip_tags(html)).split()), {
            name: unescape(value) for name, value in fields.items()
        }

    def stamp(self, day, hour):
        return f"{self.first_day + timedelta(days=day)} {hour:02}:00"

    def draft(self, *names, keep=()):
        """A draft with these items kept and new ones added."""
        items = [
            {"name": name, "instructions": "", "kind": "condition", "draft_item_id": str(uuid4())}
            for name in names
        ]
        items += [
            {"name": "Kept", "instructions": "", "kind": "condition", "item_id": pin}
            for pin in keep
        ]
        checklist_commands.save_checklist_draft(
            user=self.admin,
            asset_id=self.asset_id,
            checklist_id=self.checklist_id,
            source_version_id=self.power["asset_item_version_id"],
            expected_draft_id=None,
            expected_revision=0,
            items=items,
            **self.context(self.admin),
        )


class StepTests(StepCase):
    def test_a_new_schedule_is_shown_and_then_made(self):
        self.check(0, 6, 10)
        page = self.post("set", 0, 7, 30)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(EquipmentCheckSchedule.objects.count(), 1)
        text, fields = self.text(page)
        self.assertIn("Nothing has been changed yet.", text)
        self.assertIn("Every day at 12:00", text)
        self.assertIn("It applies at once.", text)
        self.assertRegex(
            text, rf"Due {self.stamp(0, 7)}: 1 item \(.+\) stays owed until {self.stamp(0, 11)}\."
        )
        self.assertIn("1 item is already checked for this date and not asked for again", text)
        done = self.post("set", 0, 7, 40, **{k: fields[k] for k in ("effect", "operation_id")})
        self.assertEqual(done.status_code, 302)
        self.assertEqual(EquipmentCheckSchedule.objects.count(), 2)

    def test_the_form_repeats_what_was_sent(self):
        page = self.post("end", 0, 7, 30)
        text, fields = self.text(page)
        self.assertIn("Reason: Stored <b>away</b>", text)
        self.assertNotIn("<b>away</b>", page.content.decode())
        self.assertEqual(fields["reason"], "Stored <b>away</b>")
        self.assertEqual(
            (fields["checklist_id"], fields["expected_revision"]), (self.checklist_id, "1")
        )
        self.assertIn("2 items", text)
        self.assertIn("become Missed.", text)

    def test_what_changed_in_between_is_shown_anew(self):
        _text, fields = self.text(self.post("set", 0, 7, 30))
        self.check(0, 7, 35)
        page = self.post("set", 0, 7, 40, effect=fields["effect"])
        self.assertEqual(page.status_code, 409)
        text, again = self.text(page)
        self.assertIn("Nothing was changed.", text)
        self.assertNotIn("Nothing has been changed yet.", text)
        self.assertIn("This is not what the page showed", text)
        self.assertNotEqual(again["effect"], fields["effect"])
        self.assertEqual(EquipmentCheckSchedule.objects.count(), 1)
        self.assertEqual(self.post("set", 0, 7, 45, effect=again["effect"]).status_code, 302)

    def test_a_change_for_later_says_when(self):
        when = f"{self.first_day}T07:30"
        text, _fields = self.text(self.post("end", 0, 1, end_effective_at=when))
        self.assertIn(f"It applies from {self.first_day} 07:30.", text)
        self.assertIn("What it does to checks that are open then", text)
        self.assertIn("if nothing else is checked before then", text)

    def test_with_nothing_open_it_says_so(self):
        text, _fields = self.text(self.post("end", 0, 3))
        self.assertIn("No check is open that has not been made, so nothing changes.", text)

    def test_the_end_of_the_checklist(self):
        text, fields = self.text(self.post("end checklist", 0, 6, 30))
        self.assertIn("are no longer owed.", text)
        self.assertEqual(EquipmentChecklistEnd.objects.count(), 0)
        page = self.post("end checklist", 0, 6, 40, effect=fields["effect"])
        self.assertEqual(page.status_code, 302)
        self.assertEqual(EquipmentChecklistEnd.objects.count(), 1)

    def test_the_next_version_names_what_it_adds_and_removes(self):
        """AC-75(10)."""
        self.draft("Filter", keep=[self.power["asset_item_id"]])
        text, fields = self.text(self.post("publish", 0, 7, 30))
        self.assertIn("It has 2 items.", text)
        self.assertRegex(
            text, r"New: 1 item\. A new item is owed .+ applies\. Filter Removed: 1 item\."
        )
        self.assertIn("becomes Missed.", text)
        page = self.post("publish", 0, 7, 40, effect=fields["effect"])
        self.assertEqual(page.status_code, 302)
        self.assertEqual(self.open_now(0, 7, 50, pin=self.leads), {7: "MISSED"})

    def test_a_new_item_from_the_moment_that_a_window_opens(self):
        """It is owed then, and the confirmation of that is the same each time."""
        self.draft("Filter", keep=[self.power["asset_item_id"]])
        when = {"effective_at": f"{self.first_day + timedelta(days=1)}T06:00"}
        text, fields = self.text(self.post("publish", 0, 1, **when))
        self.assertIn(f"Due {self.stamp(1, 7)}: 1 item (Filter) is owed from then on.", text)
        page = self.post("publish", 0, 1, 10, **when, effect=fields["effect"])
        self.assertEqual(page.status_code, 302)

    def test_another_schedule_in_between_shows_the_next_version_again(self):
        """The page of the version showed the next due times of the schedule before."""
        self.draft("Filter")
        _text, fields = self.text(self.post("publish", 0, 3))
        _text, schedule = self.text(self.post("set", 0, 3))
        self.assertEqual(self.post("set", 0, 3, effect=schedule["effect"]).status_code, 302)
        page = self.post("publish", 0, 3, effect=fields["effect"])
        self.assertEqual(page.status_code, 409)
        self.assertIn(self.stamp(0, 12), self.text(page)[0])

    def test_many_items_are_counted_and_can_be_opened(self):
        self.draft(*[f"Item {number}" for number in range(8)])
        self.assertContains(self.post("publish", 0, 1), "<summary>Show the 8 new items</summary>")
        with self.at(0, 1), patch.object(checklist_commands, "refuse_other_effect"):
            draft = EquipmentChecklistDraft.objects.get(asset_id=self.asset_id)
            checklist_commands.publish_checklist_draft(
                user=self.admin,
                asset_id=self.asset_id,
                expected_draft_id=str(draft.pk),
                expected_revision=1,
                **self.context(self.admin),
            )
        page = self.post("end", 0, 7, 30)
        self.assertContains(page, "<summary>Show the 8 items</summary>")

    def test_a_value_that_changed_after_the_step_is_shown_again(self):
        for kind, values in (
            ("set", {"due_time": "13:00"}),
            ("end", {"reason": "Another one"}),
            ("end checklist", {"reason": "Another one"}),
        ):
            with self.subTest(kind):
                _text, fields = self.text(self.post(kind, 0, 3))
                page = self.post(kind, 0, 3, **values, effect=fields["effect"])
                self.assertEqual(page.status_code, 409)
                text, _fields = self.text(page)
                self.assertIn(values.get("reason") or values["due_time"], text)
        self.assertEqual(EquipmentCheckSchedule.objects.count(), 1)
        self.assertEqual(EquipmentChecklistEnd.objects.count(), 0)

    def test_a_refusal_comes_before_the_step(self):
        for kind, values, status in (
            ("set", {"grace_amount": "30"}, 400),
            ("set", {"expected_revision": "0"}, 409),
            ("end", {"reason": " "}, 400),
            ("end checklist", {"checklist_id": str(uuid4())}, 409),
        ):
            with self.subTest(kind, **values):
                page = self.post(kind, 0, 7, 30, **values)
                self.assertEqual(page.status_code, status)
                self.assertNotContains(page, 'name="effect"', status_code=status)
        failed = AuditEvent.objects.filter(organization=self.org, outcome="FAILED")
        self.assertEqual(
            sorted(failed.values_list("reason_code", flat=True)),
            [
                "CHECKLIST_ENDED_OR_CHANGED",
                "INVALID_REASON",
                "SCHEDULE_OVERLAP",
                "STALE_CHECK_SCHEDULE",
            ],
        )

    def test_someone_who_may_not_change_it_never_sees_the_step(self):
        for kind in ("set", "end", "end checklist"):
            with self.subTest(kind):
                page = self.post(kind, 0, 7, 30, user=self.crew)
                self.assertEqual(page.status_code, 403)
                self.assertNotContains(page, 'name="effect"', status_code=403)
        denied = AuditEvent.objects.filter(organization=self.org, outcome="DENIED")
        self.assertEqual(denied.count(), 3)

    def test_the_command_refuses_a_made_up_effect(self):
        page = self.post("end checklist", 0, 7, 30, effect="0" * 64)
        self.assertEqual(page.status_code, 409)
        with self.assertRaises(CommandRefused), self.at(0, 7, 30):
            checklist_commands.end_checklist(
                asset_id=self.asset_id,
                checklist_id=self.checklist_id,
                reason="Synthetic",
                effect="0" * 64,
                user=self.admin,
                **self.context(self.admin),
            )
