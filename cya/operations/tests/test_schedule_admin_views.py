"""The Check schedules page over HTTP (SPEC 5.2, §3.3 "Configure schedules"; issue #874).

AttentionCase publishes slot test-0600 (daily 06:00), binds vehicle A to it at
2026-06-01 00:00 UTC and generates the 06:00 inspections of 06-01 and 06-02.
"""

import re
import uuid
from unittest import mock

from django.db import OperationalError
from django.test import override_settings

from cya.attention.tests.support import AttentionCase
from cya.core.models import AuditEvent
from cya.obligations.models import ObligationSelection
from cya.schedules.models import ScheduleRule
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

URL = "/administration/check-schedules/"


@override_settings(**real_collaborator_settings())
class CheckSchedulePageTests(AttentionCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)
        self.client_, _ = self.harness.sign_in("admin")

    def post(self, client=None, **fields):
        client = client or self.client_
        page = client.get(URL).content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page)
        values = {
            "csrfmiddlewaretoken": token.group(1),
            "operation_id": str(uuid.uuid4()),
            "expected_revision": "0",
            "slot": "rig-0700",
            "recurrence": "DAILY",
            "wall_time": "07:00",
            "early": "60",
            "grace": "90",
            "when": "now",
        }
        return client.post(URL, {**values, **fields})

    def revisions(self, slot):
        return list(ScheduleRule.objects.filter(slot=slot).order_by("revision"))

    def selected_due_hours(self):
        """{(day, hour)} of the vehicle's due instants whose obligations are still selected."""
        latest = {}
        for row in ObligationSelection.objects.filter(vehicle=self.vehicle).order_by("sequence"):
            latest[(row.due_at, row.item_id, row.kit_key)] = row.selected_obligation_id
        return {(due.day, due.hour) for (due, _item, _kit), found in latest.items() if found}

    def test_an_administrator_creates_a_slot_effective_now(self):
        response = self.post()
        self.assertRedirects(response, URL + "?saved=1", fetch_redirect_response=False)
        (rule,) = self.revisions("rig-0700")
        self.assertLess(rule.effective_at, self.at(minutes=1))  # the server clock, not the form
        self.assertEqual((rule.early_seconds, rule.grace_seconds), (3600, 5400))
        self.assertEqual(rule.zone, self.org.station_zone)
        page = self.client_.get(URL)
        self.assertContains(page, "Every day at 07:00")
        self.assertContains(page, "60 before, 90 after")

    def test_an_interval_slot_from_a_later_station_time(self):
        response = self.post(
            recurrence="INTERVAL",
            interval_days="3",
            anchor_date="2026-06-02",
            when="at",
            at="2026-06-02T00:00",
        )
        self.assertEqual(response.status_code, 302)
        (rule,) = self.revisions("rig-0700")
        self.assertEqual(rule.effective_at, self.at(days=1))
        self.assertEqual(rule.interval_days, 3)
        self.assertContains(self.client_.get(URL), "Not started")

    def test_a_change_appends_a_revision_and_moves_unopened_inspections(self):
        self.assertIn((2, 6), self.selected_due_hours())
        response = self.post(slot="test-0600", expected_revision="1", wall_time="08:00", grace="60")
        self.assertRedirects(response, URL + "?saved=1", fetch_redirect_response=False)
        first, second = self.revisions("test-0600")
        self.assertEqual((first.wall_time.hour, second.wall_time.hour), (6, 8))
        found = self.selected_due_hours()
        self.assertIn((1, 8), found)
        self.assertIn((2, 8), found)
        self.assertNotIn((2, 6), found)

    def test_an_open_window_stays_as_it_was(self):
        self.clock.set(self.at(hours=5, minutes=30))  # the 06:00 window opened at 05:00
        response = self.post(slot="test-0600", expected_revision="1", wall_time="08:00")
        self.assertEqual(response.status_code, 302)
        found = self.selected_due_hours()
        self.assertIn((1, 6), found)
        self.assertNotIn((2, 6), found)

    def test_a_resubmitted_form_writes_one_revision(self):
        operation_id = str(uuid.uuid4())
        self.assertEqual(self.post(operation_id=operation_id).status_code, 302)
        self.clock.set(self.at(minutes=5))
        self.assertEqual(self.post(operation_id=operation_id).status_code, 302)
        self.assertEqual(len(self.revisions("rig-0700")), 1)
        other = self.post(operation_id=operation_id, wall_time="09:00")
        self.assertContains(other, "already used", status_code=409)

    def test_a_dated_form_resubmitted_after_its_time_still_replays(self):
        fields = {"operation_id": str(uuid.uuid4()), "when": "at", "at": "2026-06-01T01:00"}
        self.assertEqual(self.post(**fields).status_code, 302)
        self.clock.set(self.at(hours=2))
        self.assertEqual(self.post(**fields).status_code, 302)
        self.assertEqual(len(self.revisions("rig-0700")), 1)

    def test_a_saved_change_is_reported_when_inspections_cannot_be_updated(self):
        with mock.patch(
            "cya.operations.schedule_admin_views.reconcile_vehicle", side_effect=OperationalError
        ):
            response = self.post(slot="test-0600", expected_revision="1", wall_time="08:00")
        self.assertRedirects(response, URL + "?saved=partial", fetch_redirect_response=False)
        self.assertEqual(len(self.revisions("test-0600")), 2)

    def test_a_resubmitted_form_retries_a_failed_update_of_inspections(self):
        fields = {
            "operation_id": str(uuid.uuid4()),
            "slot": "test-0600",
            "expected_revision": "1",
            "wall_time": "08:00",
        }
        with mock.patch(
            "cya.operations.schedule_admin_views.reconcile_vehicle", side_effect=OperationalError
        ):
            for _attempt in range(2):
                response = self.post(**fields)
                self.assertRedirects(
                    response, URL + "?saved=partial", fetch_redirect_response=False
                )
        self.assertIn((2, 6), self.selected_due_hours())
        response = self.post(**fields)
        self.assertRedirects(response, URL + "?saved=1", fetch_redirect_response=False)
        self.assertIn((2, 8), self.selected_due_hours())
        self.assertNotIn((2, 6), self.selected_due_hours())
        self.assertEqual(len(self.revisions("test-0600")), 2)

    def counted(self):
        page = self.client_.get(URL).content.decode()
        row = page.split('<th scope="row">test-0600</th>')[1].split("</tr>")[0]
        return int(re.findall(r"<td>(\d+)</td>", row)[0])

    def test_a_scheduled_unbinding_still_counts_until_it_takes_effect(self):
        self.assertEqual(self.counted(), 1)
        self.clock.set(self.at(minutes=1))
        self.bind(action="UNBIND", effective_at=self.at(days=1), reconcile=False)
        self.assertEqual(self.counted(), 1)
        self.clock.set(self.at(days=1, minutes=1))
        self.assertEqual(self.counted(), 0)

    def test_a_scheduled_binding_counts(self):
        self.bind(vehicle=self.vehicles[1], effective_at=self.at(days=1), reconcile=False)
        self.assertEqual(self.counted(), 2)

    def test_refusals_change_nothing(self):
        cases = (
            ({"slot": "test-0600"}, "already used"),
            ({"slot": "test-0600", "expected_revision": "5"}, "changed since"),
            (
                {
                    "slot": "test-0600",
                    "expected_revision": "1",
                    "wall_time": "06:00",
                    "grace": "60",
                },
                "already has those values",
            ),
            ({"when": "at", "at": "2026-05-01T00:00"}, "in the past"),
            ({"when": "at", "at": "soon"}, "date and time"),
            ({"slot": "Not Valid"}, "lowercase letters"),
            ({"recurrence": "HOURLY"}, "how often"),
            ({"wall_time": "25:00"}, "time the check is due"),
            ({"early": "-1"}, "early window"),
            ({"grace": "999999"}, "grace time"),
            ({"recurrence": "INTERVAL", "interval_days": "0"}, "number of days"),
            ({"recurrence": "INTERVAL", "interval_days": "2"}, "date to count"),
            ({"expected_revision": "x"}, "not valid"),
            ({"operation_id": "x"}, "not valid"),
        )
        before = ScheduleRule.objects.count()
        for fields, message in cases:
            with self.subTest(fields=fields):
                response = self.post(**fields)
                self.assertContains(response, message, status_code=400)
        self.assertEqual(ScheduleRule.objects.count(), before)

    def test_every_other_role_is_refused_and_audited(self):
        for sub in ("crew", "officer", "supervisor"):
            client, user = self.harness.sign_in(sub)
            with self.subTest(role=sub):
                self.assertEqual(client.get(URL).status_code, 403)
                client.get("/")
                response = client.post(
                    URL, {"csrfmiddlewaretoken": client.cookies["csrftoken"].value}
                )
                self.assertEqual(response.status_code, 403)
                self.assertTrue(
                    AuditEvent.objects.filter(actor_user=user, outcome="DENIED").exists()
                )

    def test_change_of_an_unknown_slot_is_not_found(self):
        self.assertEqual(self.client_.get(URL + "?slot=nope").status_code, 404)
        self.assertContains(self.client_.get(URL + "?slot=test-0600"), "Change test-0600")
