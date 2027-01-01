"""Crew inspection pages and session endpoints (issue 85 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/85)), over real HTTP sign-in.

These tests cover what the server owns (authorization, participation, escaping, CSRF, the session
and checklist contracts the client relies on) and the markup the script needs. Rendered client
behavior is exercised by the browser smoke and the offline script harnesses; see
`docs/crew-inspection-ui.md`.
"""

import gzip
import json
import re
from uuid import uuid4

from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.html import strip_tags

from cya.accounts.returns import sign_in_location
from cya.attention.tests.support import AttentionCase
from cya.checklists.models import ChecklistTemplate, Vehicle
from cya.inspections.models import InspectionSession
from cya.kits.sealable import designate_compartment_sealable
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

SESSIONS = "/api/v1/inspection-sessions"


@override_settings(**real_collaborator_settings())
class CrewUiCase(AttentionCase):
    def make_org(self):
        self.harness = RoleHttpHarness()
        return self.harness.org

    def setUp(self):
        super().setUp()
        self.client, self.user = self.harness.sign_in("crew-ui")
        self.token = self.csrf(self.client)

    @staticmethod
    def csrf(client):
        client.get("/")
        return client.cookies["csrftoken"].value

    def post(self, url, body, client=None, token=None):
        client = client or self.client
        token = token or self.token
        return client.post(
            url,
            data=json.dumps(body),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )

    def open(self, client=None, token=None, **over):
        body = {
            "operation_id": str(uuid4()),
            "vehicle_id": str(self.vehicle.pk),
            "template_id": str(self.template.pk),
            **over,
        }
        return self.post(SESSIONS, body, client, token)

    def config(self, response):
        found = re.search(
            r'<script id="cya-config" type="application/json">(.*?)</script>',
            response.content.decode(),
            re.S,
        )
        self.assertIsNotNone(found, "page carries its config")
        return json.loads(found.group(1))

    def second_user(self, sub="crew-ui-2"):
        client, user = self.harness.sign_in(sub)
        return client, user, self.csrf(client)


class SessionApiTests(CrewUiCase):
    def test_open_then_join_then_replay(self):
        first = self.open()
        self.assertEqual(first.status_code, 200, first.content)
        result = first.json()["result"]
        self.assertEqual(result["code"], "SESSION_OPENED")
        self.assertEqual(result["state"], "OPEN")
        self.assertTrue(result["checklist_version_id"])

        other, _user, token = self.second_user()
        joined = self.open(other, token).json()["result"]
        self.assertEqual(joined["code"], "SESSION_JOINED")
        self.assertEqual(joined["session_id"], result["session_id"])

        replay_id = str(uuid4())
        one = self.open(operation_id=replay_id).json()
        two = self.open(operation_id=replay_id).json()
        self.assertEqual(one["result"], two["result"])
        self.assertEqual(InspectionSession.objects.count(), 1)

    def test_a_separate_start_or_second_reopen_is_refused_with_its_code(self):
        # SES-7: one session in progress per vehicle checklist.
        first = self.open().json()["result"]["session_id"]
        refused = self.open(separate=True)
        self.assertEqual(
            (refused.status_code, refused.json()["code"]), (409, "SESSION_IN_PROGRESS")
        )
        self.assertEqual(InspectionSession.objects.count(), 1)
        self.post(f"{SESSIONS}/{first}/end", {"operation_id": str(uuid4())})
        other, _user, token = self.second_user()
        second = self.open(other, token).json()["result"]
        self.assertEqual(second["code"], "SESSION_OPENED")
        refused = self.post(f"{SESSIONS}/{first}/reopen", {"operation_id": str(uuid4())})
        self.assertEqual(
            (refused.status_code, refused.json()["code"]), (409, "SESSION_IN_PROGRESS")
        )

    def test_malformed_requests_are_refused_without_a_write(self):
        before = InspectionSession.objects.count()
        cases = [
            {"vehicle_id": "not-a-uuid"},
            {"template_id": str(self.template.pk).upper()},
            {"operation_id": "not-a-uuid"},
            {"operation_id": "11111111-1111-1111-8111-111111111111"},  # not a version 4 id
            {"separate": "yes"},
            {"extra": 1},
        ]
        for over in cases:
            with self.subTest(over=over):
                response = self.open(**over)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json()["status"], "REJECTED")
        self.assertEqual(InspectionSession.objects.count(), before)

    def test_missing_required_field_and_wrong_media_type(self):
        body = {"operation_id": str(uuid4()), "vehicle_id": str(self.vehicle.pk)}
        self.assertEqual(self.post(SESSIONS, body).status_code, 400)
        form = self.client.post(SESSIONS, data=body, HTTP_X_CSRFTOKEN=self.token)
        self.assertEqual(form.status_code, 400)

    def test_authentication_csrf_and_method(self):
        body = {
            "operation_id": str(uuid4()),
            "vehicle_id": str(self.vehicle.pk),
            "template_id": str(self.template.pk),
        }
        anonymous = Client()
        unauthenticated = anonymous.post(
            SESSIONS, data=json.dumps(body), content_type="application/json"
        )
        self.assertEqual(unauthenticated.status_code, 401)
        no_token = self.client.post(
            SESSIONS, data=json.dumps(body), content_type="application/json"
        )
        self.assertEqual(no_token.status_code, 403)
        self.assertEqual(self.client.get(SESSIONS).status_code, 405)
        self.assertEqual(InspectionSession.objects.count(), 0)

    def test_an_unavailable_template_is_a_safe_refusal(self):
        response = self.open(template_id=str(uuid4()))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "SESSION_UNAVAILABLE")
        self.assertNotIn("message", response.json())
        self.assertEqual(InspectionSession.objects.count(), 0)

    def test_end_then_reopen_by_a_participant(self):
        session_id = self.open().json()["result"]["session_id"]
        ended = self.post(f"{SESSIONS}/{session_id}/end", {"operation_id": str(uuid4())})
        self.assertEqual(ended.status_code, 200, ended.content)
        self.assertEqual(ended.json()["result"]["state"], "CLOSED")
        again = self.post(f"{SESSIONS}/{session_id}/end", {"operation_id": str(uuid4())})
        self.assertEqual(again.status_code, 409)
        reopened = self.post(f"{SESSIONS}/{session_id}/reopen", {"operation_id": str(uuid4())})
        self.assertEqual(reopened.status_code, 200, reopened.content)
        self.assertEqual(reopened.json()["result"]["state"], "OPEN")
        already = self.post(f"{SESSIONS}/{session_id}/reopen", {"operation_id": str(uuid4())})
        self.assertEqual(already.status_code, 409)
        self.assertEqual(already.json()["code"], "SESSION_UNAVAILABLE")

    def test_end_state_must_be_closed_or_incomplete(self):
        session_id = self.open().json()["result"]["session_id"]
        response = self.post(
            f"{SESSIONS}/{session_id}/end", {"operation_id": str(uuid4()), "state": "OPEN"}
        )
        self.assertEqual(response.status_code, 400)
        incomplete = self.post(
            f"{SESSIONS}/{session_id}/end", {"operation_id": str(uuid4()), "state": "INCOMPLETE"}
        )
        self.assertEqual(incomplete.json()["result"]["state"], "INCOMPLETE")

    def test_only_a_participant_may_reopen_or_end(self):
        session_id = self.open().json()["result"]["session_id"]
        other, _user, token = self.second_user()
        end = self.post(
            f"{SESSIONS}/{session_id}/end", {"operation_id": str(uuid4())}, other, token
        )
        self.assertEqual((end.status_code, end.json()["code"]), (403, "FORBIDDEN"))
        self.post(f"{SESSIONS}/{session_id}/end", {"operation_id": str(uuid4())})
        reopen = self.post(
            f"{SESSIONS}/{session_id}/reopen", {"operation_id": str(uuid4())}, other, token
        )
        self.assertEqual((reopen.status_code, reopen.json()["code"]), (403, "FORBIDDEN"))
        unknown = self.post(
            f"{SESSIONS}/{uuid4()}/reopen", {"operation_id": str(uuid4())}, other, token
        )
        self.assertEqual((unknown.status_code, unknown.json()["code"]), (403, "FORBIDDEN"))

    def test_a_bad_session_id_is_a_client_error(self):
        response = self.post(f"{SESSIONS}/not-a-uuid/reopen", {"operation_id": str(uuid4())})
        self.assertEqual(response.status_code, 400)


class PageTests(CrewUiCase):
    def test_signed_out_visitors_are_sent_to_sign_in(self):
        anonymous = Client()
        for url in (
            "/inspection/",
            f"/inspection/vehicles/{self.vehicle.pk}/",
            f"/inspection/sessions/{uuid4()}/",
        ):
            with self.subTest(url=url):
                response = anonymous.get(url)
                self.assertEqual(
                    (response.status_code, response["Location"]), (302, sign_in_location(url))
                )

    def test_the_vehicle_list_shows_active_vehicles_and_escapes_names(self):
        Vehicle.objects.filter(pk=self.vehicle.pk).update(display_name='<script>x</script> "A"')
        page = self.client.get("/inspection/")
        html = page.content.decode()
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("<script>x</script>", html)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", html)
        self.assertIn(f"/inspection/vehicles/{self.vehicle.pk}/", html)
        self.assertIn("In Service", html)
        self.assertIn('aria-current="page"', html)

    def test_an_inactive_vehicle_is_not_listed_or_reachable(self):
        Vehicle.objects.filter(pk=self.vehicle.pk).update(active=False)
        self.assertNotIn(str(self.vehicle.pk), self.client.get("/inspection/").content.decode())
        page = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/")
        self.assertEqual(page.status_code, 404)

    def test_the_vehicle_page_offers_the_bound_template_and_keeps_the_section_current(self):
        Vehicle.objects.filter(pk=self.vehicle.pk).update(display_name="Medic 6 — North Crew")
        ChecklistTemplate.objects.filter(pk=self.template.pk).update(
            label="Night Shift Vehicle Safety Checklist"
        )
        page = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/")
        html = page.content.decode()
        self.assertEqual(page.status_code, 200)
        self.assertRegex(
            html,
            r'<div class="vehicle-page-heading">\s*<h1>Medic 6 — North Crew</h1>\s*'
            r'<p class="status-line"><span class="visually-hidden">Vehicle operational status: </span>',
        )
        self.assertIn(f'data-template="{self.template.pk}"', html)
        self.assertIn("Start Night Shift Vehicle Safety Checklist inspection", html)
        self.assertNotIn("Choose a configured inspection", html)
        self.assertIn("Inspection history", html)
        self.assertIn("Report a problem", html)
        self.assertIn('aria-current="page"', html)
        self.assertIn("X-CSRFToken", html)
        self.assertNotIn("Checks, corrections and supervisor completion", html)
        self.assertNotIn('class="button start-separate"', html)
        config = self.config(page)
        self.assertEqual(config["vehicle_id"], str(self.vehicle.pk))

    def test_an_inspection_in_progress_is_joined_not_started_again(self):
        ChecklistTemplate.objects.filter(pk=self.template.pk).update(
            label="Night Shift Vehicle Safety Checklist"
        )
        other, _user, token = self.second_user()
        session_id = self.open(other, token).json()["result"]["session_id"]

        html = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/").content.decode()

        self.assertIn("Night Shift Vehicle Safety Checklist: in progress", strip_tags(html))
        self.assertIn('class="button primary join-session"', html)
        self.assertIn('class="active-inspection checklist-inspection"', html)
        self.assertIn('class="session-row-status"', html)
        self.assertIn("Join Night Shift Vehicle Safety Checklist inspection", html)
        self.assertNotIn(f"/inspection/sessions/{session_id}/", html)
        self.assertNotIn('start-session" data-template', html)
        self.assertNotIn("Start a separate", html)

    def test_each_checklist_has_its_own_start_join_or_continue(self):
        from cya.checklists import commands as checklist_commands

        other_template = ChecklistTemplate.objects.create(
            organization=self.org, label="Synthetic Oxygen Checklist"
        )
        version = checklist_commands.save_template_draft(
            template_id=str(other_template.pk),
            items=self.base_items(),
            **self.context(self.admin),
        ).body["version_id"]
        checklist_commands.publish_template_version(version_id=version, **self.context(self.admin))
        self.bind(self.vehicle, template=other_template, reconcile=False)
        mine = self.open().json()["result"]["session_id"]
        html = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/").content.decode()
        self.assertIn(f"Continue {self.template.label} inspection", html)
        self.assertIn("Start Synthetic Oxygen Checklist inspection", html)
        self.assertIn(f'href="/inspection/sessions/{mine}/"', html)
        # Another crew member starts the second checklist: both are in progress together.
        other, _user, token = self.second_user()
        theirs = self.open(other, token, template_id=str(other_template.pk)).json()["result"]
        self.assertEqual(theirs["code"], "SESSION_OPENED")
        html = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/").content.decode()
        self.assertIn(f"Continue {self.template.label} inspection", html)
        self.assertIn("Join Synthetic Oxygen Checklist inspection", html)
        self.assertNotIn("Start Synthetic Oxygen Checklist inspection", html)

    def test_an_open_nonparticipant_row_points_to_its_checklists_join(self):
        other, _user, token = self.second_user()
        self.open(other, token)

        html = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/").content.decode()

        self.assertEqual(html.count(f"Join it with the {self.template.label} button above."), 1)

    def test_a_participant_gets_a_continue_action_and_ended_sessions_are_labeled(self):
        session_id = self.open().json()["result"]["session_id"]
        open_html = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/").content.decode()
        self.assertIn("Continue " + self.template.label + " inspection", open_html)
        self.assertEqual(open_html.count(f'href="/inspection/sessions/{session_id}/"'), 1)
        self.assertNotIn("Join latest open inspection", open_html)

        self.post(f"{SESSIONS}/{session_id}/end", {"operation_id": str(uuid4())})
        ended_html = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/").content.decode()
        self.assertIn("Open closed inspection", ended_html)

    def test_incomplete_participant_session_is_the_primary_resume_action(self):
        session_id = self.open().json()["result"]["session_id"]
        ended = self.post(
            f"{SESSIONS}/{session_id}/end",
            {"operation_id": str(uuid4()), "state": "INCOMPLETE"},
        )
        self.assertEqual(ended.status_code, 200, ended.content)

        html = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/").content.decode()

        self.assertIn(f"{self.template.label}: incomplete", strip_tags(html))
        self.assertIn(f"Resume incomplete {self.template.label} inspection", strip_tags(html))
        self.assertEqual(html.count(f'href="/inspection/sessions/{session_id}/"'), 1)
        self.assertIn(f"Start a new {self.template.label} inspection", html)

    def test_an_incomplete_session_is_not_offered_for_resuming_while_another_is_in_progress(self):
        session_id = self.open().json()["result"]["session_id"]
        self.post(
            f"{SESSIONS}/{session_id}/end", {"operation_id": str(uuid4()), "state": "INCOMPLETE"}
        )
        other, _user, token = self.second_user()
        self.open(other, token)
        html = strip_tags(
            self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/").content.decode()
        )
        self.assertIn(f"Join {self.template.label} inspection", html)
        self.assertNotIn(f"Resume incomplete {self.template.label} inspection", html)
        self.assertIn("cannot be resumed while this one is in progress", html)

    def test_unknown_and_malformed_vehicle_ids_are_404(self):
        for value in (str(uuid4()), "not-a-uuid"):
            with self.subTest(value=value):
                self.assertEqual(self.client.get(f"/inspection/vehicles/{value}/").status_code, 404)

    def test_another_organizations_vehicle_is_404(self):
        other = self.make_other_org_vehicle()
        self.assertEqual(self.client.get(f"/inspection/vehicles/{other.pk}/").status_code, 404)

    def make_other_org_vehicle(self):
        from cya.accounts.models import Organization

        org = Organization.objects.create(name="Other Agency", station_zone="UTC")
        return Vehicle.objects.create(organization=org, display_name="Elsewhere")

    def test_the_session_page_is_for_participants_only(self):
        session_id = self.open().json()["result"]["session_id"]
        page = self.client.get(f"/inspection/sessions/{session_id}/")
        self.assertEqual(page.status_code, 200)
        config = self.config(page)
        self.assertEqual(config["session_id"], session_id)
        self.assertEqual(config["user_id"], str(self.user.pk))
        self.assertEqual(config["vehicle_id"], str(self.vehicle.pk))
        self.assertEqual(config["time_zone"], self.org.station_zone)
        self.assertEqual(config["state"], "OPEN")
        self.assertEqual(config["view"], "NORMAL")
        self.assertFalse(config["needs_attention_only"])
        self.assertIsNone(config["odometer_unit"])
        self.assertEqual(config["urls"]["socket"], f"/ws/v1/vehicles/{self.vehicle.pk}/live/")
        self.assertEqual(config["urls"]["checks"], "/api/v1/checks")
        html = page.content.decode()
        self.assertIn('name="csrfmiddlewaretoken"', html)
        self.assertIn('id="odometer-form"', html)
        self.assertIn("Vehicle readings", html)
        self.assertIn("Mileage", html)
        self.assertIn("Engine hours (optional)", html)
        self.assertIn('class="panel vehicle-readings"', html)
        self.assertIn("Record readings", html)
        self.assertIn("Audited history", html)
        self.assertIn('aria-describedby="readings-save-help"', html)
        self.assertIn("after entering complete values", html)
        self.assertNotIn(">Save</button>", html)
        self.assertIn('inputmode="decimal"', html)
        self.assertIn('id="odo-unit"', html)
        self.assertIn("Distance unit", html)
        self.assertIn('id="conflict-dialog"', html)
        self.assertIn('aria-describedby="conflict-text conflict-help"', html)
        self.assertIn('id="conflict-help"', html)
        self.assertIn('id="layout-compartments"', html)
        self.assertIn('id="layout-flat"', html)
        self.assertIn('id="area-overview"', html)
        self.assertNotIn('id="reopen-session"', html)
        # Issue #194: placeholders sit outside both layouts; the script reveals the overview.
        self.assertIn(
            '<section id="area-overview" aria-labelledby="area-overview-heading" hidden>', html
        )
        skeleton = html.index('id="checklist-skeleton"')
        self.assertGreater(skeleton, html.index('id="area-detail"'))
        self.assertLess(skeleton, html.index('<ol id="items"'))
        self.assertNotIn('class="area-cards"><div class="skeleton', html)
        # Issue #194 split view: the area list and the items share one body the script lays out.
        body = html.index('<div id="checklist-body" class="checklist-body">')
        self.assertLess(body, html.index('id="area-overview"'))
        self.assertLess(html.index('<ol id="items"'), html.index('id="checklist-bar"'))
        self.assertGreater(html.index("</div>\n</section>", html.index('id="checklist-bar"')), body)
        # Issue #194: the long-checklist bar (progress, Next unchecked item, jump to a section).
        self.assertIn('id="checklist-bar"', html)
        self.assertIn(
            '>Next unchecked item<kbd class="shortcut-hint" aria-hidden="true">N</kbd></button>',
            html,
        )
        self.assertIn('aria-controls="jump-panel"', html)
        self.assertIn('<progress id="checklist-progress"', html)
        # An Unconfirmed save may have committed, so the live-loss banner must not say that
        # anything not marked Saved was not recorded (REC-4).
        banner = re.search(r'<div id="live-banner".*?</div>', html, re.S).group(0)
        self.assertIn('id="live-detail"', banner)
        self.assertIn("Unconfirmed", banner)
        self.assertNotIn("not been recorded", banner)

        other, _user, _token = self.second_user()
        unknown = other.get(f"/inspection/sessions/{uuid4()}/")
        stranger = other.get(f"/inspection/sessions/{session_id}/")
        self.assertEqual((unknown.status_code, stranger.status_code), (404, 404))

    def test_the_vehicle_distance_unit_is_shown_without_reselection_after_first_reading(self):
        session_id = self.open().json()["result"]["session_id"]
        saved = self.post(
            "/api/v1/odometer-entries",
            {
                "operation_id": str(uuid4()),
                "vehicle_id": str(self.vehicle.pk),
                "value": "64000",
                "unit": "km",
            },
        )
        self.assertEqual(saved.status_code, 201, saved.content)

        page = self.client.get(f"/inspection/sessions/{session_id}/")
        self.assertEqual(self.config(page)["odometer_unit"], "km")
        html = page.content.decode()
        self.assertIn('Mileage <span class="muted">(kilometres)</span>', html)
        self.assertIn('id="odo-unit" type="hidden" value="km"', html)
        self.assertNotIn("Distance unit", html)

    def test_an_ended_session_page_offers_reopen_and_no_recording(self):
        session_id = self.open().json()["result"]["session_id"]
        self.post(f"{SESSIONS}/{session_id}/end", {"operation_id": str(uuid4())})
        page = self.client.get(f"/inspection/sessions/{session_id}/")
        html = page.content.decode()
        self.assertEqual(self.config(page)["state"], "CLOSED")
        self.assertIn('id="reopen-session"', html)
        self.assertNotIn('id="odometer-form"', html)
        self.assertNotIn('id="checklist-bar"', html)

    def test_the_page_uses_the_saved_view_preference(self):
        session_id = self.open().json()["result"]["session_id"]
        self.post(
            "/api/v1/me/view-preferences",
            {
                "operation_id": str(uuid4()),
                "preferred_view": "PRIORITY",
                "needs_attention_only": True,
            },
        )
        config = self.config(self.client.get(f"/inspection/sessions/{session_id}/"))
        self.assertEqual((config["view"], config["needs_attention_only"]), ("PRIORITY", True))

    def test_the_vehicle_page_lists_open_sessions_and_own_ended_ones_only(self):
        mine = self.open().json()["result"]["session_id"]
        other, _user, token = self.second_user()
        self.post(f"{SESSIONS}/{mine}/end", {"operation_id": str(uuid4())})
        theirs = self.open(other, token).json()["result"]["session_id"]
        self.post(f"{SESSIONS}/{theirs}/end", {"operation_id": str(uuid4())}, other, token)
        html = self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/").content.decode()
        self.assertIn(f"/inspection/sessions/{mine}/", html)
        self.assertNotIn(f"/inspection/sessions/{theirs}/", html)  # ended and not mine

    def test_a_user_with_no_role_is_refused_and_the_section_stays_hidden(self):
        urls = ("/inspection/", f"/inspection/vehicles/{self.vehicle.pk}/")
        with override_settings(CYA_ROLE_LOOKUP=None):
            for url in urls:
                with self.subTest(url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)


class LoadingTests(CrewUiCase):
    """What opening an inspection costs (issue #883): bytes sent and queries, never timings."""

    def checklist_url(self):
        session_id = self.open().json()["result"]["session_id"]
        return session_id, f"/api/v1/vehicles/{self.vehicle.pk}/checklist?session_id={session_id}"

    def test_the_session_page_and_checklist_are_compressed_when_the_browser_allows_it(self):
        session_id, checklist = self.checklist_url()
        for url in (f"/inspection/sessions/{session_id}/", checklist):
            with self.subTest(url=url):
                plain = self.client.get(url)
                self.assertNotIn("Content-Encoding", plain)
                packed = self.client.get(url, HTTP_ACCEPT_ENCODING="gzip")
                self.assertEqual(packed.status_code, 200)
                self.assertEqual(packed["Content-Encoding"], "gzip")
                self.assertEqual(int(packed["Content-Length"]), len(packed.content))
                for answer in (plain, packed):
                    self.assertIn("Accept-Encoding", answer["Vary"])
                    self.assertIn("no-store", answer["Cache-Control"])
                self.assertLess(len(packed.content), len(plain.content) / 2)
                body = gzip.decompress(packed.content)
                if url == checklist:
                    self.assertEqual(json.loads(body)["items"], plain.json()["items"])
                else:
                    self.assertIn(b'id="cya-config"', body)

    def test_more_items_in_a_kit_need_no_more_queries(self):
        def queries(extra):
            specs = [
                self.spec(self.other_item(), 200 + n, kit_id=self.reference) for n in range(extra)
            ]
            version = self.published_version([*self.items, *specs])
            url = f"/api/v1/vehicles/{self.vehicle.pk}/checklist?checklist_version_id={version}"
            self.client.get(url)
            with CaptureQueriesContext(connection) as seen:
                rows = self.client.get(url).json()["items"]
            kit_rows = [row for row in rows if row["kit_id"]]
            self.assertEqual(len(kit_rows), 2 * (1 + extra), "both kits list every item")
            return len(seen)

        self.assertEqual(queries(2), queries(12))


class SessionSealTests(CrewUiCase):
    """Seals handled in the inspection screen (SPEC 10.1, 10.2; issue #882)."""

    def session_page(self, client=None, token=None):
        session_id = self.open(client, token).json()["result"]["session_id"]
        page = (client or self.client).get(f"/inspection/sessions/{session_id}/")
        self.assertEqual(page.status_code, 200)
        return session_id, page

    def test_the_screen_carries_the_seal_forms_and_who_may_request_an_audit(self):
        _session, page = self.session_page()
        seals = self.config(page)["seals"]
        self.assertEqual(seals["subjects_url"], f"/api/v1/vehicles/{self.vehicle.pk}/seals")
        self.assertIs(seals["can_request_audit"], False)
        for part in ('id="seal-work"', 'id="area-seal"', "root.CyaSeals"):
            self.assertContains(page, part)
        supervisor, _ = self.harness.sign_in("supervisor")
        _session, page = self.session_page(supervisor, self.csrf(supervisor))
        self.assertIs(self.config(page)["seals"]["can_request_audit"], True)

    def test_a_cabinet_designated_after_the_checklist_was_published_matches_its_rows(self):
        session_id, _page = self.session_page()
        url = f"/api/v1/vehicles/{self.vehicle.pk}/checklist?session_id={session_id}"
        rows = [r for r in self.client.get(url).json()["items"] if r["compartment_id"]]
        self.assertTrue(rows)
        designate_compartment_sealable(
            vehicle_id=str(self.vehicle.pk),
            compartment_id=rows[0]["compartment_id"],
            sealable=True,
            **self.context(self.supervisor),
        )
        found = self.client.get(f"/api/v1/vehicles/{self.vehicle.pk}/seals").json()["subjects"]
        self.assertEqual([(s["kind"], s["state"]) for s in found], [("slot", "OPEN")])
        self.assertIn(rows[0]["compartment_id"], found[0]["compartment_ids"])
        self.assertGreaterEqual(len(found[0]["compartment_ids"]), 2)


class ChecklistContractTests(CrewUiCase):
    """The row fields the screen records checks with."""

    def rows(self):
        return self.client.get(f"/api/v1/vehicles/{self.vehicle.pk}/checklist").json()["items"]

    def test_rows_name_the_version_to_record_against_and_how_to_enter_a_value(self):
        by_item = {r["item_id"]: r for r in self.rows()}
        suction = by_item[str(self.suction.pk)]
        self.assertEqual(suction["checklist_version_id"], self.version_id)
        self.assertEqual(suction["allowed_outcomes"][0], "PASSED")
        for row in by_item.values():
            self.assertEqual(row["checklist_version_id"], self.version_id)
            if row["kind"] == "QUANTITY":
                self.assertIsNotNone(row["expected_quantity"])

    def test_a_tracked_item_carries_its_date_in_use_and_a_measurement_its_rules(self):  # EXD-5
        rules = {"lowest": {"value": "500", "inclusive": True}, "step": "50"}
        self.version_id = self.published_version(
            [
                self.spec(self.suction, 10, expiration_tracked=True),
                self.spec(self.masks, 20, kind="MEASUREMENT", unit="psi", measurement_rules=rules),
            ]
        )
        by_item = {r["item_id"]: r for r in self.rows()}
        suction, gauge = by_item[str(self.suction.pk)], by_item[str(self.masks.pk)]
        self.assertEqual((suction["expiration_tracked"], suction["date_in_use"]), (True, None))
        self.assertEqual((gauge["expiration_tracked"], gauge["measurement_rules"]), (False, rules))
        self.record(self.suction, actor=self.supervisor, expiration_date="2199-03-31")
        found = next(r for r in self.rows() if r["item_id"] == str(self.suction.pk))["date_in_use"]
        self.assertEqual((found["expires_on"], found["expired"]), ("2199-03-31", False))
        self.assertEqual(found["read_by"], [self.supervisor.display_name])

    def test_the_newest_check_is_reported_even_when_it_is_a_pass(self):
        before = next(r for r in self.rows() if r["item_id"] == str(self.suction.pk))
        self.assertIsNone(before["latest_check_id"])
        recorded = self.record(self.suction, actor=self.supervisor)
        after = next(r for r in self.rows() if r["item_id"] == str(self.suction.pk))
        self.assertEqual(after["latest_check_id"], recorded.body["check_id"])
        self.assertEqual(after["latest_check_outcome"], "PASSED")
        self.assertEqual(after["latest_check_by"], self.supervisor.display_name)
        self.assertEqual(after["item_attention"], "CLEAR")
        self.assertIsNone(after["attention_check_id"])  # only a red check is named there
        self.assertTrue(after["latest_check_at"].endswith("Z"))

    def test_rows_carry_when_the_shown_obligation_was_satisfied(self):
        # Issue #140: the screen marks the newest check only if it is no older than this. When
        # it is set is covered by cya.attention.tests.test_checklist; here, the API field.
        row = next(r for r in self.rows() if r["item_id"] == str(self.suction.pk))
        self.assertIn("obligation_completed_at", row)
        self.assertNotEqual(row["obligation_state"], "SATISFIED")
        self.assertIsNone(row["obligation_completed_at"])

    def test_a_check_recorded_through_the_basis_the_screen_sends_commits_without_a_warning(self):
        self.record(self.suction, actor=self.supervisor)
        shown = next(r for r in self.rows() if r["item_id"] == str(self.suction.pk))
        response = self.post(
            "/api/v1/checks",
            {
                "operation_id": str(uuid4()),
                "vehicle_id": str(self.vehicle.pk),
                "item_id": shown["item_id"],
                "checklist_version_id": shown["checklist_version_id"],
                "purpose": "ROUTINE",
                "outcome": "PASSED",
                "basis_check_id": shown["latest_check_id"],
            },
        )
        self.assertEqual(response.status_code, 201, response.content)

    def test_a_stale_basis_gets_the_conflict_warning_the_dialog_shows(self):
        shown = next(r for r in self.rows() if r["item_id"] == str(self.suction.pk))
        newer = self.record(self.suction, actor=self.supervisor)
        response = self.post(
            "/api/v1/checks",
            {
                "operation_id": str(uuid4()),
                "vehicle_id": str(self.vehicle.pk),
                "item_id": shown["item_id"],
                "checklist_version_id": shown["checklist_version_id"],
                "purpose": "ROUTINE",
                "outcome": "PASSED",
                "basis_check_id": shown["latest_check_id"],
            },
        )
        body = response.json()
        self.assertEqual((response.status_code, body["status"]), (409, "CONFLICT"))
        self.assertEqual(body["newest_check"]["check_id"], newer.body["check_id"])
        self.assertEqual(
            body["newest_check"]["actor"]["display_name"], self.supervisor.display_name
        )

    def test_proceeding_from_the_warning_alone_records_both_checks(self):
        # The dialog keeps its row even if a reload drops it from the list, so the proceed is
        # built from what the warning named: its newest check is both basis and acknowledgement.
        shown = next(r for r in self.rows() if r["item_id"] == str(self.suction.pk))
        newer = self.record(self.suction, actor=self.supervisor)
        newest_id = newer.body["check_id"]
        body = {
            "vehicle_id": str(self.vehicle.pk),
            "item_id": shown["item_id"],
            "checklist_version_id": shown["checklist_version_id"],
            "purpose": "ROUTINE",
            "outcome": "PASSED",
            "basis_check_id": shown["latest_check_id"],
        }
        first = self.post("/api/v1/checks", {**body, "operation_id": str(uuid4())})
        self.assertEqual(first.status_code, 409)
        self.assertEqual(first.json()["newest_check"]["check_id"], newest_id)
        proceed = self.post(
            "/api/v1/checks",
            {
                **body,
                "operation_id": str(uuid4()),
                "basis_check_id": newest_id,
                "acknowledges_check_id": newest_id,
            },
        )
        self.assertEqual(proceed.status_code, 201, proceed.content)
        latest = next(r for r in self.rows() if r["item_id"] == str(self.suction.pk))
        self.assertEqual(latest["latest_check_id"], proceed.json()["result"]["check_id"])
