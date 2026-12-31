"""Offline HTTP/markup coverage for the issue 86 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/86) workflow shells and real command paths."""

from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection
from django.test import Client, SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.html import strip_tags

from cya.accounts.models import Organization
from cya.accounts.returns import sign_in_location
from cya.checklists.models import Vehicle
from cya.checks.commands import invalidate_chain
from cya.checks.models import CheckRecord
from cya.deficiencies.commands import (
    assign_deficiency,
    regrade_severity,
    set_deadline,
    start_work,
)
from cya.deficiencies.dependency import (
    add_progress_note,
    end_dependency,
    enter_dependency,
    revise_dependency,
)
from cya.deficiencies.extensions import decide_extension, request_extension
from cya.deficiencies.models import Deficiency, DeficiencyEvent, DeficiencyProjection
from cya.inspections.tests.test_crew_ui import CrewUiCase
from cya.inspections.workflow_views import severity_filter_options
from cya.inspections.workflows import bounded


class WorkflowUiTests(CrewUiCase):
    def history(self, **params):
        return self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/check-history/", params)

    def test_routine_check_history_uses_station_local_time_without_seconds(self):
        self.org.station_zone = "America/New_York"
        self.org.save(update_fields=["station_zone"])
        self.record(self.suction)
        page = self.history()
        self.assertEqual(page.status_code, 200)
        shown = strip_tags(page.content.decode())
        self.assertRegex(shown, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
        self.assertNotRegex(shown, r"\(-0[45]00\)")  # station time, no offset (issue #235 C1)
        self.assertNotRegex(shown, r"\b\d{2}:\d{2}:\d{2}\b")

    def test_check_history_is_compact_filterable_and_detail_returns_to_the_chain(self):
        passed = self.record(self.suction, actor=self.user).body["check_id"]
        failed = self.failed(self.siren, actor=self.crew).body["check_id"]
        listing = self.history()
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.context["checks"]), 2)
        self.assertNotIn('data-kind="correction"', listing.content.decode())
        self.assertContains(listing, "Filter history")

        filtered = self.history(outcome="FAILED", actor=str(self.crew.pk))
        self.assertEqual(filtered.context["page"]["total"], 1)
        self.assertEqual(str(filtered.context["checks"][0]["record"].pk), failed)
        self.assertEqual(self.history(q="suction").context["page"]["total"], 1)
        day = timezone.localtime(CheckRecord.objects.get(pk=passed).recorded_at).date().isoformat()
        self.assertEqual(self.history(after=day, before=day).context["page"]["total"], 2)
        self.assertTrue(self.history(after="not-a-date").context["filter_errors"])

        detail = self.history(check=passed, outcome="PASSED", history_page="1")
        self.assertTrue(detail.context["detail"])
        self.assertContains(detail, "Full check history")
        self.assertContains(
            detail, f"history_page=1#check-{detail.context['checks'][0]['record'].root_check_id}"
        )

    def test_check_history_rejects_malformed_filters_and_hides_actions_on_list(self):
        check_id = self.failed(actor=self.crew).body["check_id"]
        listing = self.history(q=["one", "two"])
        self.assertEqual(listing.status_code, 200)
        self.assertTrue(listing.context["filter_errors"])
        self.assertEqual(listing.context["page"]["total"], 0)
        self.assertNotIn('data-kind="correction"', listing.content.decode())
        self.assertNotIn('data-kind="explanation"', listing.content.decode())

        unauthorized = self.history(check=check_id)
        self.assertFalse(unauthorized.context["checks"][0]["can_correct"])
        self.assertNotIn('data-kind="correction"', unauthorized.content.decode())
        self.assertEqual(self.history(check="not-a-uuid").status_code, 404)

    def test_history_shows_dates_and_choices_and_a_correction_asks_for_them(self):
        choices = [{"label": "1/2", "value": "0.5"}, {"label": "5/8", "value": "0.625"}]
        self.version_id = self.published_version(
            [
                self.spec(self.suction, 10, expiration_tracked=True),
                self.spec(
                    self.masks,
                    20,
                    kind="MEASUREMENT",
                    unit="tanks",
                    measurement_rules={
                        "lowest": {"value": "0.5", "inclusive": False},
                        "choices": choices,
                    },
                ),
            ]
        )
        dated = self.failed(self.suction, actor=self.user, expiration_date="2020-01-31")
        fuel = self.failed(
            self.masks, actor=self.user, measurement={"value": "0.5", "unit": "tanks"}
        )
        listing = self.history()
        self.assertContains(listing, "2020-01-31")
        self.assertContains(listing, "1/2 (0.5 tanks)")
        form = self.history(check=dated.body["check_id"])
        self.assertContains(form, 'name="expiration_date" type="date"')
        form = self.history(check=fuel.body["check_id"])
        self.assertContains(form, '<option value="0.5" selected>1/2</option>', html=True)
        self.assertContains(form, "More than 0.5 tanks")
        kept = self.correction(dated.body["check_id"])
        self.assertEqual(kept.status_code, 422, "the expired date is kept, so it cannot pass")
        fixed = self.correction(dated.body["check_id"], expiration_date="2199-03-31")
        self.assertEqual(fixed.status_code, 201, fixed.content)

    def test_check_history_list_query_count_does_not_grow_per_chain(self):
        self.record(self.suction)
        with CaptureQueriesContext(connection) as few_queries:
            self.assertEqual(self.history().status_code, 200)
        for _ in range(5):
            self.record(self.suction)
        with CaptureQueriesContext(connection) as more_queries:
            self.assertEqual(self.history().status_code, 200)
        self.assertEqual(len(few_queries), len(more_queries))

    def report_page(self):
        return self.client.get(f"/inspection/vehicles/{self.vehicle.pk}/problems/new/")

    def correction(self, check_id, **extra):
        return self.post(
            f"/api/v1/checks/{check_id}/corrections",
            {
                "operation_id": str(uuid4()),
                "expected_tip_check_id": check_id,
                "outcome": "PASSED",
                **extra,
            },
        )

    def test_new_pages_require_sign_in_and_current_roles(self):
        urls = (
            "/problems/",
            f"/problems/{uuid4()}/",
            f"/inspection/vehicles/{self.vehicle.pk}/check-history/",
            f"/inspection/vehicles/{self.vehicle.pk}/problems/new/",
        )
        for url in urls:
            response = Client().get(url)
            self.assertEqual(
                (response.status_code, response["Location"]), (302, sign_in_location(url))
            )
            with override_settings(CYA_ROLE_LOOKUP=None):
                self.assertEqual(self.client.get(url).status_code, 403)

    def test_foreign_unknown_and_malformed_resources_are_not_disclosed(self):
        other = Organization.objects.create(name="Synthetic other", station_zone="UTC")
        vehicle = Vehicle.objects.create(organization=other, display_name="Synthetic elsewhere")
        for value in (str(vehicle.pk), str(uuid4()), "not-a-uuid"):
            self.assertEqual(
                self.client.get(f"/inspection/vehicles/{value}/check-history/").status_code, 404
            )
            self.assertEqual(
                self.client.get(f"/inspection/vehicles/{value}/problems/new/").status_code, 404
            )
        for value in (str(uuid4()), "not-a-uuid"):
            self.assertEqual(self.client.get(f"/problems/{value}/").status_code, 404)

    def test_report_page_shows_scope_choices_severity_criteria_and_no_automatic_link(self):
        response = self.report_page()
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(str(self.suction.pk), html)
        self.assertIn(str(self.cabinet.pk), html)
        self.assertIn(str(self.system.pk), html)
        for level in response.context["options"]["severities"]:
            self.assertIn(level["label"], html)
            self.assertIn(level["description"], html)
        self.assertIn("Choose an item, kit, compartment, or vehicle system", html)
        self.assertIn('name="related_deficiency_ids" multiple', html)
        self.assertIn("not merge or close", html)

    def test_report_form_payload_commits_once_and_read_views_show_the_report(self):
        operation = str(uuid4())
        body = {
            "operation_id": operation,
            "vehicle_id": str(self.vehicle.pk),
            "target": {"item_id": str(self.suction.pk)},
            **self.new_fields(),
        }
        first = self.post("/api/v1/deficiencies", body)
        self.assertEqual(first.status_code, 201, first.content)
        replay = self.post("/api/v1/deficiencies", body)
        self.assertEqual(replay.json()["result"], first.json()["result"])
        self.assertEqual(Deficiency.objects.count(), 1)
        pk = first.json()["result"]["deficiency_id"]
        detail = self.client.get(f"/problems/{pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'aria-current="page"')
        self.assertEqual(
            next(item for item in detail.context["cya_menu"] if item["current"])["key"],
            "deficiencies",
        )
        self.assertIn("Open", detail.content.decode())
        self.assertIn(self.user.display_name, detail.content.decode())
        self.assertIn(f"/problems/{pk}/", self.client.get("/problems/").content.decode())

    def test_own_correction_is_distinct_from_repair_and_other_users_get_fresh_check_path(self):
        own = self.failed(actor=self.user).body["check_id"]
        other = self.record(self.siren, actor=self.crew).body["check_id"]
        page = self.history()
        self.assertNotIn('data-kind="correction"', page.content.decode())
        own_detail = self.history(check=own)
        other_detail = self.history(check=other)
        self.assertTrue(own_detail.context["checks"][0]["can_correct"])
        self.assertFalse(own_detail.context["checks"][0]["can_invalidate"])
        self.assertFalse(other_detail.context["checks"][0]["can_correct"])
        self.assertFalse(other_detail.context["checks"][0]["can_invalidate"])
        self.assertIn("not repair or verification", own_detail.content.decode())
        self.assertIn("Record a new check", page.content.decode())
        denied = self.correction(other)
        self.assertEqual((denied.status_code, denied.json()["code"]), (403, "AUTHOR_REQUIRED"))

    def test_correction_keeps_original_and_displays_reported_in_error_history(self):
        first = self.failed(actor=self.user)
        check_id, deficiency_id = first.body["check_id"], first.body["deficiency_ids"][0]
        corrected = self.correction(check_id)
        self.assertEqual(corrected.status_code, 201, corrected.content)
        rows = self.history(check=check_id).context["checks"]
        self.assertEqual({r["state"] for r in rows}, {"Effective", "Superseded"})
        self.assertEqual(CheckRecord.objects.get(pk=check_id).outcome, "FAILED")
        detail = self.client.get(f"/problems/{deficiency_id}/").content.decode()
        self.assertIn("Reported in Error", detail)
        self.assertIn("Reported", detail)  # the original creation event remains visible
        self.assertNotIn("REPORTED", detail)
        self.assertEqual(DeficiencyEvent.objects.filter(deficiency_id=deficiency_id).count(), 2)

    def test_lifecycle_history_labels_keep_notice_cancellation_and_reopening_distinct(self):
        first = self.failed(actor=self.user)
        pk = first.body["deficiency_ids"][0]
        second = self.failed(self.siren, actor=self.user, deficiency={"existing_id": pk})
        self.assertEqual(self.correction(first.body["check_id"]).status_code, 201)
        self.assertEqual(self.correction(second.body["check_id"]).status_code, 201)
        invalidate_chain(
            check_id=second.body["check_id"],
            explanation="Synthetic invalidation.",
            **self.context(self.admin),
        )
        response = self.client.get(f"/problems/{pk}/")
        self.assertEqual(response.status_code, 200)
        labels = [event.type_label for event in response.context["events"]]
        self.assertEqual(
            labels,
            [
                "Reported",
                "Entry corrected — supervisor review needed",
                "Reported in Error",
                "Reopened",
            ],
        )
        self.assertEqual(
            [event.status_label for event in response.context["events"]],
            ["Open", "Open", "Reported in Error", "Open"],
        )
        for label in labels:
            self.assertContains(response, label)
        for raw_type in ("REPORTED", "CORRECTION_NOTICE", "REPORTED_IN_ERROR", "REOPENED"):
            self.assertNotContains(response, raw_type)

    def test_assignment_and_work_events_have_readable_labels(self):
        pk = self.failed(actor=self.user).body["deficiency_ids"][0]

        def newest():
            return str(DeficiencyEvent.objects.filter(deficiency_id=pk).latest("sequence").pk)

        assign_deficiency(
            deficiency_id=pk,
            assignee_id=str(self.user.pk),
            expected_event_id=newest(),
            **self.context(self.admin),
        )
        set_deadline(
            deficiency_id=pk,
            deadline=timezone.now() + timedelta(days=2),
            expected_event_id=newest(),
            **self.context(self.admin),
        )
        start_work(deficiency_id=pk, expected_event_id=newest(), **self.context(self.admin))
        response = self.client.get(f"/problems/{pk}/")
        self.assertEqual(
            [(e.type_label, e.status_label) for e in response.context["events"]],
            [
                ("Reported", "Open"),
                ("Assigned", "Open"),
                ("Deadline set", "Open"),
                ("Work started", "In Progress"),
            ],
        )
        for raw_type in ("ASSIGNED", "DEADLINE_SET", "WORK_STARTED"):
            self.assertNotContains(response, raw_type)
        self.assertContains(response, "Record repair")
        correction = self.post(
            f"/api/v1/deficiencies/{pk}/corrections",
            {
                "operation_id": str(uuid4()),
                "expected_event_id": newest(),
            },
        )
        self.assertEqual(correction.status_code, 201, correction.content)
        self.assertEqual(correction.json()["result"]["status"], "PENDING_VERIFICATION")
        updated = self.client.get(f"/problems/{pk}/")
        self.assertContains(updated, "Repair recorded")
        self.assertNotContains(updated, "Record repair")

    def test_dependency_and_progress_note_events_have_readable_labels_and_show_their_text(self):
        pk = self.failed(actor=self.user).body["deficiency_ids"][0]

        def newest():
            return str(DeficiencyEvent.objects.filter(deficiency_id=pk).latest("sequence").pk)

        def call(command, **extra):
            return command(
                deficiency_id=pk,
                expected_event_id=newest(),
                **extra,
                **self.context(self.admin),
            )

        call(enter_dependency, explanation="Synthetic: waiting for the vendor.")
        call(revise_dependency, explanation="Synthetic: vendor changed the date.")
        call(add_progress_note, note="Synthetic: the part was ordered.")
        call(end_dependency)
        response = self.client.get(f"/problems/{pk}/")
        self.assertEqual(
            [(e.type_label, e.status_label) for e in response.context["events"]][1:],
            [
                ("Awaiting external dependency", "Awaiting External Dependency"),
                ("Dependency updated", "Awaiting External Dependency"),
                ("Progress note", "Awaiting External Dependency"),
                ("Dependency ended", "Open"),
            ],
        )
        self.assertContains(response, "Synthetic: the part was ordered.")
        for raw_type in (
            "DEPENDENCY_ENTERED",
            "DEPENDENCY_REVISED",
            "DEPENDENCY_ENDED",
            "PROGRESS_NOTE",
        ):
            self.assertNotContains(response, raw_type)

    def test_extension_events_have_readable_labels_and_hide_the_raw_types(self):
        pk = self.failed(actor=self.user).body["deficiency_ids"][0]

        def newest():
            return str(DeficiencyEvent.objects.filter(deficiency_id=pk).latest("sequence").pk)

        def context():
            return {"deficiency_id": pk, "expected_event_id": newest(), **self.context(self.admin)}

        set_deadline(deadline=timezone.now() + timedelta(days=2), **context())
        asked = request_extension(
            reason="Synthetic: the part is late.",
            proposed_deadline=timezone.now() + timedelta(days=5),
            **context(),
        )
        decide_extension(
            request_event_id=asked.body["event_id"],
            decision="DENIED",
            explanation="Synthetic: not needed.",
            **context(),
        )
        response = self.client.get(f"/problems/{pk}/")
        self.assertEqual(
            [e.type_label for e in response.context["events"]][-2:],
            ["Extension requested", "Extension decided"],
        )
        for raw_type in ("EXTENSION_REQUESTED", "EXTENSION_DECIDED"):
            self.assertNotContains(response, raw_type)

    def test_admin_invalidation_controls_follow_roles_and_mandatory_explanation(self):
        root = self.failed(actor=self.crew).body["check_id"]
        endpoint = f"/api/v1/checks/{root}/invalidations"
        denied = self.post(
            endpoint, {"operation_id": str(uuid4()), "explanation": "Synthetic reason."}
        )
        self.assertEqual(denied.status_code, 403)
        self.grant(self.user, "ADMINISTRATOR")
        self.assertTrue(self.history(check=root).context["checks"][0]["can_invalidate"])
        missing = self.post(endpoint, {"operation_id": str(uuid4()), "explanation": ""})
        self.assertEqual(missing.status_code, 422)
        accepted = self.post(
            endpoint, {"operation_id": str(uuid4()), "explanation": "Synthetic reason."}
        )
        self.assertEqual(accepted.status_code, 201, accepted.content)
        self.assertEqual(self.history(check=root).context["checks"][0]["state"], "Invalidated")
        self.assertEqual(DeficiencyProjection.objects.get().status, "OPEN")

    def test_unable_completion_is_distinct_from_pass_and_does_not_close_deficiency(self):
        self.clock.set(self.at(hours=5, minutes=30))
        self.grant(self.user, "SUPERVISOR")
        unable = self.failed(
            actor=self.user,
            outcome="UNABLE_TO_INSPECT",
            explanation="Synthetic access restriction.",
        )
        control = self.history(check=unable.body["check_id"]).context["checks"][0]["obligations"][0]
        self.assertTrue(control["can_complete"])
        body = {
            "operation_id": str(uuid4()),
            "check_id": unable.body["check_id"],
            "explanation": "Synthetic supervisor review.",
        }
        completed = self.post(control["complete_url"], body)
        self.assertEqual(completed.status_code, 201, completed.content)
        history = self.history(check=unable.body["check_id"])
        self.assertIn("Completed by supervisor — unable to inspect", history.content.decode())
        self.assertIn("self-completed", history.content.decode())
        self.assertFalse(history.context["checks"][0]["obligations"][0]["can_complete"])
        self.assertEqual(DeficiencyProjection.objects.get().status, "OPEN")
        checklist = self.client.get(f"/api/v1/vehicles/{self.vehicle.pk}/checklist").json()
        row = next(r for r in checklist["items"] if r["item_id"] == str(self.suction.pk))
        self.assertEqual(row["obligation_outcome"], "SUPERVISOR_COMPLETED")
        self.grant(self.user, "ADMINISTRATOR")
        control = self.history(check=unable.body["check_id"]).context["checks"][0]["obligations"][0]
        invalidated = self.post(
            control["invalidate_url"],
            {
                "operation_id": str(uuid4()),
                "explanation": "Synthetic determination invalidation.",
            },
        )
        self.assertEqual(invalidated.status_code, 201, invalidated.content)
        history = self.history(check=unable.body["check_id"])
        events = self.history(check=unable.body["check_id"]).context["checks"][0]["obligations"][0][
            "history"
        ]
        self.assertEqual(
            [event.determination_type for event in events], ["SUPERVISOR_COMPLETED", "INVALIDATED"]
        )
        self.assertIn("Completed by supervisor — unable to inspect", history.content.decode())
        self.assertEqual(DeficiencyProjection.objects.get().status, "OPEN")

    def test_crew_cannot_complete_an_unable_check_even_with_a_manual_post(self):
        self.clock.set(self.at(hours=5, minutes=30))
        unable = self.failed(
            actor=self.user, outcome="UNABLE_TO_INSPECT", explanation="Synthetic restriction."
        )
        control = self.history(check=unable.body["check_id"]).context["checks"][0]["obligations"][0]
        self.assertFalse(control["can_complete"])
        response = self.post(
            control["complete_url"],
            {
                "operation_id": str(uuid4()),
                "check_id": unable.body["check_id"],
                "explanation": "Synthetic review.",
            },
        )
        self.assertEqual((response.status_code, response.json()["code"]), (403, "FORBIDDEN"))

    def test_links_are_explicit_reversible_and_do_not_change_status(self):
        first = self.failed(actor=self.user).body["deficiency_ids"][0]
        second = self.failed(
            self.siren, actor=self.user, create=self.new_fields(summary="Synthetic related report")
        ).body["deficiency_ids"][0]
        url = f"/api/v1/deficiencies/{first}/links"
        linked = self.post(url, {"operation_id": str(uuid4()), "related_deficiency_id": second})
        self.assertEqual(linked.status_code, 201, linked.content)
        detail = self.client.get(f"/problems/{first}/")
        self.assertEqual([str(r.pk) for r in detail.context["related"]], [second])
        removed = self.post(
            f"/api/v1/deficiencies/{first}/link-removals",
            {"operation_id": str(uuid4()), "related_deficiency_id": second},
        )
        self.assertEqual(removed.status_code, 201, removed.content)
        self.assertEqual(self.client.get(f"/problems/{first}/").context["related"], [])
        self.assertEqual(
            set(DeficiencyProjection.objects.values_list("status", flat=True)), {"OPEN"}
        )

    def test_a_re_grade_shows_in_the_list_and_detail_and_is_labelled_in_the_history(self):
        pk = self.failed(actor=self.user).body["deficiency_ids"][0]  # reported as High
        before = self.client.get(f"/problems/{pk}/").content.decode()
        self.assertIn("High", before)
        regrade_severity(
            deficiency_id=pk,
            severity="LOW",
            explanation="Synthetic reason for the new grade.",
            expected_event_id=DeficiencyEvent.objects.filter(deficiency_id=pk)
            .latest("sequence")
            .pk,
            **self.context(self.supervisor),
        )
        detail = self.client.get(f"/problems/{pk}/").content.decode()
        listing_response = self.client.get("/problems/")
        listing = listing_response.content.decode()
        self.assertIn("Low", detail)
        self.assertNotIn("SEVERITY_CHANGED", detail)
        self.assertIn("Severity changed", detail)
        self.assertIn("Low", listing)
        row = next(
            row
            for row in listing_response.context["page"]["rows"]
            if str(row.deficiency_id) == str(pk)
        )
        self.assertEqual(row.severity_version.code, "LOW")

    def test_inactive_vehicle_history_remains_readable(self):
        self.record(actor=self.user)
        Vehicle.objects.filter(pk=self.vehicle.pk).update(active=False)
        self.assertEqual(self.history().status_code, 200)
        self.assertEqual(self.report_page().status_code, 404)

    def test_kit_instance_and_escaping_are_retained_in_history(self):
        self.failed(
            self.kit_item,
            actor=self.user,
            kit_id=self.reference,
            create=self.new_fields(summary="<script>Synthetic</script>"),
        )
        html = self.history().content.decode()
        self.assertIn("Reference", html)
        pk = Deficiency.objects.get().pk
        detail = self.client.get(f"/problems/{pk}/").content.decode()
        self.assertIn("&lt;script&gt;Synthetic&lt;/script&gt;", detail)
        self.assertNotIn("<script>Synthetic</script>", detail)

    def test_failed_check_label_is_not_a_pass_and_attention_stays_red(self):
        self.clock.set(self.at(hours=5, minutes=30))
        self.failed(actor=self.user)
        data = self.client.get(f"/api/v1/vehicles/{self.vehicle.pk}/checklist").json()
        row = next(r for r in data["items"] if r["item_id"] == str(self.suction.pk))
        self.assertEqual(
            (row["obligation_outcome"], row["item_attention"]), ("FAILED", "ATTENTION")
        )
        self.assertIn("Inspected — failed", self.history().content.decode())

    def test_session_includes_report_choices_and_matching_links(self):
        session = self.open().json()["result"]["session_id"]
        response = self.client.get(f"/inspection/sessions/{session}/")
        html = response.content.decode()
        self.assertIn('id="outcome-dialog"', html)
        self.assertIn("Severity — choose using these criteria", html)
        self.assertEqual(
            self.config(response)["urls"]["suggestions"], "/api/v1/deficiencies/suggestions"
        )
        self.assertIn("DEFICIENCY", self.config(response)["urls"]["deficiency_detail"])

    def test_unavailable_evidence_is_503_and_report_options_fail_visibly(self):
        with mock.patch(
            "cya.inspections.workflow_views.check_history",
            side_effect=ValueError("Synthetic invalid history"),
        ):
            response = self.history()
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "History temporarily unavailable", status_code=503)
        self.assertIn("could not be loaded completely", response.content.decode())
        self.assertNotIn("Synthetic invalid history", response.content.decode())
        session = self.open().json()["result"]["session_id"]
        with mock.patch(
            "cya.inspections.views.report_options",
            side_effect=DatabaseError("Synthetic unavailable"),
        ):
            response = self.client.get(f"/inspection/sessions/{session}/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Report choices could not be loaded", response.content.decode())
        self.failed(actor=self.user)
        with self.assertRaises(ValueError):
            bounded(DeficiencyProjection.objects.all(), limit=0)

    def test_report_configuration_failure_has_a_reporting_title_and_safe_503(self):
        for error in (ValueError, DatabaseError):
            with (
                self.subTest(error=error.__name__),
                mock.patch(
                    "cya.inspections.workflow_views.report_options",
                    side_effect=error("Synthetic unavailable configuration"),
                ),
                self.assertLogs("cya.inspections.workflow_views", level="ERROR") as logs,
            ):
                response = self.report_page()
            self.assertContains(response, "Reporting temporarily unavailable", status_code=503)
            self.assertContains(
                response, "This report form could not be loaded completely", status_code=503
            )
            self.assertNotContains(response, "History temporarily unavailable", status_code=503)
            self.assertNotContains(response, "Synthetic unavailable configuration", status_code=503)
            self.assertNotIn("Synthetic unavailable configuration", " ".join(logs.output))


class DeficiencyListTests(CrewUiCase):
    def create_deficiency(self, *, vehicle=None, summary="Synthetic list case", severity="HIGH"):
        result = self.failed(
            actor=self.user,
            vehicle=vehicle,
            create=self.new_fields(summary=summary, severity=severity),
        )
        return result.body["deficiency_ids"][0], result.body["check_id"]

    @staticmethod
    def latest_event(deficiency_id):
        return str(
            DeficiencyEvent.objects.filter(deficiency_id=deficiency_id).latest("sequence").pk
        )

    def test_a_filtered_list_names_its_results_and_focuses_them(self):
        # Issue #235 A4: the reload after Apply says what it found, in the title and in focus.
        self.create_deficiency(summary="Synthetic focus pump")
        plain = self.client.get("/problems/")
        self.assertEqual(plain.context["title"], "Problems")
        self.assertNotContains(plain, 'tabindex="-1" data-focus-on-load')
        filtered = self.client.get("/problems/", {"q": "focus pump", "status": "active"})
        self.assertContains(filtered, "<title>Problems (1 matching) - Check Your Ambulance</title>")
        self.assertContains(
            filtered,
            '<p class="deficiency-results-count" tabindex="-1" data-focus-on-load>'
            "1 matching problem; showing 1 on this page.</p>",
            html=True,
        )
        refused = self.client.get("/problems/", {"severity": "NOT-A-LEVEL"})
        self.assertContains(
            refused,
            '<p class="notice" role="alert" tabindex="-1" data-focus-on-load>'
            "Choose a configured severity.</p>",
            html=True,
        )
        self.assertEqual(refused.content.decode().count('tabindex="-1" data-focus-on-load'), 1)

    def test_counts_use_the_singular_for_one(self):
        # Found in the issue #235 deployed check: "1 matching problems", "History (1 events)".
        first, _ = self.create_deficiency(summary="Synthetic count one")
        detail = self.client.get(f"/problems/{first}/")
        self.assertContains(detail, "<summary>History (1 event)</summary>", html=True)
        one = self.client.get("/problems/", {"q": "Synthetic count", "status": "active"})
        self.assertContains(one, "1 matching problem; showing 1 on this page.")
        self.create_deficiency(summary="Synthetic count two")
        two = self.client.get("/problems/", {"q": "Synthetic count", "status": "active"})
        self.assertContains(two, "2 matching problems; showing 2 on this page.")

    def test_default_is_active_and_history_includes_reported_in_error(self):
        deficiency_id, check_id = self.create_deficiency(summary="Synthetic corrected pump")
        self.assertContains(self.client.get("/problems/"), "Synthetic corrected pump")
        corrected = self.post(
            f"/api/v1/checks/{check_id}/corrections",
            {
                "operation_id": str(uuid4()),
                "expected_tip_check_id": check_id,
                "outcome": "PASSED",
            },
        )
        self.assertEqual(corrected.status_code, 201, corrected.content)
        active = self.client.get("/problems/")
        self.assertNotContains(active, "Synthetic corrected pump")
        self.assertContains(active, "Outstanding only")
        history = self.client.get("/problems/", {"status": "all"})
        self.assertContains(history, "Synthetic corrected pump")
        self.assertContains(history, "Reported in Error")
        self.assertEqual(history.context["page"]["total"], 1)
        selected = self.client.get("/problems/", {"status": "REPORTED_IN_ERROR"})
        self.assertEqual(selected.context["page"]["total"], 1)
        self.assertEqual(str(selected.context["page"]["rows"][0].deficiency_id), str(deficiency_id))

    def test_text_vehicle_severity_assignee_and_overdue_filters_narrow_results(self):
        self.bind(vehicle=self.vehicles[1], reconcile=False)
        target, _check = self.create_deficiency(
            vehicle=self.vehicles[1], summary="Synthetic pump 100%_ready", severity="HIGH"
        )
        other, _check = self.create_deficiency(summary="Synthetic pump other", severity="MEDIUM")
        self.vehicles[1].number = "R-204"
        self.vehicles[1].save(update_fields=["number"])
        assign_deficiency(
            deficiency_id=target,
            assignee_id=str(self.supervisor.pk),
            expected_event_id=self.latest_event(target),
            **self.context(self.admin),
        )
        filtered = self.client.get(
            "/problems/",
            {
                "q": "%_",
                "vehicle": "R-204",
                "severity": "HIGH",
                "assignee": "User supervisor",
                "status": "active",
            },
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.context["page"]["total"], 1)
        self.assertEqual(str(filtered.context["page"]["rows"][0].deficiency_id), str(target))
        self.assertContains(filtered, '<option value="HIGH" selected>High</option>', html=True)
        self.assertContains(filtered, "Applied filters:")
        self.assertContains(filtered, "1 matching problem; showing 1")
        self.assertNotContains(filtered, "Synthetic pump other")

        no_match = self.client.get("/problems/", {"severity": "UNCONFIGURED"})
        self.assertEqual(no_match.context["page"]["total"], 0)
        self.assertContains(no_match, "Choose a configured severity.")
        self.assertContains(no_match, "No problems match these filters.")

        set_deadline(
            deficiency_id=other,
            deadline=self.now + timedelta(hours=1),
            expected_event_id=self.latest_event(other),
            **self.context(self.admin),
        )
        self.clock.set(self.now + timedelta(hours=2))
        late = self.client.get("/problems/", {"overdue": "1"})
        self.assertEqual(late.context["page"]["total"], 1)
        self.assertEqual(str(late.context["page"]["rows"][0].deficiency_id), str(other))

    def test_filter_suggestions_name_only_vehicles_and_assignees_on_visible_problems(self):
        # Issue #238: Problem text label, and suggestions drawn from this page's problems only.
        self.bind(vehicle=self.vehicles[1], reconcile=False)
        target, _check = self.create_deficiency(vehicle=self.vehicles[1], summary="Synthetic pump")
        assign_deficiency(
            deficiency_id=target,
            assignee_id=str(self.supervisor.pk),
            expected_event_id=self.latest_event(target),
            **self.context(self.admin),
        )
        page = self.client.get("/problems/")
        self.assertContains(
            page, '<label class="deficiency-filter-wide" for="deficiency-search">Problem text'
        )
        self.assertNotContains(page, "Search problem text")
        context = page.context
        expected_vehicles = sorted(
            set(
                DeficiencyProjection.objects.filter(organization=self.org).values_list(
                    "deficiency__vehicle__display_name", flat=True
                )
            )
        )
        self.assertEqual(context["filter_vehicle_suggestions"], expected_vehicles)
        self.assertIn(self.vehicles[1].display_name, expected_vehicles)
        self.assertEqual(context["filter_assignee_suggestions"], [self.supervisor.display_name])
        idle = [v.display_name for v in self.vehicles if v.display_name not in expected_vehicles]
        for name in idle:
            self.assertNotContains(
                page, f'<option value="{name}">', msg_prefix="no problems, no suggestion"
            )
        self.assertContains(page, 'list="deficiency-vehicle-suggestions"')
        self.assertContains(page, 'list="deficiency-assignee-suggestions"')
        self.assertContains(
            page, f'<option value="{self.supervisor.display_name}"></option>', html=False
        )

        # Applying a filter does not narrow the suggestions to the current results.
        narrowed = self.client.get("/problems/", {"q": "no such problem text"})
        self.assertEqual(narrowed.context["filter_vehicle_suggestions"], expected_vehicles)

    def test_overdue_filter_and_supervisor_queue_use_approved_governing_extension(self):
        extended, _check = self.create_deficiency(summary="Synthetic extended deadline case")
        overdue_id, _check = self.create_deficiency(summary="Synthetic overdue deadline case")
        for identity in (extended, overdue_id):
            set_deadline(
                deficiency_id=identity,
                deadline=self.now + timedelta(days=1),
                expected_event_id=self.latest_event(identity),
                **self.context(self.admin),
            )
        requested = request_extension(
            deficiency_id=extended,
            reason="Synthetic supplier delay.",
            proposed_deadline=self.now + timedelta(days=5),
            expected_event_id=self.latest_event(extended),
            **self.context(self.admin),
        )
        decide_extension(
            deficiency_id=extended,
            request_event_id=requested.body["event_id"],
            decision="APPROVED",
            explanation="Synthetic extension approved.",
            deadline=None,
            expected_event_id=self.latest_event(extended),
            **self.context(self.admin),
        )
        self.clock.set(self.now + timedelta(days=2))
        filtered = self.client.get("/problems/", {"overdue": "1"})
        self.assertEqual(filtered.context["page"]["total"], 1)
        self.assertEqual(str(filtered.context["page"]["rows"][0].deficiency_id), str(overdue_id))

        supervisor, user = self.harness.sign_in("extension-queue-supervisor")
        self.grant(user, "SUPERVISOR")
        queue_response = supervisor.get("/problems/queue/", {"overdue": "1"})
        overdue_group = next(
            group for group in queue_response.context["lists"] if group["heading"] == "Overdue"
        )
        self.assertEqual(overdue_group["page"]["total"], 1)
        self.assertEqual(str(overdue_group["page"]["rows"][0].deficiency_id), str(overdue_id))

    def test_invalid_filters_fail_closed_with_a_visible_message(self):
        self.create_deficiency()
        invalid = self.client.get("/problems/", {"status": "UNKNOWN"})
        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(invalid.context["page"]["total"], 0)
        self.assertContains(invalid, "Choose a valid problem status.")
        overlong = self.client.get("/problems/", {"q": "x" * 101})
        self.assertEqual(overlong.context["page"]["total"], 0)
        self.assertContains(overlong, "Filter text is limited to 100 characters.")
        bad_overdue = self.client.get("/problems/", {"overdue": "true-ish"})
        self.assertEqual(bad_overdue.context["page"]["total"], 0)
        self.assertContains(bad_overdue, "Choose a valid overdue filter value.")
        malformed_page = self.client.get("/problems/", {"results_page": "not-a-page"})
        self.assertEqual(malformed_page.status_code, 200)
        self.assertEqual(malformed_page.context["page"]["total"], 1)
        self.assertContains(malformed_page, "results-page link was invalid")
        out_of_range = self.client.get("/problems/", {"results_page": "99"})
        self.assertContains(out_of_range, "results-page link was out of range")

    def test_pagination_preserves_filters_and_uses_a_deterministic_order(self):
        identities = {
            self.create_deficiency(summary=f"Synthetic pagination marker {index}")[0]
            for index in range(3)
        }
        with mock.patch("cya.inspections.workflow_views.DEFICIENCY_PAGE_SIZE", 2):
            first = self.client.get("/problems/", {"q": "pagination marker"})
            first_ids = {str(row.deficiency_id) for row in first.context["page"]["rows"]}
            self.assertEqual(len(first_ids), 2)
            self.assertIn("q=pagination+marker", first.context["page"]["next_url"])
            self.assertIn("results_page=2", first.context["page"]["next_url"])
            second = self.client.get(first.context["page"]["next_url"])
            second_ids = {str(row.deficiency_id) for row in second.context["page"]["rows"]}
            self.assertEqual(first.context["page"]["total"], 3)
            self.assertEqual(second.context["page"]["total"], 3)
            self.assertEqual(first_ids | second_ids, {str(value) for value in identities})
            self.assertTrue(second.context["page"]["has_previous"])
            previous = self.client.get(second.context["page"]["previous_url"])
            self.assertEqual(
                {str(row.deficiency_id) for row in previous.context["page"]["rows"]}, first_ids
            )

    def test_list_and_queue_query_counts_do_not_grow_with_rows(self):
        for index in range(5):
            self.create_deficiency(summary=f"Synthetic query-count case {index}")

        def captured(path, client=None):
            with CaptureQueriesContext(connection) as queries:
                response = (client or self.client).get(path)
                self.assertEqual(response.status_code, 200)
            return len(queries)

        list_one = captured("/problems/")
        supervisor, _user = self.harness.sign_in("list-supervisor")
        self.grant(_user, "SUPERVISOR")
        queue_five = captured("/problems/queue/", supervisor)
        for index in range(5, 30):
            self.create_deficiency(summary=f"Synthetic query-count case {index}")
        self.assertEqual(captured("/problems/"), list_one)
        self.assertEqual(captured("/problems/queue/", supervisor), queue_five)


class SeverityFilterOptionTests(SimpleTestCase):
    """Issue #235 C4: filter labels show the code only where it tells two levels apart."""

    def level(self, code, label, active=True):
        return SimpleNamespace(code=code, label=label, active=active)

    def test_labels_drop_the_code_unless_labels_repeat(self):
        options = severity_filter_options(
            [
                self.level("CRITICAL", "Critical"),
                self.level("HIGH", "High"),
                self.level("MINOR", "Minor"),
                self.level("MINOR_OLD", "minor", active=False),
                self.level("COSMETIC", "Cosmetic", active=False),
            ]
        )
        self.assertEqual(
            options,
            [
                ("CRITICAL", "Critical"),
                ("HIGH", "High"),
                ("MINOR", "Minor (MINOR)"),
                ("MINOR_OLD", "minor (MINOR_OLD, retired)"),
                ("COSMETIC", "Cosmetic (retired)"),
            ],
        )
