"""The setup pages of checklist templates and copies (SPEC §11.12 EQC-6, EQC-16, issue #835)."""

import re
from datetime import time
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db import OperationalError
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase
from django.utils import timezone

from cya.core.models import AuditEvent
from cya.equipment_maintenance import check_templates, checklist_commands, checklist_pages
from cya.equipment_maintenance import template_pages as pages
from cya.equipment_maintenance.models import (
    EquipmentChecklistDraft,
    EquipmentChecklistOpen,
    EquipmentCheckSchedule,
    EquipmentCheckTemplate,
)
from cya.equipment_maintenance.tests.test_templates import TemplateCase
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.check_schedule import DAY
from cya.routing.modules import EQUIPMENT_MAINTENANCE, test_agency_modules
from cya.testing.agency_case import other_agency
from cya.testing.equipment_checks import open_equipment_checks

SETUP = "/equipment-maintenance/setup/checklist-templates/"
BLANK = {
    "item_id": "",
    "draft_item_id": "",
    "item_name": "",
    "instructions": "",
    "kind": "condition",
    "expected_count": "",
    "unit": "",
    "minimum": "",
    "maximum": "",
}
NO_SCHEDULE = {
    "repeat": "",
    "every": "",
    "due_time": "",
    "window_amount": "",
    "window_unit": "hours",
    "grace_amount": "",
    "grace_unit": "hours",
}
MONTHLY = {**NO_SCHEDULE, "repeat": "months", "every": "1", "due_time": "08:00"}
VEHICLE_NOTE = "An ambulance, a truck, or another motor vehicle is a vehicle, never equipment."


def rows(*items):
    """The posted item fields of these rows, each in its own position."""
    filled = [{**BLANK, "position": str(i), **item} for i, item in enumerate(items, start=1)]
    return {name: [row[name] for row in filled] for name in (*BLANK, "position")}


CASE = {"item_name": "Case"}
CANISTERS = {
    "item_name": "Canisters",
    "kind": "count",
    "expected_count": "2",
    "unit": "canisters",
}


class WordTests(SimpleTestCase):
    def test_what_an_item_records(self):
        def what(**item):
            return pages.item_words({"name": "x", "instructions": "", **item})["what"]

        def measured(low, high):
            return what(
                kind="measurement",
                measurement_unit="litres",
                measurement_min=low,
                measurement_max=high,
            )

        self.assertEqual(what(kind="condition"), "Passed or Failed")
        self.assertEqual(what(kind="expiration_date"), "Expiration date")
        self.assertEqual(
            what(kind="count", expected_count=6, count_unit="life jackets"),
            "Count, 6 life jackets expected",
        )
        self.assertEqual(measured(None, None), "Measurement in litres")
        self.assertEqual(measured("20.000", None), "Measurement in litres, at least 20")
        self.assertEqual(measured(None, "0.500"), "Measurement in litres, at most 0.5")
        self.assertEqual(
            measured("20", "100"), "Measurement in litres, at least 20 and at most 100"
        )


class PageCase(TemplateCase):
    def request(self, view, *args, user=None, method="get", **data):
        request = getattr(RequestFactory(), method)(SETUP, data)
        request.cya_user = user or self.admin
        # As the middleware does for the agency: a test before this one may have left another zone.
        with timezone.override(ZoneInfo(self.org.station_zone)):
            return view(request, *args)

    def post(self, view, *args, user=None, **data):
        data.setdefault("operation_id", str(uuid4()))
        return self.request(view, *args, user=user, method="post", **data)

    def new(self, *items, **values):
        data = {"stage": "save", "revision": "0", "name": "Portable suction unit", **NO_SCHEDULE}
        return self.post(pages.template_new, **{**data, **rows(*items), **values})

    def change(self, template, *items, **values):
        data = {"stage": "save", "revision": str(template.revision), "name": template.name}
        return self.post(
            pages.template,
            template.template_key,
            **{**data, **NO_SCHEDULE, **rows(*items), **values},
        )

    def newest(self):
        return EquipmentCheckTemplate.objects.latest("recorded_at", "revision")

    def without_view(self):
        """Someone who may manage checks and has no view of the module (MAZ-1)."""
        groups = frozenset({"check_equipment", "manage_checks"})
        self.enterContext(patch("cya.maintenance.check_policy.user_groups", return_value=groups))


class TemplatePageTests(PageCase):
    def test_a_template_is_added_and_shown(self):
        self.assertContains(self.request(pages.template_list), "No checklist templates yet.")
        saved = self.new(CANISTERS, CASE, {}, **MONTHLY)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(saved.url, f"{SETUP}?result=saved")
        listed = self.request(pages.template_list, result="saved")
        self.assertContains(listed, "Template saved.")
        self.assertContains(listed, "Portable suction unit")
        self.assertContains(
            listed, "Every month at 08:00, on time from 3 days before to 3 days after."
        )
        template = self.newest()
        self.assertEqual([item["name"] for item in template.items], ["Canisters", "Case"])
        shown = self.request(pages.template, template.template_key)
        self.assertContains(shown, 'value="Canisters"')
        self.assertContains(shown, '<option value="months" selected>')
        self.assertContains(shown, 'name="due_time" value="08:00"')
        self.assertContains(shown, "Count, 2 canisters expected")
        self.assertContains(shown, "Version 1,")
        self.assertNotContains(shown, 'name="first_date"')
        self.assertEqual(shown.content.decode().count("<h1"), 1)

    def test_the_order_is_the_position_that_was_entered(self):
        self.new({**CASE, "position": "2"}, {**CANISTERS, "position": "1"})
        self.assertEqual([item["name"] for item in self.newest().items], ["Canisters", "Case"])

    def test_more_rows_keep_what_was_typed_and_save_nothing(self):
        page = self.new(CASE, CANISTERS, stage="more", name="Half", repeat="days", every="9")
        self.assertContains(page, 'value="Half"')
        self.assertContains(page, 'value="Canisters"')
        self.assertContains(page, '<option value="days" selected>')
        self.assertContains(page, 'name="item_name"', count=2 + pages.BLANK_ROWS)
        self.assertEqual(EquipmentCheckTemplate.objects.count(), 0)
        self.new(CASE)
        page = self.change(self.newest(), CASE, stage="more", revision="7")
        self.assertContains(page, 'name="revision" value="7"')
        self.assertEqual(EquipmentCheckTemplate.objects.count(), 1)

    def test_a_change_removes_a_row_and_the_schedule(self):
        self.new(CANISTERS, CASE, **MONTHLY)
        template = self.newest()
        shown = self.request(pages.template, template.template_key).content.decode()
        self.assertEqual(
            re.findall(r'name="remove_item" value="([^"]*)"', shown), ["row-1", "row-2"]
        )
        kept = [{**CANISTERS, "draft_item_id": "row-1"}, {**CASE, "draft_item_id": "row-2"}]
        changed = self.change(template, *kept, remove_item="row-1", **{**MONTHLY, "repeat": ""})
        self.assertEqual(changed.status_code, 302)
        latest = self.newest()
        self.assertEqual([item["name"] for item in latest.items], ["Case"])
        self.assertEqual((latest.revision, latest.schedule), (2, None))
        shown = self.request(pages.template, template.template_key)
        self.assertContains(shown, "Version 2,")
        self.assertContains(shown, "Version 1,")

    def test_schedule_fields_without_a_repetition_are_not_dropped_silently(self):
        page = self.new(CASE, **{**MONTHLY, "repeat": ""})
        self.assertContains(page, "Choose how the check repeats.", status_code=400)
        self.assertContains(page, 'name="due_time" value="08:00"', status_code=400)

    def test_a_wrong_value_is_placed_and_what_was_typed_stays(self):
        for text, items, values in (
            ("Enter a name of at most 200 characters.", [CASE], {"name": " "}),
            ("A template needs at least one item.", [{}], {}),
            (
                "the expected count must be a whole number",
                [{**CANISTERS, "expected_count": "x"}],
                {},
            ),
            ("Item positions must be unique", [CASE, {**CANISTERS, "position": "1"}], {}),
            ("Enter a whole number from 1", [CASE], {**MONTHLY, "every": "0"}),
            ("Enter the time of day", [CASE], {**MONTHLY, "due_time": "8"}),
            ("would reach the time before", [CASE], {**MONTHLY, "grace_amount": "900"}),
        ):
            with self.subTest(text):
                page = self.new(*items, **values)
                self.assertContains(page, text, status_code=400)
                self.assertContains(page, "Nothing was changed.", status_code=400)
                for item in items:
                    if item:
                        self.assertContains(page, f'value="{item["item_name"]}"', status_code=400)
        self.assertEqual(EquipmentCheckTemplate.objects.count(), 0)

    def test_a_wrong_count_or_position_is_marked_in_its_own_row(self):
        wrong = 'aria-invalid="true" aria-describedby="form-error"'
        for name, field in (("expected_count", "count"), ("position", "position")):
            with self.subTest(name):
                page = self.new(CASE, {**CANISTERS, name: "x"})
                self.assertContains(page, wrong, count=1, status_code=400)
                marked = re.search(
                    rf'<input id="item-{field}-(\d)"[^>]*aria-invalid', self.html(page)
                )
                self.assertEqual(marked[1], "2")

    @staticmethod
    def html(page):
        return page.content.decode()

    def test_a_form_that_is_not_this_pages_is_refused(self):
        """AC-74(6): a section or a kit in a direct request saves nothing."""
        for values in (
            {"section": "Bag"},
            {"kit": "Airway"},
            {"first_date": "2027-01-01"},
            {"revision": "x"},
            {"operation_id": "1"},
            {"item_id": str(uuid4())},
        ):
            with self.subTest(**values):
                self.assertEqual(self.new(CASE, **values).status_code, 400)
        self.assertEqual(EquipmentCheckTemplate.objects.count(), 0)

    def test_a_refused_form_keeps_its_own_revision(self):
        self.new(CASE)
        template = self.newest()
        self.change(template, CASE, name="Changed by someone else")
        for _again in range(2):
            page = self.change(template, CANISTERS)
            self.assertContains(page, "Someone else changed this template.", status_code=409)
            self.assertContains(page, "Load the page again", status_code=409)
            self.assertContains(page, 'name="revision" value="1"', status_code=409)
            self.assertContains(page, 'value="Canisters"', status_code=409)
        self.assertEqual(self.newest().revision, 2)

    def test_out_of_use_and_back(self):
        self.new(CASE)
        template = self.newest()
        key = template.template_key
        used = {"stage": "active", "revision": "1"}
        for values in ({"active": "x"}, {}, {"active": "0", "revision": ""}):
            with self.subTest(**values):
                page = self.post(pages.template, key, **{**used, **values})
                self.assertEqual(page.status_code, 400)
                self.assertContains(page, 'value="Case"', status_code=400)
        self.assertEqual(self.post(pages.template, key, **used, active="0").status_code, 302)
        self.assertContains(self.request(pages.template, key), "out of use and cannot be applied")
        self.assertNotContains(self.request(pages.template_list), "Apply to assets")
        refused = self.request(pages.template_apply, key)
        self.assertContains(refused, "out of use, so it cannot be applied", status_code=409)
        self.assertContains(refused, 'value="Case"', status_code=409)
        back = self.post(pages.template, key, stage="active", revision="2", active="1")
        self.assertEqual(back.status_code, 302)
        self.assertContains(self.request(pages.template_list), "Apply to assets")


class ApplyPageTests(PageCase):
    def setUp(self):
        super().setUp()
        self.new(CANISTERS, CASE, **MONTHLY)
        self.template_row = self.newest()
        self.first, self.second = self.pumps()

    def send(self, stage, assets=(), user=None, **values):
        data = {"stage": stage, "asset": list(assets), "first_date": "2027-01-31", **values}
        if stage == "preview":
            data["operation_id"] = ()
        return self.post(pages.template_apply, self.template_row.template_key, user=user, **data)

    def confirm(self, assets, **values):
        return self.send("apply", assets, **{"revision": "1", **values})

    def hidden(self, page, name):
        return re.findall(rf'type="hidden" name="{name}" value="([^"]*)"', page.content.decode())

    def test_choose_preview_and_start(self):
        chosen = self.request(pages.template_apply, self.template_row.template_key)
        self.assertContains(chosen, VEHICLE_NOTE)
        self.assertContains(chosen, f'name="asset" value="{self.first}"')
        self.assertNotContains(chosen, f'name="asset" value="{self.asset_id}"')
        self.assertContains(chosen, "Cardiac monitor 3: it already has a checklist")

        self.retire(self.second)
        preview = self.send("preview", [self.first, self.second, self.asset_id])
        self.assertContains(preview, VEHICLE_NOTE)
        self.assertContains(preview, "Suction pump 1: it is retired or written off")
        self.assertContains(preview, "Cardiac monitor 3: it already has a checklist")
        self.assertContains(preview, "Count, 2 canisters expected")
        self.assertContains(preview, "Every month at 08:00, first date 2027-01-31")
        self.assertContains(preview, "Start 1 checklist<")
        self.assertFalse(EquipmentChecklistOpen.objects.filter(asset_id=self.first).exists())

        started = self.confirm(
            self.hidden(preview, "asset"),
            skipped=self.hidden(preview, "skipped"),
            first_date=self.hidden(preview, "first_date"),
        )
        self.assertEqual(started.status_code, 302)
        self.assertTrue(started.url.endswith(f"{self.template_row.template_key}/?result=applied"))
        self.assertTrue(EquipmentChecklistOpen.objects.filter(asset_id=self.first).exists())
        self.assertFalse(EquipmentChecklistOpen.objects.filter(asset_id=self.second).exists())
        done = self.request(pages.template, self.template_row.template_key, result="applied")
        self.assertContains(done, "Each of the chosen assets now has its own checklist")

    def test_a_change_after_the_preview_starts_none_and_keeps_the_choice(self):
        self.publish(self.second)
        page = self.confirm([self.first, self.second])
        self.assertContains(page, "One of the assets changed after the preview", status_code=409)
        self.assertContains(page, f'value="{self.first}" checked', status_code=409)
        self.assertContains(page, 'name="first_date" value="2027-01-31"', status_code=409)
        self.assertContains(page, "Suction pump 1: it already has a checklist", status_code=409)
        self.assertFalse(EquipmentChecklistOpen.objects.filter(asset_id=self.first).exists())

    def test_a_chosen_asset_that_was_retired_after_the_preview_is_named(self):
        (third,) = self.pumps(1)
        self.retire(third)
        preview = self.send("preview", [self.first, self.second, third])
        skipped = self.hidden(preview, "skipped")
        self.retire(self.second)
        page = self.confirm([self.first, self.second], skipped=skipped)
        self.assertContains(page, "One of the assets changed after the preview", status_code=409)
        # The one that was retired meanwhile, and the one that the preview had left out.
        self.assertContains(page, ": it is retired or written off", count=2, status_code=409)
        self.assertContains(page, "Suction pump 1: it is retired", status_code=409)
        self.assertContains(page, f'value="{self.first}" checked', status_code=409)
        self.assertNotContains(page, f'value="{self.second}"', status_code=409)
        self.assertEqual(EquipmentChecklistOpen.objects.count(), 1)

    def test_with_nothing_to_start_there_is_no_button(self):
        preview = self.send("preview", [self.asset_id])
        self.assertContains(preview, "None of the chosen assets can start a checklist.")
        self.assertNotContains(preview, 'value="apply"')

    def test_what_the_choice_can_be_wrong_about(self):
        both = [self.first, self.second]
        for text, stage, assets, values in (
            ("Choose from 1 to 100 assets.", "preview", [], {}),
            ("Choose from 1 to 100 assets.", "apply", [], {"revision": "1"}),
            ("Enter a first date", "preview", both, {"first_date": ""}),
            ("Enter a first date", "preview", both, {"first_date": "1800-01-01"}),
            ("The form was not valid.", "preview", ["x"], {}),
            ("The form was not valid.", "preview", [self.first, self.first], {}),
            ("The form was not valid.", "preview", both, {"section": "Bag"}),
            ("The form was not valid.", "other", both, {}),
            ("The form was not valid.", "apply", both, {"revision": "x"}),
            ("That asset was not found.", "preview", [str(uuid4())], {}),
        ):
            with self.subTest(text, stage=stage, **values):
                page = self.send(stage, assets, **values)
                self.assertContains(page, text, status_code=400)
        self.assertEqual(EquipmentChecklistOpen.objects.count(), 1)

    def test_an_overlap_from_the_chosen_first_date_is_placed_there(self):
        close = {"every": "3", "window_amount": "45", "window_unit": "days"}
        close |= {"grace_amount": "44", "grace_unit": "days"}
        self.new(CASE, **{**MONTHLY, **close})
        self.template_row = self.newest()
        for stage, values in (("preview", {}), ("apply", {"revision": "1"})):
            with self.subTest(stage):
                page = self.send(stage, [self.first], first_date="2027-02-01", **values)
                self.assertContains(page, "Counted from this first date", status_code=400)
                self.assertContains(
                    page, 'required aria-invalid="true" aria-describedby', status_code=400
                )
        self.assertEqual(
            self.send("preview", [self.first], first_date="2027-01-01").status_code, 200
        )

    def test_a_template_changed_after_the_preview_is_not_applied(self):
        self.change(self.template_row, CASE)
        page = self.confirm([self.first])
        self.assertContains(page, "Someone else changed this template.", status_code=409)
        self.assertEqual(EquipmentChecklistOpen.objects.count(), 1)
        self.template_row = self.newest()
        self.assertNotContains(self.send("preview", [self.first]), 'name="first_date"')
        self.assertEqual(self.confirm([self.first], revision="2").status_code, 302)
        self.assertFalse(EquipmentCheckSchedule.objects.exists())


class CopyPageTests(PageCase):
    def setUp(self):
        super().setUp()
        self.set()
        (self.pump,) = self.pumps(1)

    def page(self, asset_id=None, **query):
        return self.request(pages.checklist_copy, asset_id or self.pump, **query)

    def references(self, page):
        return {
            name: re.search(rf'name="{name}" value="([^"]*)"', page.content.decode())[1]
            for name in ("source", "source_version_id", "schedule_id")
        }

    def send(self, references, **values):
        return self.post(pages.checklist_copy, self.pump, **{**references, **values})

    def test_choose_look_and_copy_with_the_schedule(self):
        self.assertContains(self.page(), "Cardiac monitor 3</option>")
        shown = self.page(source=self.asset_id)
        self.assertContains(shown, VEHICLE_NOTE)
        self.assertContains(shown, "Power: Passed or Failed")
        self.assertContains(shown, "Every day at 07:00")
        copied = self.send(self.references(shown), keep_schedule="1", first_date="2027-02-01")
        self.assertEqual(copied.status_code, 302)
        self.assertTrue(copied.url.endswith(f"/{self.pump}/checklist/?result=copied"))
        draft = self.request(checklist_pages.checklist_settings, self.pump, result="copied")
        self.assertContains(draft, "Draft started from the other asset")
        self.assertContains(draft, "Every day at 07:00, first date 2027-02-01")
        self.assertContains(draft, 'name="leave_out_schedule" value="1">')
        self.assertNotContains(draft, "Copy from another asset")

    def test_the_draft_page_leaves_the_schedule_out(self):
        self.send(
            self.references(self.page(source=self.asset_id)),
            keep_schedule="1",
            first_date="2027-02-01",
        )
        draft = EquipmentChecklistDraft.objects.get(asset_id=self.pump)
        form = {
            "checklist_id": "",
            "source_version_id": "",
            "expected_draft_id": str(draft.pk),
            "leave_out_schedule": "1",
            **rows({**CASE, "draft_item_id": str(uuid4())}),
        }
        refused = self.post(
            checklist_pages.save_draft, self.pump, **{**form, "expected_revision": "9"}
        )
        self.assertContains(refused, 'name="leave_out_schedule" value="1" checked', status_code=409)
        saved = self.post(
            checklist_pages.save_draft, self.pump, **{**form, "expected_revision": "1"}
        )
        self.assertEqual(saved.status_code, 302)
        page = self.request(checklist_pages.checklist_settings, self.pump)
        self.assertNotContains(page, "leave_out_schedule")

    def test_without_keeping_it_the_schedule_is_left_out(self):
        self.send(self.references(self.page(source=self.asset_id)), first_date="")
        self.assertIsNone(EquipmentChecklistDraft.objects.get(asset_id=self.pump).schedule)

    def test_what_can_be_wrong(self):
        references = self.references(self.page(source=self.asset_id))
        for text, values in (
            ("Enter a first date", {"keep_schedule": "1", "first_date": ""}),
            ("Tick to keep the schedule", {"first_date": "2027-02-01"}),
            ("The form was not valid.", {"section": "Bag"}),
            ("checklist reference is invalid", {"source_version_id": "x"}),
            (
                "checklist reference is invalid",
                {"keep_schedule": "1", "first_date": "2027-02-01", "schedule_id": ""},
            ),
        ):
            with self.subTest(text):
                self.assertContains(self.send(references, **values), text, status_code=400)
        self.set(revision=1, due_time=time(9))
        for _again in range(2):
            page = self.send(references, keep_schedule="1", first_date="2027-02-01")
            self.assertContains(page, "changed after this page was opened", status_code=409)
            self.assertEqual(self.references(page), references)
            self.assertContains(page, 'name="keep_schedule" value="1" checked', status_code=409)
        self.assertFalse(EquipmentChecklistDraft.objects.exists())

    def test_an_overlap_from_the_new_first_date_is_placed_there(self):
        self.set(
            revision=1,
            repeat="months",
            every=3,
            window_seconds=45 * DAY,
            grace_seconds=44 * DAY,
        )
        references = self.references(self.page(source=self.asset_id))
        page = self.send(references, keep_schedule="1", first_date="2027-02-01")
        self.assertContains(page, "Counted from this first date", status_code=400)
        self.assertContains(page, 'name="first_date" value="2027-02-01"', status_code=400)
        saved = self.send(references, keep_schedule="1", first_date="2027-01-01")
        self.assertEqual(saved.status_code, 302)

    def test_an_asset_that_cannot_start_one_says_so(self):
        self.assertContains(self.page(self.asset_id), "already has a checklist or a draft")
        self.assertContains(self.page(source=str(uuid4())), "has no checklist in use")
        self.retire(self.pump)
        page = self.page(source=self.asset_id)
        self.assertContains(page, "is retired or written off")
        self.assertNotContains(page, "Copy to a draft")

    def test_a_retired_source_is_named_as_one(self):
        self.retire(self.asset_id)
        self.assertContains(self.page(), "Cardiac monitor 3 (retired)</option>")
        self.run_as(
            self.admin,
            checklist_commands.end_checklist,
            asset_id=self.asset_id,
            checklist_id=self.checklist_id,
            reason="Replaced",
        )
        self.assertContains(self.page(), "No other asset has a checklist to copy.")


class AccessTests(PageCase):
    def views(self):
        """Every view of these pages, with a template and an asset that exist."""
        key = self.template(schedule=None).template_key
        return (
            (pages.template_list,),
            (pages.template_new,),
            (pages.template, key),
            (pages.template_apply, key),
            (pages.checklist_copy, self.pumps(1)[0]),
        )

    def test_closed_the_pages_do_not_exist(self):
        views = self.views()
        with open_equipment_checks(False):
            for view, *args in views:
                for method in ("get", "post"):
                    with self.subTest(view.__name__, method=method), self.assertRaises(Http404):
                        self.request(view, *args, method=method)

    def test_only_manage_checks_opens_them(self):
        posted = [view for view in self.views() if view[0] is not pages.template_list]
        for view, *args in self.views():
            with self.subTest(view.__name__):
                page = self.request(view, *args, user=self.crew)
                self.assertEqual(page.status_code, 403)
        for view, *args in posted:
            with self.subTest(view.__name__, method="post"):
                self.assertEqual(self.post(view, *args, user=self.crew).status_code, 403)
        denied = AuditEvent.objects.filter(organization=self.org, outcome="DENIED")
        self.assertEqual(denied.count(), 9)

    def test_what_does_not_exist_here_is_not_found(self):
        for view in (pages.template, pages.template_apply, pages.checklist_copy):
            with self.subTest(view.__name__), self.assertRaises(Http404):
                self.request(view, uuid4())

    def test_nothing_of_another_agency_is_shown(self):
        org, user = other_agency()
        self.enterContext(test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(org.pk)))
        bootstrap_maintenance_access(str(org.pk), EQUIPMENT_MAINTENANCE)
        views = self.views()
        for view, *args in views[2:]:
            for method in ("get", "post"):
                with self.subTest(view.__name__, method=method), self.assertRaises(Http404):
                    self.request(view, *args, user=user, method=method)
        self.assertContains(
            self.request(pages.template_list, user=user), "No checklist templates yet."
        )
        theirs = self.new_asset("THEIRS", "Their pump", user=user)
        page = self.request(pages.checklist_copy, theirs, user=user, source=self.asset_id)
        self.assertContains(page, "No other asset has a checklist to copy.")
        self.assertNotContains(page, "Cardiac monitor 3")

    def test_the_menu_and_the_checklist_lead_to_them(self):
        (pump,) = self.pumps(1)
        self.assertContains(self.request(pages.template_list), f'href="{SETUP}"')
        page = self.request(checklist_pages.checklist_settings, pump)
        self.assertContains(page, f'href="{SETUP}"')
        self.assertContains(page, f"/{pump}/checklist/copy/")
        self.assertNotContains(
            self.request(checklist_pages.checklist_settings, self.asset_id), "/checklist/copy/"
        )

    def test_without_view_no_page_that_is_refused_is_offered(self):
        views = self.views()
        self.without_view()
        allowed = re.compile(
            r"/equipment-maintenance/((assets|problems|check-reports)/$|setup/checklist-templates/"
            r"|assets/[^/]+/checklist/)"
        )
        for view, *args in (*views, (checklist_pages.checklist_settings, self.pumps(1)[0])):
            with self.subTest(view.__name__):
                page = self.request(view, *args, user=self.crew)
                self.assertEqual(page.status_code, 200)
                links = re.findall(r'href="(/equipment-maintenance/[^"]*)"', page.content.decode())
                # Their menu: these entries, and none of the module's other pages (MAZ-6, EQC-16).
                for entry in (
                    SETUP,
                    "/equipment-maintenance/assets/",
                    "/equipment-maintenance/problems/",
                    "/equipment-maintenance/check-reports/",
                ):
                    self.assertIn(entry, links)
                self.assertEqual([link for link in links if not allowed.match(link)], [])

    def test_an_unavailable_database_changes_nothing_it_cannot_confirm(self):
        with patch.object(check_templates, "save_template", side_effect=OperationalError):
            page = self.new(CASE)
        self.assertContains(page, "The change could not be confirmed.", status_code=503)
        self.assertContains(page, 'value="Case"', status_code=503)
