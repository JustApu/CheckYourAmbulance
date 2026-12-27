"""The work and reading pages (SPEC 19.0.0 §11.5, MAZ-4, issue #808)."""

import re
from datetime import UTC, datetime
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse

from cya.accounts.models import Organization
from cya.checklists.models import Vehicle
from cya.core.models import AuditEvent
from cya.maintenance import work
from cya.maintenance.models import (
    MaintenanceProblemLink,
    MaintenanceWorkDraft,
    MaintenanceWorkVersion,
)
from cya.maintenance.tests.test_problems import ProblemCase
from cya.maintenance.tests.test_readings import day
from cya.odometer.models import EngineHoursEntry, OdometerEntry
from cya.routing.modules import VEHICLE_CHECKS, VEHICLE_MAINTENANCE
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

FORM = {
    "kind": "PREVENTIVE",
    "performed_at": "2026-01-10T07:30",
    "description": "Oil <b>and</b> filter",
    "performed_by": "Station 1 garage",
    "odometer": "40,000",
    "odometer_unit": "mi",
    "do": "post",
}
CONFIRM = r'name="(confirm_\w+)" value="([^"]*)"'


class WorkPageCase(ProblemCase):
    def setUp(self):
        super().setUp()
        Organization.objects.filter(pk=self.org.pk).update(station_zone="America/New_York")
        self.org.refresh_from_db()
        self.harness = RoleHttpHarness(organization=self.org)
        self.client, self.me = self.harness.sign_in("officer")[:2]
        self.at(day(1, 10, 20))

    def url(self, page, *args):
        return reverse(f"vehicle-maintenance-{page}", args=args)

    def post(self, url, data, client=None):
        """Post one form of the page as a person does; ``do`` in the data chooses which."""
        client = client or self.client
        page = client.get(url).content.decode()
        body = [f for f in re.findall(r"<form.*?</form>", page, re.S) if "operation_id" in f]
        hidden = [
            dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', f)) for f in body
        ]
        chosen = next(
            (one for one in hidden if one.get("do") == data.get("do")),
            next(one for one in hidden if "do" not in one)
            if hidden and "do" not in hidden[0]
            else hidden[0],
        )
        return client.post(url, {**chosen, **data})

    def made(self, **values):
        new = self.url("work-new", self.medic1.pk)
        answer = self.post_work(new, **values)
        work_id = MaintenanceWorkVersion.objects.order_by("-recorded_at").first().work_id
        self.assertRedirects(answer, f"{self.url('work', work_id)}?saved=1")
        return str(work_id)

    def post_work(self, url, **values):
        return self.post(url, {**FORM, "rules": [self.oil], **values})


@override_settings(**real_collaborator_settings())
class WorkPageTests(WorkPageCase):
    def test_work_is_recorded_and_read(self):
        new = self.url("work-new", self.medic1.pk)
        self.assertContains(
            self.client.get(f"{new}?rule={self.oil}"), f'value="{self.oil}" checked'
        )
        work_id = self.made()
        version = MaintenanceWorkVersion.objects.get()
        self.assertEqual(version.performed_at, datetime(2026, 1, 10, 12, 30, tzinfo=UTC))
        page = self.client.get(self.url("work", work_id))
        for words in (
            "Oil &lt;b&gt;and&lt;/b&gt; filter",
            "2026-01-10 07:30",
            "40,000 mi",
            "Posted",
        ):
            self.assertContains(page, words)
        self.assertContains(page, self.url("rule", self.oil))
        self.assertContains(self.client.get(self.url("work-list")), self.url("work", work_id))
        self.assertContains(self.client.get(self.url("vehicle", self.medic1.pk)), new)
        elsewhere = self.client.get(self.url("work-list"), {"vehicle": str(self.medic2.pk)})
        self.assertNotContains(elsewhere, self.url("work", work_id))

    def test_a_refused_form_says_why_and_keeps_what_was_typed(self):
        new = self.url("work-new", self.medic1.pk)
        for words, status, change in (
            ("Choose what kind", 400, {"kind": "CLEANING"}),
            ("Describe the work", 400, {"description": ""}),
            ("Enter who did", 400, {"performed_by": " "}),
            ("date and time the work", 400, {"performed_at": ""}),
            ("date and time the work", 400, {"performed_at": "10 January"}),
            ("in the future", 400, {"performed_at": "2026-01-10T18:00"}),
            ("Enter the odometer", 400, {"odometer": "forty"}),
            ("Enter the odometer", 400, {"odometer": "1.55"}),
            ("Enter the engine hours", 400, {"hours": "-1"}),
            ("Choose the rules again", 400, {"rules": [str(uuid4())]}),
            ("Choose the rules again", 400, {"rules": ["x"]}),
            ("Check the form", 400, {"operation_id": "x"}),
        ):
            with self.subTest(change=change):
                page = self.post_work(new, **{"hours": "12", **change})
                self.assertContains(page, words, status_code=status)
                self.assertContains(page, "Nothing was changed.", status_code=status)
                self.assertContains(page, 'name="hours" value="', status_code=status)
        self.assertFalse(MaintenanceWorkVersion.objects.exists())

    def test_a_usage_rule_without_a_reading_is_warned_about_once(self):
        """MWK-5."""
        new = self.url("work-new", self.medic1.pk)
        page = self.post_work(new, odometer="")
        self.assertContains(
            page, "Oil and filter: without a reading, its distance", status_code=409
        )
        self.assertFalse(MaintenanceWorkVersion.objects.exists())
        self.made(odometer="", without_reading="1")
        self.assertFalse(OdometerEntry.objects.exists())

    def test_an_anomalous_reading_is_confirmed_as_it_was_typed(self):
        self.record(50000, day(1, 9))
        new = self.url("work-new", self.medic1.pk)
        page = self.post_work(new)
        self.assertContains(page, "it is lower than the reading before it", status_code=409)
        box = dict(re.findall(CONFIRM, page.content.decode()))
        self.assertEqual(list(box), ["confirm_odometer"])
        # Another value is another question.
        page = self.post_work(new, odometer="41000", **box)
        self.assertContains(page, "it is lower", status_code=409)
        self.made(**box)
        self.assertTrue(OdometerEntry.objects.get(value=40000).anomaly_confirmed)

    def test_a_draft_is_saved_changed_posted_and_cancelled(self):
        new = self.url("work-new", self.medic1.pk)
        self.post_work(new, do="draft", performed_at="", performed_by="", hours="12.5")
        row = MaintenanceWorkDraft.objects.get()
        url = self.url("draft", row.pk)
        listed = self.client.get(self.url("work-list"))
        self.assertContains(listed, "Open work")
        self.assertContains(listed, url)
        self.assertContains(self.client.get(url), 'value="12.5"')
        self.assertFalse(EngineHoursEntry.objects.exists())
        page = self.post_work(url)
        self.assertRedirects(
            page, f"{self.url('work', MaintenanceWorkVersion.objects.get().work_id)}?saved=1"
        )
        closed = self.client.get(url)
        self.assertContains(closed, "This draft was posted.")
        # What was posted, not what was last saved: the time and the odometer were added then.
        for words in ("2026-01-10 07:30", "Station 1 garage", "40,000 mi"):
            self.assertContains(closed, words)
        self.post_work(new, do="draft")
        other = MaintenanceWorkDraft.objects.get(state="OPEN")
        url = self.url("draft", other.pk)
        page = self.post_work(url, do="draft", revision="7")
        self.assertContains(page, "Someone else changed this draft", status_code=409)
        self.assertRedirects(self.post(url, {"do": "cancel"}), f"{self.url('work-list')}?saved=1")
        self.assertContains(self.client.get(url), "This draft was cancelled")
        self.assertNotContains(self.client.get(self.url("work-list")), url)

    def test_correcting_offers_to_replace_the_reading_in_the_same_step(self):
        """MTR-3, MWK-4."""
        work_id = self.made()
        url = self.url("work-correct", work_id)
        self.assertContains(
            self.client.get(url), "It stays as it is, also when you change the time"
        )
        page = self.post_work(url, performed_at="2026-01-09T07:30", odometer="1", reason=" ")
        self.assertContains(page, "Enter a reason", status_code=400)
        answer = self.post_work(url, performed_at="2026-01-09T07:30", odometer="1", reason="Day")
        self.assertRedirects(answer, f"{self.url('work', work_id)}?saved=1")
        # What was typed for a reading that stays counts for nothing.
        self.assertEqual(OdometerEntry.objects.get().value, 40000)
        self.assertContains(self.client.get(self.url("work", work_id)), ", taken 2026-01-10 07:30")
        self.post_work(
            url, performed_at="2026-01-09T07:30", reason="Reading too", replace_odometer="1"
        )
        new = OdometerEntry.objects.get(replaces_entry__isnull=False)
        self.assertEqual(new.performed_at, datetime(2026, 1, 9, 12, 30, tzinfo=UTC))
        page = self.client.get(self.url("work", work_id))
        self.assertNotContains(page, ", taken 2026-01")
        self.assertContains(page, "Corrected: Reading too")
        stale = self.post_work(url, reason="Late", revision="1")
        self.assertContains(stale, "Someone else changed this work", status_code=409)
        # Someone else's reading is not offered.
        self.grant(self.make_user("officer2"), "VEHICLE_OFFICER")
        page = self.harness.sign_in("officer2")[0].get(url)
        self.assertContains(page, "Only the person who entered it can replace it.")
        self.assertNotContains(page, "replace_odometer")

    def test_an_unchanged_time_keeps_its_seconds(self):
        moment = datetime(2026, 1, 10, 12, 30, 45, 5, tzinfo=UTC)
        body = work.post_work(
            vehicle_id=str(self.medic1.pk), text=self.text(moment), **self.context(self.me)
        ).body
        self.post_work(
            self.url("work-correct", body["work_id"]),
            odometer="",
            without_reading="1",
            reason="Words",
        )
        self.assertEqual(
            {row.performed_at for row in MaintenanceWorkVersion.objects.all()}, {moment}
        )

    def test_voiding_says_that_the_reading_stays(self):
        work_id = self.made()
        url = self.url("work", work_id)
        page = self.post(url, {"do": "void", "reason": ""})
        self.assertContains(page, "Enter a reason", status_code=400)
        self.assertRedirects(self.post(url, {"do": "void", "reason": "Twice"}), f"{url}?saved=1")
        page = self.client.get(url)
        self.assertContains(page, "stays in use until it is changed itself")
        self.assertContains(page, "Voided: Twice")
        self.assertNotContains(page, self.url("work-correct", work_id))
        self.assertEqual(self.client.get(self.url("work-correct", work_id)).status_code, 404)

    def test_a_problem_is_linked_shown_on_both_pages_and_unlinked(self):
        """MWK-7."""
        problem, work_id = self.problem(), self.made()
        url, other = self.url("work", work_id), reverse("deficiencies-detail", args=[problem])
        self.assertRedirects(self.post(url, {"do": "link", "problem": problem}), f"{url}?saved=1")
        self.assertContains(self.client.get(url), other)
        self.assertContains(self.client.get(other), url)
        crew = self.harness.sign_in("crew")[0]
        self.assertNotContains(crew.get(other), url)
        self.assertRedirects(self.post(url, {"do": "unlink"}), f"{url}?saved=1")
        self.assertNotContains(self.client.get(other), url)
        self.assertEqual(MaintenanceProblemLink.objects.count(), 2)
        for bad in ("", "x", str(uuid4()), self.problem(self.medic2)):
            page = self.post(url, {"do": "link", "problem": bad})
            self.assertContains(page, "Choose a problem of this vehicle", status_code=400)
        self.with_modules(VEHICLE_MAINTENANCE)
        page = self.client.get(url)
        self.assertContains(page, "Work record")
        self.assertNotContains(page, "<h2>Problems</h2>")
        self.assertNotContains(page, "Brakes squeal")

    def test_readings_are_added_corrected_replaced_and_read(self):
        url = self.url("readings", self.medic1.pk)
        self.assertRedirects(
            self.post(
                url, {"odometer": "39,000", "odometer_unit": "mi", "taken_at": "2026-01-08T09:00"}
            ),
            f"{url}?saved=1",
        )
        entry = OdometerEntry.objects.get()
        self.assertEqual(entry.performed_at, datetime(2026, 1, 8, 14, tzinfo=UTC))
        page = self.client.get(url)
        for words in ("39,000 mi", "In use", "Vehicle maintenance", "2026-01-08 09:00"):
            self.assertContains(page, words)
        one = self.url("reading", self.medic1.pk, "odometer", entry.pk)
        page = self.post(one, {"do": "correct", "odometer": "39100", "reason": ""})
        self.assertContains(page, "Enter a reason", status_code=400)
        self.assertRedirects(
            self.post(one, {"do": "correct", "odometer": "39100", "reason": "Misread"}),
            f"{one}?saved=1",
        )
        self.assertContains(self.client.get(one), "39,000 mi became 39,100 mi")
        stale = self.post(
            one, {"do": "correct", "odometer": "39200", "reason": "x", "tip": str(entry.pk)}
        )
        self.assertContains(stale, "was corrected meanwhile", status_code=409)
        self.post(
            one,
            {"do": "replace", "odometer": "39100", "taken_at": "2026-01-07T09:00", "reason": "Day"},
        )
        new = OdometerEntry.objects.get(replaces_entry__isnull=False)
        page = self.client.get(one)
        self.assertContains(page, "Replaced")
        self.assertContains(page, self.url("reading", self.medic1.pk, "odometer", new.pk))
        self.assertNotContains(page, "Correct the value")
        # Back then only the first value was known, and nothing before it was entered.
        self.assertContains(
            self.client.get(url, {"as_of": "2026-01-09T00:00"}), "No readings by then"
        )
        self.assertContains(self.client.get(url, {"as_of": "x"}), "look back to", status_code=400)
        hours = self.client.get(url, {"meter": "hours", "page": "zero"})
        self.assertContains(hours, "No readings yet")

    def test_a_refused_reading_says_why(self):
        url = self.url("readings", self.medic1.pk)
        for words, change in (
            ("Check the form", {}),
            ("Enter the odometer", {"odometer": "x"}),
            ("cannot be from the future", {"odometer": "5", "taken_at": "2026-02-01T00:00"}),
            ("date and time the reading", {"odometer": "5", "taken_at": "soon"}),
        ):
            with self.subTest(change=change):
                page = self.post(url, {"odometer_unit": "mi", **change})
                self.assertContains(page, words, status_code=400)
        self.record(100, day(1, 9))
        page = self.post(url, {"odometer": "160", "odometer_unit": "km"})
        self.assertContains(page, "Enter the reading in miles", status_code=400)
        page = self.post(url, {"odometer": "90", "odometer_unit": "mi"})
        self.assertContains(page, "confirm it below", status_code=409)
        box = dict(re.findall(CONFIRM, page.content.decode()))
        self.post(url, {"odometer": "90", "odometer_unit": "mi", **box})
        self.assertEqual(OdometerEntry.objects.count(), 2)

    def test_an_administrator_invalidates_another_persons_reading(self):
        entry = self.record(100, day(1, 9))["odometer"]
        one = self.url("reading", self.medic1.pk, "odometer", entry)
        self.assertNotContains(self.client.get(one), "Invalidate")
        refused = self.client.post(
            one, {"do": "invalidate", "reason": "x", "operation_id": str(uuid4())}
        )
        self.assertEqual(refused.status_code, 403)
        admin = self.harness.sign_in("admin")[0]
        self.assertNotContains(admin.get(one), "Correct the value")
        self.post(one, {"do": "invalidate", "reason": "Other vehicle"}, client=admin)
        page = self.client.get(one)
        self.assertContains(page, "Invalidated")
        self.assertContains(page, "Other vehicle")

    def pages(self, vehicle_id, work_id, draft_id, reading_id):
        return {
            "work-list": [],
            "work-new": [vehicle_id],
            "work": [work_id],
            "work-correct": [work_id],
            "draft": [draft_id],
            "readings": [vehicle_id],
            "reading": [vehicle_id, "odometer", reading_id],
        }

    def existing(self):
        work_id = self.made()
        self.post_work(self.url("work-new", self.medic1.pk), do="draft")
        draft = MaintenanceWorkDraft.objects.get(state="OPEN")
        return self.pages(self.medic1.pk, work_id, draft.pk, OdometerEntry.objects.get().pk)

    def test_each_page_and_change_needs_its_permission(self):
        """MAZ-4: a Supervisor may read and not record; a crew member may do neither."""
        pages = self.existing()
        writers = {"work-new", "work-correct"}
        supervisor, _user = self.harness.sign_in("supervisor")[:2]
        crew = self.harness.sign_in("crew")[0]
        before = MaintenanceWorkVersion.objects.count(), OdometerEntry.objects.count()
        for name, args in pages.items():
            url = self.url(name, *args)
            with self.subTest(page=name):
                answer = supervisor.get(url)
                self.assertEqual(answer.status_code, 403 if name in writers else 200)
                if name not in writers:
                    self.assertNotContains(answer, 'name="operation_id"')
                self.assertEqual(crew.get(url).status_code, 403)
                if name != "work-list":
                    data = {**FORM, "operation_id": str(uuid4()), "revision": "1"}
                    for client in (supervisor, crew):
                        self.assertEqual(client.post(url, data).status_code, 403)
        self.assertTrue(AuditEvent.objects.filter(outcome="DENIED").exists())
        after = MaintenanceWorkVersion.objects.count(), OdometerEntry.objects.count()
        self.assertEqual(after, before)
        self.with_modules(VEHICLE_CHECKS)
        for name, args in pages.items():
            self.assertEqual(self.client.get(self.url(name, *args)).status_code, 404)

    def test_records_of_another_agency_or_vehicle_are_not_found(self):
        pages = self.existing()
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = Vehicle.objects.create(organization=other, display_name="Foreign")
        absent = self.pages(foreign.pk, uuid4(), uuid4(), uuid4())
        absent.pop("work-list")
        absent["reading"] = [self.medic2.pk, *pages["reading"][1:]]
        for name, args in absent.items():
            with self.subTest(page=name):
                self.assertEqual(self.client.get(self.url(name, *args)).status_code, 404)
        meter = self.url("reading", self.medic1.pk, "speed", pages["reading"][2])
        self.assertEqual(self.client.get(meter).status_code, 404)
