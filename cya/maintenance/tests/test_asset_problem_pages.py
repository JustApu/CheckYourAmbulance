"""The pages and photo routes of a problem about an asset (SPEC EQC-11, MAZ-6, MWK-7, #836)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import json
import re
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from cya.deficiencies import closure, commands
from cya.deficiencies.models import (
    CheckSuspension,
    Deficiency,
    DeficiencyEvent,
    DeficiencyPhoto,
    DeficiencyProjection,
)
from cya.equipment_maintenance import checklist_commands
from cya.equipment_maintenance.models import EquipmentChecklistOpen
from cya.maintenance import assets, problems, work
from cya.maintenance.subjects import ASSET_SCOPE
from cya.maintenance.tests.test_asset_problem_commands import (
    CHECK,
    MANAGE,
    AssetProblemCommandCase,
)
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.equipment_checks import open_equipment_checks
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

HIDDEN = r'type="hidden" name="([^"]+)" value="([^"]*)"'
JPEG = b"\xff\xd8\xffsynthetic JPEG\xff\xd9"


def url(page="", *args):
    return reverse(f"equipment-maintenance-problem{page}", args=args)


@override_settings(**real_collaborator_settings())
class ProblemPageCase(RoutingAuditCleanup, AssetProblemCommandCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)
        self.clients = {}

    def as_(self, user):
        if user.pk not in self.clients:
            self.clients[user.pk] = self.harness.sign_in(user.idp_subject)[0]
        return self.clients[user.pk]

    def forms(self, page):
        """The hidden values of each form that changes something, in page order."""
        found = re.findall(r"<form.*?</form>", page.content.decode(), re.S)
        return [dict(re.findall(HIDDEN, form)) for form in found if "operation_id" in form]

    def steps(self, problem_id, actor):
        page = self.as_(actor).get(url("", problem_id))
        self.assertEqual(page.status_code, 200)
        return {form["step"]: form for form in self.forms(page)}

    def step(self, problem_id, step, actor=None, **values):
        actor = actor or self.supervisor
        form = self.steps(problem_id, actor)[step]
        return self.as_(actor).post(url("", problem_id), {**form, **values})

    def saved(self, problem_id, step, actor=None, **values):
        answer = self.step(problem_id, step, actor, **values)
        self.assertRedirects(answer, f"{url('', problem_id)}?saved={step}")

    def modules(self, *modules):
        self.enterContext(test_agency_modules(set(modules), agency_id=str(self.org.pk)))
        self.enterContext(test_agency_modules(set(modules)))


class ReportPageTests(ProblemPageCase):
    def form(self, actor=None, **values):
        page = self.as_(actor or self.crew).get(url("-new"), {"asset": self.monitor[0]})
        (hidden,) = self.forms(page)
        given = self.values()
        del given["asset_id"]
        return {**hidden, **given, "about": "asset", **values}

    def send(self, actor=None, **values):
        return self.as_(actor or self.crew).post(url("-new"), self.form(actor, **values))

    def test_choosing_an_asset_then_reporting_its_item(self):
        page = self.as_(self.crew).get(url("-new"))
        self.assertContains(page, "Synthetic MON-1")
        page = self.as_(self.crew).get(url("-new"), {"asset": self.monitor[0]})
        for words in ("Power", "Leads", "does not record a check or a repair"):
            self.assertContains(page, words)
        answer = self.send(about="item", item_id=self.power, summary="Dead <b>battery</b>")
        problem = Deficiency.all_subjects.get()
        self.assertRedirects(answer, f"{url('', problem.pk)}?saved=report")
        self.assertEqual(str(problem.asset_item_id), self.power)
        self.assertEqual((str(problem.asset_id), problem.reporter), (self.monitor[0], self.crew))
        shown = self.as_(self.crew).get(f"{url('', problem.pk)}?saved=report")
        self.assertContains(shown, "Saved: Problem reported")
        self.assertContains(shown, "Dead &lt;b&gt;battery&lt;/b&gt;")
        self.assertNotContains(shown, "Dead <b>battery")

    def test_the_open_problems_of_the_asset_are_shown_before_a_second_report(self):
        problem_id = self.report(summary="Known fault")
        page = self.as_(self.crew).get(url("-new"), {"asset": self.monitor[0]})
        self.assertContains(page, url("", problem_id))
        page = self.as_(self.crew).get(url("-new"), {"asset": self.pump[0]})
        self.assertNotContains(page, url("", problem_id))

    def test_a_refused_report_keeps_what_was_typed_and_can_be_sent_again(self):
        kept = {"summary": "Kept summary", "item_ids": [self.leads]}
        for change, words in (
            ({"about": ""}, "Choose what the problem is about."),
            ({"about": "item"}, "Choose the item."),
            ({"severity": ""}, "Enter the severity."),
            ({"category_id": str(uuid4())}, "That category is no longer available."),
            ({"description": " "}, "Enter the description."),
        ):
            with self.subTest(change=change):
                sent = self.form(**{**kept, **change})
                answer = self.as_(self.crew).post(url("-new"), sent)
                self.assertContains(answer, words, status_code=answer.status_code)
                self.assertGreaterEqual(answer.status_code, 400)
                self.assertContains(answer, "Kept summary", status_code=answer.status_code)
                self.assertRegex(answer.content.decode(), f'value="{self.leads}" checked')
                (again,) = self.forms(answer)
                self.assertEqual(again["operation_id"], sent["operation_id"])
        self.assertFalse(Deficiency.all_subjects.exists())

    def test_sending_the_form_twice_reports_once(self):
        sent = self.form()
        first = self.as_(self.crew).post(url("-new"), sent)
        second = self.as_(self.crew).post(url("-new"), sent)
        self.assertEqual(first.url, second.url)
        self.assertEqual(Deficiency.all_subjects.count(), 1)
        changed = self.as_(self.crew).post(url("-new"), {**sent, "summary": "Another"})
        self.assertContains(changed, "Reload the page and try again.", status_code=409)
        self.assertEqual(Deficiency.all_subjects.count(), 1)

    def test_a_vehicle_or_another_value_is_not_an_asset(self):
        for asset in (str(self.vehicles[0].pk), str(uuid4()), "x"):
            page = self.as_(self.crew).get(url("-new"), {"asset": asset})
            self.assertEqual(page.status_code, 404)
            sent = {**self.form(), "asset": asset}
            self.assertEqual(self.as_(self.crew).post(url("-new"), sent).status_code, 404)
        # A field that only the vehicle's report has changes nothing here.
        self.send(vehicle_id=str(self.vehicles[0].pk), about_asset="")
        self.assertIsNone(Deficiency.all_subjects.get().vehicle_id)


class ListPageTests(ProblemPageCase):
    def listed(self, actor=None, **query):
        page = self.as_(actor or self.crew).get(url("s"), query)
        self.assertEqual(page.status_code, 200)
        return set(re.findall(r'deficiency-summary-link" href="([^"]+)"', page.content.decode()))

    def test_the_list_holds_the_assets_problems_and_its_filters_work(self):
        mine = self.report(summary="Screen flickers")
        pump = self.report(asset_id=self.pump[0], summary="Will not charge")
        vehicle = self.on_a_vehicle()
        closed = self.report(summary="Old one")
        self.do(closure.close_administrator, closed, self.admin, explanation="Reported twice")
        both = {url("", mine), url("", pump)}
        self.assertEqual(self.listed(), both)
        self.assertEqual(self.listed(asset="pump"), {url("", pump)})
        self.assertEqual(self.listed(asset="no such asset"), set())
        self.assertEqual(self.listed(status="all"), both | {url("", closed)})
        page = self.as_(self.crew).get(url("s"), {"asset": "pump"})
        self.assertContains(page, "Asset name or ID")
        self.assertNotContains(page, "Vehicle name or number")
        self.assertNotContains(page, vehicle)

    def test_the_vehicles_list_holds_no_assets_problem(self):
        self.report(summary="Screen flickers")
        page = self.as_(self.crew).get(reverse("deficiencies"), {"status": "all"})
        self.assertNotContains(page, "Screen flickers")
        self.assertContains(page, "Vehicle name or number")


class StepPageTests(ProblemPageCase):
    def test_the_whole_way_from_a_report_to_a_repair(self):
        problem_id = self.report(item_id=self.power)
        self.saved(problem_id, "assign", assignee_id=str(self.crew.pk))
        self.saved(problem_id, "start-work")
        self.saved(problem_id, "note", self.crew, note="Ordered a battery")
        self.saved(problem_id, "dependency", explanation="Waiting for the part", follow_up_at="")
        revised = "Part is on the way"
        self.saved(problem_id, "dependency-revise", explanation=revised, follow_up_at="")
        self.assertContains(self.as_(self.crew).get(url("", problem_id)), revised)
        self.saved(problem_id, "dependency-exit", return_to="")
        self.saved(problem_id, "suspend", items=[self.power], explanation="")
        started = CheckSuspension.objects.get()
        self.assertEqual(str(started.asset_item_id), self.power)
        self.saved(problem_id, "end-suspension", explanation="")
        self.saved(problem_id, "repair", self.crew)
        self.saved(problem_id, "expand", items=[self.leads], explanation="Same connector")
        page = self.as_(self.crew).get(url("", problem_id))
        self.assertContains(page, "Outstanding", count=2)
        self.assertEqual(self.status(problem_id), "PENDING_VERIFICATION")

    def test_deadlines_are_read_on_the_agencys_clock(self):
        type(self.org).objects.filter(pk=self.org.pk).update(station_zone="America/New_York")
        problem_id = self.report()
        day = (timezone.now() + timedelta(days=9)).date()
        self.saved(problem_id, "deadline", deadline=f"{day}T07:30")
        self.assertContains(self.as_(self.crew).get(url("", problem_id)), f"{day} 07:30")
        later = day + timedelta(days=3)
        self.saved(
            problem_id, "extension", self.crew, reason="Late", proposed_deadline=f"{later}T09:00"
        )
        self.saved(
            problem_id, "extension-decision", decision="APPROVED", explanation="Fine", deadline=""
        )
        self.assertContains(self.as_(self.crew).get(url("", problem_id)), f"{later} 09:00")
        self.saved(
            problem_id, "dependency", explanation="Part ordered", follow_up_at=f"{later}T14:15"
        )
        page = self.as_(self.crew).get(url("", problem_id))
        self.assertContains(
            page, f'name="follow_up_at" type="datetime-local" value="{later}T14:15"'
        )
        answer = self.step(problem_id, "deadline", deadline="soon")
        self.assertContains(answer, "Enter a valid date and time.", status_code=400)

    def test_a_manager_regrades_and_acknowledges_and_an_administrator_closes(self):
        problem_id = self.report()
        page = self.as_(self.supervisor).get(url("", problem_id)).content.decode()
        others = re.findall(r'name="severity" value="([A-Z_]+)"', page)
        now = DeficiencyProjection.all_subjects.get().severity_version.code
        new = next(code for code in others if code != now)
        self.saved(problem_id, "regrade", severity=new, explanation="Worse than reported")
        self.saved(
            problem_id, "acknowledge", explanation="Known", action_plan="Replace", period_days="2"
        )
        self.saved(problem_id, "admin-close", self.admin, explanation="Reported twice")
        self.assertNotIn("note", self.steps(problem_id, self.supervisor))
        self.saved(problem_id, "admin-reopen", self.admin, explanation="It was not")

    def test_a_stale_form_stays_refused_until_the_page_is_reloaded(self):
        problem_id = self.report()
        old = self.steps(problem_id, self.supervisor)["note"]
        self.do(commands.assign_deficiency, problem_id, assignee_id=str(self.crew.pk))
        client = self.as_(self.supervisor)
        for _attempt in range(2):
            answer = client.post(url("", problem_id), {**old, "note": "Typed <i>text</i>"})
            self.assertContains(answer, "Someone else changed this problem.", status_code=409)
            self.assertContains(answer, "Typed &lt;i&gt;text", status_code=409)
            again = {form["step"]: form for form in self.forms(answer)}
            # Only the refused form keeps its ids; the others are those of a fresh page.
            for name in ("operation_id", "expected_event_id"):
                self.assertEqual(again["note"][name], old[name])
            self.assertEqual(again["assign"]["expected_event_id"], self.last(problem_id))
            old = again["note"]
        self.assertFalse(DeficiencyEvent.objects.filter(event_type="NOTE").exists())
        self.saved(problem_id, "note", note="Typed text")

    def test_what_a_step_may_not_hold(self):
        problem_id = self.report()
        client, before = self.as_(self.supervisor), self.last(problem_id)
        form = self.steps(problem_id, self.supervisor)["note"]
        for values, status in (
            ({"step": "note", "note": " "}, 400),
            ({"step": "no-such-step"}, 400),
            ({"step": "suspend"}, 400),
            ({"step": "assign", "assignee_id": str(uuid4())}, 409),
            (
                {"step": "acknowledge", "explanation": "x", "action_plan": "x", "period_days": "x"},
                400,
            ),
            ({"step": "note", "note": "x", "operation_id": ""}, 400),
            ({"step": "note", "note": "x", "expected_event_id": "x"}, 409),
        ):
            with self.subTest(values=values):
                answer = client.post(url("", problem_id), {**form, **values})
                self.assertEqual(answer.status_code, status)
        self.assertEqual(self.last(problem_id), before)

    def test_links_to_an_asset_and_to_a_vehicle_show_on_every_page(self):
        problem_id = self.report(summary="Mine")
        other = self.report(asset_id=self.pump[0], summary="The pump's")
        vehicle = self.on_a_vehicle()
        for related in (other, vehicle):
            self.saved(problem_id, "link", related_deficiency_id=related)
        page = self.as_(self.supervisor).get(url("", problem_id))
        self.assertContains(page, url("", other))
        self.assertContains(page, reverse("deficiencies-detail", args=[vehicle]))
        there = reverse("deficiencies-detail", args=[vehicle])
        self.assertContains(self.as_(self.crew).get(there), url("", problem_id))
        # Without the group that shows it, the vehicle's page says nothing of the asset's problem.
        self.groups("CREW")
        self.assertNotContains(self.as_(self.crew).get(there), problem_id)
        form = self.steps(problem_id, self.supervisor)["unlink"]
        self.as_(self.supervisor).post(url("", problem_id), form)
        related = form["related_deficiency_id"]
        page = self.as_(self.supervisor).get(url("", problem_id)).content.decode()
        self.assertEqual(len(re.findall(r'name="step" value="unlink"', page)), 1)
        self.assertIn(related, (other, vehicle))


class VerificationPageTests(ProblemPageCase):
    """The repair is verified through what the pages themselves offer (VER-4, EQC-11, #870)."""

    def repaired(self):
        problem_id = self.report(item_id=self.power)
        self.saved(problem_id, "assign", assignee_id=str(self.crew.pk))
        self.saved(problem_id, "start-work")
        self.saved(problem_id, "repair", self.crew)
        self.saved(problem_id, "expand", items=[self.leads], explanation="Same connector")
        return problem_id

    def check_page(self, problem_id, actor=None):
        page = self.as_(actor or self.crew).get(url("", problem_id))
        (address,) = re.findall(r'href="([^"]+verifies=[^"]+)"', page.content.decode())
        return address, self.as_(actor or self.crew).get(address)

    def checks(self, page):
        return {form["item_id"]: form for form in self.forms(page) if form["action"] == "record"}

    def send(self, address, form, outcome, **values):
        """As the page's script sends the form: JSON, with the token in a header."""
        body = {**form, "outcome": outcome, **values}
        token = {"X-CSRFToken": body.pop("csrfmiddlewaretoken")}
        return self.as_(self.crew).post(
            address, json.dumps(body), "application/json", headers=token
        )

    def save(self, address, form, outcome, **values):
        answer = self.send(address, form, outcome, **values)
        self.assertEqual(answer.status_code, 200, answer.content)
        return answer.json()["result"]

    def test_a_check_that_passes_for_each_item_closes_the_problem(self):
        problem_id = self.repaired()
        address, page = self.check_page(problem_id)
        self.assertContains(page, "2 items still need a check that passes")
        self.assertNotContains(page, "Unable to inspect</option>")
        self.assertNotContains(page, 'name="existing_deficiency_id"')
        self.assertNotContains(page, "Start or join check")
        forms = self.checks(page)
        self.assertEqual(set(forms), {self.power, self.leads})

        self.save(address, forms[self.power], "PASSED")
        self.assertEqual(self.status(problem_id), "PENDING_VERIFICATION")
        address, page = self.check_page(problem_id)
        self.assertContains(page, "1 item still needs a check that passes")
        self.assertEqual(set(self.checks(page)), {self.leads})

        # The same form without scripts.
        answer = self.as_(self.crew).post(
            address, {**self.checks(page)[self.leads], "outcome": "PASSED"}
        )
        self.assertRedirects(answer, f"{address}&saved=1")
        self.assertEqual(self.status(problem_id), "CLOSED_VERIFIED")
        page = self.as_(self.crew).get(answer.url)
        self.assertContains(page, 'tabindex="-1" data-settled>')
        self.assertContains(page, "does not wait for verification")
        self.assertContains(page, "Start or join check")
        page = self.as_(self.crew).get(url("", problem_id))
        self.assertNotContains(page, "verifies=")

    def test_a_failed_verification_returns_this_problem_to_work(self):
        problem_id = self.repaired()
        address, page = self.check_page(problem_id)
        self.save(address, self.checks(page)[self.power], "FAILED", explanation="Still dead")
        self.assertEqual(self.status(problem_id), "IN_PROGRESS")
        self.assertEqual(Deficiency.all_subjects.count(), 1)
        self.assertContains(self.as_(self.crew).get(address), "Its status is In Progress")
        # A form of before is refused in words, and records nothing.
        answer = self.send(address, self.checks(page)[self.leads], "PASSED")
        self.assertEqual(answer.status_code, 409)
        self.assertEqual(answer.json()["code"], "VERIFICATION_NOT_PENDING")
        self.assertIn("no longer waits", answer.json()["message"])

    def test_an_ordinary_pass_does_not_verify(self):
        problem_id = self.repaired()
        address = reverse("equipment-asset-check", args=[self.monitor[0]])
        (start,) = self.forms(self.as_(self.crew).get(address))
        session = self.as_(self.crew).post(address, start).url
        page = self.as_(self.crew).get(session)
        self.assertNotContains(page, 'name="verification_for_deficiency_id"')
        self.save(session, self.checks(page)[self.power], "PASSED")
        self.assertContains(self.check_page(problem_id)[1], "2 items still need")

    def test_an_item_that_cannot_be_checked_is_explained(self):
        """Its scope stays, so only an Administrator can close the problem (EQC-11)."""
        only_an_administrator = "only an Administrator can close this problem"
        problem_id = self.repaired()
        page = self.as_(self.crew).get(url("", problem_id))
        self.assertNotContains(page, only_an_administrator)
        self.new_version(self.leads)
        address, checks = self.check_page(problem_id)
        self.assertEqual(set(self.checks(checks)), {self.leads})
        self.save(address, self.checks(checks)[self.leads], "PASSED")
        page = self.as_(self.crew).get(url("", problem_id))
        self.assertContains(page, "cannot be checked now</li>", count=1)
        self.assertContains(page, only_an_administrator)
        self.assertNotContains(page, "verifies=")

    def test_the_explanation_holds_without_a_checklist_and_for_a_retired_asset(self):
        def end():
            checklist = EquipmentChecklistOpen.objects.get(asset_id=self.monitor[0])
            checklist_commands.end_checklist(
                asset_id=self.monitor[0],
                checklist_id=str(checklist.checklist_id),
                reason="Synthetic",
                user=self.admin,
                **self.context(self.admin),
            )

        def retire():
            assets.retire_equipment_asset(
                asset_id=self.monitor[0],
                revision=1,
                reason="Synthetic",
                **self.context(self.admin),
            )

        problem_id = self.repaired()
        for change in (end, retire):
            with self.subTest(change=change.__name__):
                change()
                page = self.as_(self.crew).get(url("", problem_id))
                self.assertContains(page, "cannot be checked now</li>", count=2)
                self.assertContains(page, "its asset is in use and the item is on the checklist")
                self.assertNotContains(page, "verifies=")

    def test_who_is_offered_the_check_and_of_which_problem(self):
        problem_id = self.repaired()
        self.groups("CREW", "view")
        page = self.as_(self.crew).get(url("", problem_id))
        self.assertContains(page, "Outstanding", count=2)
        self.assertNotContains(page, "verifies=")
        address = reverse("equipment-asset-check", args=[self.monitor[0]])
        page = self.as_(self.crew).get(f"{address}?verifies={problem_id}")
        self.assertEqual(self.checks(page), {})
        for other in ("x", str(uuid4()), self.on_a_vehicle()):
            with self.subTest(other=other):
                answer = self.as_(self.supervisor).get(f"{address}?verifies={other}")
                self.assertEqual(answer.status_code, 404)


class PageRightsTests(ProblemPageCase):
    def test_a_person_is_offered_the_steps_that_the_commands_allow_them(self):
        problem_id = self.report(item_id=self.power)
        self.assertEqual(set(self.steps(problem_id, self.crew)), {"note", "dependency"})
        manages = {"note", "dependency", "assign", "deadline", "start-work", "acknowledge"}
        manages |= {"regrade", "suspend"}
        self.assertEqual(set(self.steps(problem_id, self.supervisor)), manages)
        self.assertEqual(set(self.steps(problem_id, self.admin)), manages | {"admin-close"})

    def test_the_groups_of_a_role_decide_what_it_is_offered(self):
        problem_id = self.report()
        self.groups("CREW", CHECK, MANAGE)
        self.assertIn("assign", self.steps(problem_id, self.crew))
        self.groups("CREW", CHECK)  # which every user of this test also holds
        self.groups("SUPERVISOR", CHECK)
        self.assertNotIn("assign", self.steps(problem_id, self.supervisor))

    def test_a_step_that_is_not_offered_is_refused(self):
        problem_id = self.report()
        form = self.steps(problem_id, self.crew)["note"]
        before = self.last(problem_id)
        for step in ("start-work", "admin-close"):
            sent = {**form, "step": step, "explanation": "x", "operation_id": str(uuid4())}
            answer = self.as_(self.crew).post(url("", problem_id), sent)
            self.assertEqual(answer.status_code, 403)
        self.assertEqual(self.last(problem_id), before)

    def test_check_equipment_alone_leads_to_the_list_and_the_problems_and_nothing_else(self):
        problem_id = self.report()
        client = self.as_(self.crew)
        home = client.get(url("s"))
        self.assertContains(home, url("", problem_id))
        self.assertNotContains(home, reverse("equipment-maintenance-vendors"))
        self.assertContains(client.get("/"), reverse("equipment-assets"))
        self.assertContains(client.get(reverse("equipment-assets")), url("s"))
        self.assertEqual(client.get(reverse("equipment-maintenance")).status_code, 403)
        managed = self.as_(self.supervisor).get(url("s"))
        self.assertContains(managed, reverse("equipment-assets"))

    def test_someone_without_the_groups_reads_and_reports_nothing(self):
        problem_id = self.report()
        client = self.as_(self.officer)
        self.groups("SUPPLY_OFFICER")
        pages = (url("s"), url("-new"), url("", problem_id), url("-photos", problem_id))
        for page in pages:
            with self.subTest(page=page):
                self.assertEqual(client.get(page).status_code, 403)
        self.assertEqual(client.post(url("-new"), {}).status_code, 403)
        self.assertNotContains(client.get("/"), reverse("equipment-assets"))

    def test_the_pages_exist_only_while_equipment_checks_are_open(self):
        problem_id = self.report()
        photo = str(uuid4())
        pages = [
            url("s"),
            url("-new"),
            url("", problem_id),
            url("-photos", problem_id),
            url("-photo-image", problem_id, photo),
            url("-photo-removals", problem_id, photo),
            url("-photo-purges", problem_id, photo),
        ]
        client = self.as_(self.admin)
        asset_page = reverse("equipment-asset", args=[self.monitor[0]])
        self.assertContains(client.get(asset_page), "Report a problem")
        with open_equipment_checks(False):
            for page in pages:
                with self.subTest(page=page):
                    self.assertEqual(client.get(page).status_code, 404)
                    token = client.cookies["csrftoken"].value
                    posted = client.post(page, {"csrfmiddlewaretoken": token})
                    self.assertEqual(posted.status_code, 404)
            self.assertNotContains(client.get(asset_page), "Open problems")
            self.assertNotContains(client.get(asset_page), url("s"))
        self.modules(VEHICLE_CHECKS, VEHICLE_MAINTENANCE)
        for page in pages:
            with self.subTest(page=page, without="module"):
                self.assertIn(client.get(page).status_code, (403, 404))

    def test_the_pages_work_without_vehicle_checks(self):
        vehicle = self.on_a_vehicle()
        self.modules(EQUIPMENT_MAINTENANCE)
        problem_id = self.report()
        self.saved(problem_id, "note", self.crew, note="Still works")
        page = self.as_(self.supervisor).get(url("", problem_id))
        self.assertNotContains(page, vehicle)

    def test_a_vehicles_problem_is_not_found_here_nor_an_assets_there(self):
        vehicle, asset = self.on_a_vehicle(), self.report()
        client = self.as_(self.admin)
        self.assertEqual(client.get(url("", vehicle)).status_code, 404)
        self.assertEqual(client.get(url("-photos", vehicle)).status_code, 404)
        there = reverse("deficiencies-detail", args=[asset])
        self.assertEqual(client.get(there).status_code, 404)
        api = reverse("api-deficiency-photos", args=[asset])
        self.assertEqual(client.get(api).status_code, 404)
        self.assertEqual(client.get(f"{api}?about_asset=1").status_code, 404)

    def test_an_asset_page_shows_its_open_problems(self):
        problem_id = self.report(summary="Screen flickers")
        page = self.as_(self.supervisor).get(reverse("equipment-asset", args=[self.monitor[0]]))
        self.assertContains(page, url("", problem_id))
        page = self.as_(self.supervisor).get(reverse("equipment-asset", args=[self.pump[0]]))
        self.assertContains(page, "This asset has no open problem.")
        self.groups("CREW")
        self.groups("SUPERVISOR", "view")
        page = self.as_(self.supervisor).get(reverse("equipment-asset", args=[self.monitor[0]]))
        self.assertContains(page, url("", problem_id))
        self.assertNotContains(page, "Report a problem")


@override_settings(CYA_CLAMD_SOCKET="clamd", CYA_PHOTO_DECODE_SOCKET="decoder")
class ProblemPhotoTests(ProblemPageCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            mock.patch("cya.deficiencies.photos_api.process_upload", return_value=(JPEG, 640, 480))
        )
        self.problem_id = self.report()

    def send(self, actor, page, *args, **data):
        client = self.as_(actor)
        token = client.cookies["csrftoken"].value
        path = url(page, self.problem_id, *args)
        if "photo" in data:
            return client.post(path, data, HTTP_X_CSRFTOKEN=token)
        body = json.dumps(data)
        return client.post(path, body, content_type="application/json", HTTP_X_CSRFTOKEN=token)

    def add(self, actor=None):
        self.as_(actor or self.crew).get("/")
        answer = self.send(
            actor or self.crew,
            "-photos",
            operation_id=str(uuid4()),
            photo=SimpleUploadedFile("untrusted-name.bin", b"synthetic source"),
        )
        self.assertEqual(answer.status_code, 201, answer.content)
        return str(DeficiencyPhoto.objects.get().pk)

    def test_a_photo_is_added_shown_and_removed_through_the_assets_own_routes(self):
        photo = self.add()
        listed = self.as_(self.crew).get(url("-photos", self.problem_id))
        image = url("-photo-image", self.problem_id, photo)
        self.assertIn(image, listed.content.decode())
        self.assertEqual(b"".join(self.as_(self.crew).get(image)), JPEG)
        page = self.as_(self.crew).get(url("", self.problem_id))
        self.assertContains(page, f'"photos_url": "{url("-photos", self.problem_id)}"')
        gone = {"operation_id": str(uuid4()), "reason": "Wrong asset"}
        self.assertEqual(self.send(self.crew, "-photo-removals", photo, **gone).status_code, 201)
        self.assertEqual(self.as_(self.crew).get(image).status_code, 410)

    def test_the_groups_decide_over_photos_and_not_the_role(self):
        photo = self.add()
        self.groups("CREW")
        for page, args in (("-photos", ()), ("-photo-image", (photo,))):
            path = url(page, self.problem_id, *args)
            self.assertEqual(self.as_(self.crew).get(path).status_code, 403)
        gone = {"operation_id": str(uuid4()), "reason": "x"}
        self.assertEqual(self.send(self.crew, "-photo-removals", photo, **gone).status_code, 403)
        self.assertEqual(self.send(self.crew, "-photo-purges", photo, **gone).status_code, 403)
        self.assertEqual(self.as_(self.admin).get(url("-photos", self.problem_id)).status_code, 200)

    def test_a_photo_is_not_reached_through_another_problem_or_a_vehicles_route(self):
        photo = self.add()
        other = self.report(asset_id=self.pump[0])
        client = self.as_(self.admin)
        self.assertEqual(client.get(url("-photo-image", other, photo)).status_code, 404)
        there = reverse("api-deficiency-photo-image", args=[self.problem_id, photo])
        self.assertEqual(client.get(there).status_code, 404)

    def test_no_one_signed_in_gets_no_photo(self):
        photo = self.add()
        client = self.client_class()
        for page, args in (("-photos", ()), ("-photo-image", (photo,))):
            path = url(page, self.problem_id, *args)
            self.assertEqual(client.get(path).status_code, 401)


class AssetWorkLinkTests(ProblemPageCase):
    """MWK-7: work on an asset and problems of that asset or of a vehicle."""

    def setUp(self):
        super().setUp()
        self.problem_id = self.report(summary="Screen flickers")
        self.work_id = work.post_work(
            asset_id=self.monitor[0],
            text=work.WorkText(
                kind="REPAIR",
                performed_at=timezone.now() - timedelta(hours=1),
                description="Screen replaced",
                performed_by="Synthetic workshop",
            ),
            **self.context(self.admin),
        ).body["work_id"]
        self.page = reverse("equipment-maintenance-work", args=[self.work_id])

    def link(self, problem_id, command=problems.link_problem, actor=None, **scope):
        scope = scope or {"scope": ASSET_SCOPE}
        return command(
            work_id=self.work_id,
            problem_id=problem_id,
            **scope,
            **self.context(actor or self.admin),
        )

    def refused_link(self, code, *args, **values):
        with self.assertRaises(work.WorkRefused) as caught:
            self.link(*args, **values)
        self.assertEqual(caught.exception.reason_code, code)

    def test_a_link_to_the_assets_own_problem_shows_on_both_pages_and_changes_neither(self):
        before = self.last(self.problem_id)
        client = self.as_(self.admin)
        self.assertContains(client.get(self.page), f'<option value="{self.problem_id}">')
        self.link(self.problem_id)
        self.assertContains(client.get(self.page), url("", self.problem_id))
        self.assertContains(client.get(url("", self.problem_id)), self.page)
        self.assertEqual(self.last(self.problem_id), before)
        # The crew may see the problem but not the work.
        crew = self.as_(self.crew).get(url("", self.problem_id))
        self.assertNotContains(crew, self.page)
        self.link(self.problem_id, problems.unlink_problem)
        self.assertNotContains(client.get(url("", self.problem_id)), self.page)

    def test_a_link_to_a_vehicles_problem_shows_on_both_pages(self):
        vehicle = self.on_a_vehicle()
        self.link(vehicle)
        client = self.as_(self.admin)
        there = reverse("deficiencies-detail", args=[vehicle])
        self.assertContains(client.get(self.page), there)
        self.assertContains(client.get(there), self.page)
        self.assertNotContains(self.as_(self.crew).get(there), self.page)

    def test_what_an_assets_work_may_not_link_to(self):
        other = self.report(asset_id=self.pump[0])
        self.refused_link("PROBLEM_NOT_FOUND", other)
        self.refused_link("PROBLEM_NOT_FOUND", str(uuid4()))
        with open_equipment_checks(False):
            self.refused_link("PROBLEM_NOT_FOUND", self.problem_id)

    def test_links_are_hidden_while_equipment_checks_are_closed(self):
        self.link(self.problem_id)
        with open_equipment_checks(False):
            page = self.as_(self.admin).get(self.page)
            self.assertNotContains(page, self.problem_id)
