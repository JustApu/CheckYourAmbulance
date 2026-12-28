"""The Equipment maintenance pages for rules, work and files (SPEC 19.0.0 §11, issue #812)."""

from unittest import mock
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse

from cya.equipment_maintenance.registry import PAGES
from cya.maintenance import assets, work
from cya.maintenance.models import (
    MaintenanceFile,
    MaintenanceRuleVersion,
    MaintenanceWorkDraft,
    MaintenanceWorkVersion,
)
from cya.maintenance.subjects import ASSET_SCOPE
from cya.maintenance.tests.test_asset_commands import AssetCase
from cya.maintenance.tests.test_work_pages import WorkPageCase
from cya.routing.modules import VEHICLE_MAINTENANCE
from cya.testing.role_http import real_collaborator_settings

HOME = "/equipment-maintenance/"
RULE = {
    "name": "Yearly calibration",
    "time_amount": "1",
    "time_unit": "years",
    "start_on": "2025-01-05",
}
WORK = {
    "kind": "PREVENTIVE",
    "performed_at": "2026-01-10T07:30",
    "description": "Calibrated <b>and</b> tested",
    "performed_by": "Synthetic biomedical shop",
    "do": "post",
}
VEHICLE_WORDS = (
    "Odometer",
    "Engine hours",
    "Readings",
    "vehicle's",
    "this vehicle",
    "Open problem",
)


class AssetPageCase(AssetCase, WorkPageCase):
    """The technician holds view, record work and manage rules of Equipment maintenance only."""

    def setUp(self):
        super().setUp()
        self.client = self.harness.sign_in("technician")[0]

    def url(self, page, *args, module="equipment"):
        return reverse(f"{module}-maintenance-{page}", args=args)

    def asset_rules(self):
        return MaintenanceRuleVersion.objects.filter(rule__asset_id__isnull=False)

    def recorded(self, **values):
        """One work record made on its page."""
        answer = self.post(self.url("work-new", self.asset), {**WORK, **values})
        work_id = MaintenanceWorkVersion.objects.order_by("-recorded_at").first().work_id
        self.assertRedirects(answer, f"{self.url('work', work_id)}?saved=1")
        return str(work_id)


@override_settings(**real_collaborator_settings())
class AssetPageTests(AssetPageCase):
    def assert_about_equipment(self, page, status=200):
        for words in VEHICLE_WORDS:
            self.assertNotContains(page, words, status_code=status)
        self.assertNotContains(page, "/vehicle-maintenance/", status_code=status)

    def test_a_rule_is_added_read_changed_and_ended(self):
        new = self.url("rule-new", self.asset)
        self.assert_about_equipment(self.client.get(new))
        answer = self.post(new, RULE)
        version = MaintenanceRuleVersion.objects.get(rule__asset_id=self.asset)
        page = self.url("rule", version.rule_id)
        self.assertRedirects(answer, f"{page}?saved=1")
        subject = self.url("asset", self.asset)
        for url in (page, subject, HOME):
            with self.subTest(url=url):
                shown = self.client.get(url)
                self.assertContains(shown, "Yearly calibration")
                self.assertContains(shown, "Overdue")
                self.assertContains(shown, "SYN-1 — Synthetic monitor SYN-1")
                self.assert_about_equipment(shown)
        change = self.url("rule-change", version.rule_id)
        self.assertRedirects(self.post(change, {**RULE, "time_amount": "2"}), f"{page}?saved=1")
        self.assertRedirects(self.post(page, {"reason": "Sold"}), f"{page}?saved=1")
        self.assertContains(self.client.get(page), "Ended: Sold")
        self.assertNotContains(self.client.get(HOME), page)

    def test_a_usage_interval_sent_anyway_is_refused(self):
        sent = {**RULE, "distance_amount": "5000", "distance_unit": "mi"}
        page = self.post(self.url("rule-new", self.asset), sent)
        self.assertContains(page, "a time interval only", status_code=400)
        self.assertFalse(self.asset_rules().exists())

    def test_a_template_is_applied_to_the_chosen_assets_in_use(self):
        retired = self.new_asset("SYN-3")
        self.do(
            assets.retire_equipment_asset,
            actor=self.admin,
            asset_id=retired,
            revision=1,
            reason="Synthetic",
        )
        apply = self.url("apply", self.equipment_template())
        self.assertContains(self.client.get(self.url("setup")), apply)
        page = self.client.get(apply)
        self.assertContains(page, "SYN-2 — Synthetic monitor SYN-2")
        self.assertNotContains(page, "SYN-3")
        self.assertContains(
            self.client.get(f"{apply}?choose=1"), "Choose at least one asset.", status_code=400
        )
        both = [self.asset, self.other_asset]
        query = "&".join(f"asset={asset_id}" for asset_id in both)
        page = self.client.get(f"{apply}?{query}")
        self.assert_about_equipment(page)
        starts = {f"start_on-{asset_id}": "2025-01-05" for asset_id in both}
        gone = self.post(f"{apply}?{query}", {"asset": [self.asset, retired], **starts})
        self.assertContains(gone, "Choose the assets again.", status_code=409)
        self.assertFalse(self.asset_rules().exists())
        answer = self.post(f"{apply}?{query}", {"asset": both, **starts})
        self.assertRedirects(answer, f"{HOME}?saved=1")
        self.assertEqual(
            set(self.asset_rules().values_list("rule__asset_id", flat=True)), set(both)
        )

    def test_what_is_due_is_filtered_by_asset_state_rule_and_place(self):
        first, second = self.asset_rule(), self.asset_rule(self.other_asset)
        self.do(
            assets.move_equipment_asset,
            actor=self.admin,
            asset_id=self.asset,
            revision=1,
            place_kind="NAMED",
            place_name="Synthetic bay 4",
        )
        first, second = self.url("rule", first), self.url("rule", second)
        page = self.client.get(HOME)
        self.assertContains(page, "Synthetic bay 4")
        for query, shown, hidden in (
            ({"asset": self.other_asset}, second, first),
            ({"place": "Synthetic bay 4"}, first, second),
            ({"place": "Not recorded"}, second, first),
        ):
            with self.subTest(query=query):
                page = self.client.get(HOME, query)
                self.assertContains(page, shown)
                self.assertNotContains(page, hidden)
        for query in ({"state": "unknown"}, {"rule": "Another"}, {"place": "Elsewhere"}):
            with self.subTest(query=query):
                self.assertContains(self.client.get(HOME, query), "No rule matches")
        self.assertNotContains(self.client.get("/vehicle-maintenance/"), first, status_code=403)

    def test_a_retired_asset_is_not_listed_as_due(self):
        rule = self.url("rule", self.asset_rule())
        self.assertContains(self.client.get(HOME), rule)
        self.do(
            assets.retire_equipment_asset,
            actor=self.admin,
            asset_id=self.asset,
            revision=1,
            reason="Synthetic",
        )
        self.assertNotContains(self.client.get(HOME), rule)
        self.assertContains(self.client.get(rule), "The asset is retired")
        self.assertContains(self.client.get(self.url("asset", self.asset)), "asset is retired")

    def test_work_is_recorded_corrected_and_voided(self):
        rule_id = self.asset_rule()
        new = self.url("work-new", self.asset)
        self.assert_about_equipment(self.client.get(f"{new}?rule={rule_id}"))
        work_id = self.recorded(rules=[rule_id])
        url = self.url("work", work_id)
        page = self.client.get(url)
        self.assertContains(page, "Calibrated &lt;b&gt;and&lt;/b&gt; tested")
        self.assertContains(page, self.url("rule", rule_id))
        self.assert_about_equipment(page)
        listed = self.client.get(self.url("work-list"), {"asset": self.asset})
        self.assertContains(listed, url)
        self.assertNotContains(
            self.client.get(self.url("work-list"), {"asset": self.other_asset}), url
        )
        correct = self.url("work-correct", work_id)
        self.assert_about_equipment(self.client.get(correct))
        fixed = {**WORK, "description": "Calibrated", "reason": "Typed twice"}
        del fixed["do"]
        self.assertRedirects(self.post(correct, fixed), f"{url}?saved=1")
        self.assertRedirects(
            self.post(url, {"do": "void", "reason": "Another asset"}), f"{url}?saved=1"
        )
        self.assertContains(self.client.get(url), "Voided: Another asset")

    def test_a_reading_or_problem_sent_anyway_is_refused(self):
        page = self.post(self.url("work-new", self.asset), {**WORK, "hours": "12"})
        self.assertEqual(page.status_code, 400)
        self.assertFalse(MaintenanceWorkVersion.objects.exists())
        url = self.url("work", self.recorded())
        data = {"do": "link", "problem": str(self.problem())}
        page = self.post(url, {**data, "operation_id": str(uuid4())})
        self.assertEqual(page.status_code, 400)

    def test_a_draft_is_saved_and_posted(self):
        self.post(self.url("work-new", self.asset), {**WORK, "do": "draft"})
        url = self.url("draft", MaintenanceWorkDraft.objects.get().pk)
        self.assertContains(self.client.get(self.url("work-list")), url)
        self.assert_about_equipment(self.client.get(url))
        self.post(url, WORK)
        self.assertEqual(MaintenanceWorkVersion.objects.get().work.asset_id, self.asset)
        self.assertContains(self.client.get(url), "This draft was posted")

    def test_a_file_is_added_opened_and_removed(self):
        work_id = self.recorded()
        url = self.url("work", work_id)
        form = {
            "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
            "operation_id": str(uuid4()),
            "invoice": "0",
        }
        stored = self.uploaded()
        del stored["invoice"]

        def add(request, organization_id, run):
            error, status, _result = run(**stored)
            return error, status

        with mock.patch("cya.maintenance.file_pages.add_upload", add):
            answer = self.client.post(self.url("work-files", work_id), form)
        self.assertRedirects(answer, f"{url}?saved=1")
        file_id = MaintenanceFile.objects.get().pk
        opened = self.url("file", file_id)
        self.assertContains(self.client.get(url), opened)
        self.assertEqual(self.client.get(opened).status_code, 200)
        change = {**form, "operation_id": str(uuid4()), "do": "remove", "reason": "Wrong asset"}
        answer = self.client.post(self.url("file-change", file_id), change)
        self.assertRedirects(answer, f"{url}?saved=1")
        self.assertEqual(self.client.get(opened).status_code, 410)


@override_settings(**real_collaborator_settings())
class ModuleBoundaryTests(AssetPageCase):
    """AC-58(3): each module's pages know their own records only, whoever asks."""

    def records(self):
        """{module: the arguments of each page that names a record}."""
        rule, work_id = self.asset_rule(), self.asset_work()
        draft = self.tech(work.save_draft, asset_id=self.asset, text=self.asset_text())
        file_id = self.attach(actor=self.technician, scope=ASSET_SCOPE, work_id=work_id)
        own = self.do(work.post_work, vehicle_id=str(self.medic1.pk), text=self.asset_text())
        found = {
            "equipment": (self.asset, rule, work_id, draft["draft_id"], file_id),
            "vehicle": (
                str(self.medic1.pk),
                self.oil,
                own["work_id"],
                self.drafted(),
                self.attach(work_id=own["work_id"]),
            ),
        }
        return {
            module: {
                "asset" if module == "equipment" else "vehicle": subject,
                "rule-new": subject,
                "work-new": subject,
                "rule": rule_id,
                "rule-change": rule_id,
                "work": made,
                "work-correct": made,
                "draft": draft_id,
                "file": file_id,
            }
            for module, (subject, rule_id, made, draft_id, file_id) in found.items()
        }

    def test_the_other_modules_record_is_not_found_with_every_permission(self):
        records = self.records()
        admin = self.harness.sign_in("admin")[0]
        twin = {"asset": "vehicle", "vehicle": "asset"}
        for module, other in (("equipment", "vehicle"), ("vehicle", "equipment")):
            for page, record in records[module].items():
                with self.subTest(module=module, page=page):
                    own = self.url(page, record, module=module)
                    self.assertEqual(admin.get(own).status_code, 200)
                    url = self.url(twin.get(page, page), record, module=other)
                    self.assertEqual(admin.get(url).status_code, 404)
            for page, name in (("work-files", "work"), ("draft-files", "draft")):
                with self.subTest(module=module, page=page):
                    data = {"operation_id": str(uuid4()), "invoice": "0"}
                    data["csrfmiddlewaretoken"] = admin.cookies["csrftoken"].value
                    url = self.url(page, records[module][name], module=other)
                    self.assertEqual(admin.post(url, data).status_code, 404)
        self.assertNotContains(admin.get(HOME), "/vehicle-maintenance/rules/")
        self.assertNotContains(admin.get("/vehicle-maintenance/"), "/equipment-maintenance/rules/")

    def test_one_modules_permission_opens_nothing_of_the_other(self):
        records = self.records()
        officer = self.harness.sign_in("officer")[0]
        for module, client in (("equipment", officer), ("vehicle", self.client)):
            for page, record in records[module].items():
                with self.subTest(module=module, page=page):
                    url = self.url(page, record, module=module)
                    self.assertEqual(client.get(url).status_code, 403)

    def test_without_the_module_every_page_is_absent(self):
        records = self.records()["equipment"]
        self.with_modules(VEHICLE_MAINTENANCE)
        for page, record in records.items():
            with self.subTest(page=page):
                self.assertEqual(self.client.get(self.url(page, record)).status_code, 404)
        plain = [name for name in PAGES if name.endswith(("-work-list", "-setup", "maintenance"))]
        self.assertEqual(len(plain), 3)
        for name in plain:
            self.assertEqual(self.client.get(reverse(name)).status_code, 404)

    def test_a_reader_reads_and_changes_nothing(self):
        """MAZ-4: the Supervisor starts with view only."""
        records = self.records()["equipment"]
        reader = self.harness.sign_in("supervisor")[0]
        for page, record in records.items():
            with self.subTest(page=page):
                answer = reader.get(self.url(page, record))
                writes = page in ("rule-new", "rule-change", "work-new", "work-correct")
                self.assertEqual(answer.status_code, 403 if writes else 200)
                if not writes and page != "file":
                    self.assertNotContains(answer, 'name="operation_id"')
        self.assertEqual(MaintenanceWorkVersion.objects.count(), 2)
