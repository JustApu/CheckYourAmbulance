"""Every action of an asset's check page with the real commands behind it (EQC-7, issue #840)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import json
import re
from unittest import mock
from uuid import uuid4

from django.test import RequestFactory
from django.urls import reverse

from cya.equipment_maintenance import check_pages
from cya.equipment_maintenance.models import EquipmentChecklistVersionItem
from cya.equipment_maintenance.tests.test_check_pages import EquipmentCheckPageCase
from cya.vehicle_checks import facade as vehicle_checks


class CheckPageActionTests(EquipmentCheckPageCase):
    def setUp(self):
        super().setUp()
        self.publication = self.publish_checklist(
            [
                {
                    "name": "Power",
                    "instructions": "",
                    "kind": "condition",
                    "draft_item_id": str(uuid4()),
                }
            ]
        )
        self.version_id = self.publication.body["version_id"]
        self.item_id = str(
            EquipmentChecklistVersionItem.objects.get(version_id=self.version_id).item_id
        )

    def send(self, action, *, operation_id=None, user=None, as_json=True, **values):
        values = {"action": action, "operation_id": operation_id or str(uuid4()), **values}
        path = reverse("equipment-asset-check", args=[self.asset_id])
        request = (
            RequestFactory().post(path, json.dumps(values), content_type="application/json")
            if as_json
            else RequestFactory().post(path, values)
        )
        request.cya_user = user or self.crew
        return check_pages.asset_check(request, self.asset_id)

    def committed(self, action, **values):
        answer = self.send(action, **values)
        self.assertEqual(answer.status_code, 200, answer.content)
        return json.loads(answer.content)["result"]

    def record(self, session_id, **values):
        return {
            "session_id": session_id,
            "equipment_version_id": self.version_id,
            "item_id": self.item_id,
            "outcome": "PASSED",
            **values,
        }

    def recorded(self):
        return vehicle_checks.asset_check_page_history(
            str(self.org.pk), self.asset_id, [self.item_id]
        )[self.item_id]

    def test_each_action_is_committed(self):
        session_id = self.committed("start")["session_id"]
        check_id = self.committed("record", **self.record(session_id))["check_id"]
        corrected = self.committed(
            "correct",
            check_id=check_id,
            expected_tip_check_id=check_id,
            outcome="PASSED",
            explanation="Synthetic",
        )
        self.assertNotEqual(corrected["check_id"], check_id)
        self.committed("invalidate", user=self.admin, check_id=check_id, explanation="Synthetic")
        self.committed("end", session_id=session_id)
        self.committed("reopen", session_id=session_id)
        self.assertEqual([row["invalidated"] for row in self.recorded()], [True, True])

    def test_correction_result_choices_match_each_item_kind(self):
        publication = self.publish_checklist(
            [
                {
                    "name": "Condition",
                    "instructions": "",
                    "kind": "condition",
                    "draft_item_id": str(uuid4()),
                },
                {
                    "name": "Count",
                    "instructions": "",
                    "kind": "count",
                    "expected_count": 2,
                    "unit": "packs",
                    "draft_item_id": str(uuid4()),
                },
                {
                    "name": "Measurement",
                    "instructions": "",
                    "kind": "measurement",
                    "unit": "V",
                    "minimum": "1",
                    "maximum": "2",
                    "draft_item_id": str(uuid4()),
                },
                {
                    "name": "Unbounded measurement",
                    "instructions": "",
                    "kind": "measurement",
                    "unit": "V",
                    "draft_item_id": str(uuid4()),
                },
                {
                    "name": "Date",
                    "instructions": "",
                    "kind": "expiration_date",
                    "draft_item_id": str(uuid4()),
                },
            ],
            previous=self.publication,
        )
        session_id = self.committed("start")["session_id"]
        kinds = {
            "Condition": ("condition", {}),
            "Count": ("count", {"quantity": "2"}),
            "Measurement": ("measurement", {"measurement_value": "1.5"}),
            "Date": ("expiration_date", {"observed_date": "2999-01-01"}),
        }
        item_ids = {
            row.name: str(row.item_id)
            for row in EquipmentChecklistVersionItem.objects.filter(
                version_id=publication.body["version_id"]
            )
        }
        check_ids = {}
        for name, (kind, values) in kinds.items():
            response = self.send(
                "record",
                as_json=False,
                **self.record(
                    session_id,
                    equipment_version_id=publication.body["version_id"],
                    item_id=item_ids[name],
                    outcome="PASSED",
                    **values,
                ),
            )
            self.assertEqual(response.status_code, 302, response.content)
            history = vehicle_checks.asset_check_page_history(
                str(self.org.pk), self.asset_id, [item_ids[name]]
            )[item_ids[name]]
            check_ids[kind] = history[0]["id"]

        unbounded_item_id = str(
            EquipmentChecklistVersionItem.objects.get(
                version_id=publication.body["version_id"], name="Unbounded measurement"
            ).item_id
        )
        unbounded_response = self.send(
            "record",
            as_json=False,
            **self.record(
                session_id,
                equipment_version_id=publication.body["version_id"],
                item_id=unbounded_item_id,
                outcome="PASSED",
                measurement_value="1.5",
            ),
        )
        self.assertEqual(unbounded_response.status_code, 302, unbounded_response.content)
        unbounded_history = vehicle_checks.asset_check_page_history(
            str(self.org.pk), self.asset_id, [unbounded_item_id]
        )[unbounded_item_id]
        unbounded_check_id = unbounded_history[0]["id"]

        page = self.get(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]) + f"?session={session_id}",
            asset_id=self.asset_id,
        )
        self.assertContains(page, "Expected: at least 1 and at most 2 V.", count=1)
        html = page.content.decode()
        for kind, check_id in check_ids.items():
            match = re.search(
                rf'<select id="correct-outcome-{re.escape(check_id)}" name="outcome"'
                r"[^>]*>(.*?)</select>",
                html,
            )
            self.assertIsNotNone(match, f"missing correction result select for {kind}")
            if kind == "condition":
                self.assertNotIn("Determine result from corrected value", match.group(1))
                self.assertIn("Choose a result", match.group(1))
                self.assertIn("required", match.group(0))
            else:
                self.assertIn("Determine result from corrected value", match.group(1))
                self.assertNotIn("required", match.group(0))
        pattern = (
            rf'<select id="correct-outcome-{re.escape(unbounded_check_id)}" '
            'name="outcome"[^>]*>(.*?)</select>'
        )
        match = re.search(pattern, html)
        self.assertIsNotNone(match, "missing correction result select for unbounded measurement")
        self.assertNotIn("Determine result from corrected value", match.group(1))
        self.assertIn("Choose a result", match.group(1))
        self.assertIn("required", match.group(0))

    def test_the_same_request_again_is_answered_as_committed_and_recorded_once(self):
        """REC-4: what a retry sends after an answer was lost."""
        session_id = self.committed("start")["session_id"]
        again = {"operation_id": str(uuid4()), **self.record(session_id)}
        first = self.committed("record", **again)
        self.assertEqual(self.committed("record", **again)["check_id"], first["check_id"])
        self.assertEqual(len(self.recorded()), 1)

    def test_a_form_without_scripts_works_too(self):
        self.assertEqual(self.send("start", as_json=False).status_code, 302)

    def test_a_refused_form_keeps_entries_and_explains_the_missing_reason(self):
        session_id = self.committed("start")["session_id"]
        path = reverse("equipment-asset-check", args=[self.asset_id]) + f"?session={session_id}"
        values = {
            "action": "record",
            "operation_id": str(uuid4()),
            **self.record(session_id, outcome="FAILED", explanation=""),
            "summary": "Loose connector",
        }
        request = RequestFactory().post(path, values)
        request.cya_user = self.crew
        response = check_pages.asset_check(request, self.asset_id)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Choose a problem category", status_code=400)
        self.assertContains(
            response, 'name="summary" maxlength="200" value="Loose connector"', status_code=400
        )
        self.assertContains(response, "<details open>", status_code=400)

    def test_json_refusal_returns_the_specific_reason_code(self):
        session_id = self.committed("start")["session_id"]
        response = self.send(
            "record",
            **self.record(session_id, outcome="FAILED"),
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(json.loads(response.content)["code"], "MALFORMED_REQUEST")
        self.assertEqual(json.loads(response.content)["path"], "deficiency.create.category_id")
        self.assertIn("Choose a problem category", json.loads(response.content)["message"])

    def test_json_refusal_for_a_missing_existing_problem_is_specific(self):
        session_id = self.committed("start")["session_id"]
        response = self.send(
            "record",
            **self.record(
                session_id,
                outcome="FAILED",
                existing_deficiency_id=str(uuid4()),
            ),
        )
        self.assertEqual(response.status_code, 404)
        answer = json.loads(response.content)
        self.assertEqual(answer["code"], "NOT_FOUND")
        self.assertEqual(answer["path"], "deficiency.existing_id")
        self.assertIn("That problem is no longer available", answer["message"])

    def test_json_session_refusal_does_not_point_to_the_selected_problem(self):
        session_id = self.committed("start")["session_id"]
        with mock.patch.object(
            vehicle_checks,
            "record_asset_check_for_page",
            side_effect=vehicle_checks.SessionError("session is no longer open"),
        ):
            response = self.send(
                "record",
                **self.record(
                    session_id,
                    outcome="FAILED",
                    existing_deficiency_id=str(uuid4()),
                ),
            )
        self.assertEqual(response.status_code, 409)
        answer = json.loads(response.content)
        self.assertEqual(answer["code"], "SESSION_UNAVAILABLE")
        self.assertIsNone(answer["path"])

    def test_json_invalid_count_returns_the_real_observation_code_and_path(self):
        publication = self.publish_checklist(
            [
                {
                    "name": "Battery packs",
                    "instructions": "Count the packs.",
                    "kind": "count",
                    "expected_count": 2,
                    "unit": "packs",
                    "draft_item_id": str(uuid4()),
                }
            ],
            previous=self.publication,
            expected_revision=0,
        )
        session_id = self.committed("start")["session_id"]
        count_item_id = str(
            EquipmentChecklistVersionItem.objects.filter(version_id=publication.body["version_id"])
            .order_by("position")
            .first()
            .item_id
        )
        response = self.send(
            "record",
            **self.record(
                session_id,
                equipment_version_id=publication.body["version_id"],
                item_id=count_item_id,
                quantity="abc",
            ),
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content)["code"], "INVALID_OBSERVATION")
        self.assertEqual(json.loads(response.content)["path"], "quantity")

    def test_json_pass_with_a_short_count_returns_invalid_outcome(self):
        publication = self.publish_checklist(
            [
                {
                    "name": "Battery packs",
                    "instructions": "Count the packs.",
                    "kind": "count",
                    "expected_count": 2,
                    "unit": "packs",
                    "draft_item_id": str(uuid4()),
                }
            ],
            previous=self.publication,
            expected_revision=0,
        )
        session_id = self.committed("start")["session_id"]
        count_item_id = str(
            EquipmentChecklistVersionItem.objects.filter(version_id=publication.body["version_id"])
            .order_by("position")
            .first()
            .item_id
        )
        response = self.send(
            "record",
            **self.record(
                session_id,
                equipment_version_id=publication.body["version_id"],
                item_id=count_item_id,
                quantity="1",
            ),
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content)["code"], "INVALID_OUTCOME")
        self.assertEqual(json.loads(response.content)["path"], "outcome")

    def test_check_history_keeps_the_named_place_at_the_time(self):
        from cya.core import admin_pages
        from cya.maintenance import assets

        assets.move_equipment_asset(
            asset_id=self.asset_id,
            revision=1,
            place_kind="NAMED",
            place_name="North cabinet",
            **admin_pages.context_ids(self.admin),
        )
        session_id = self.committed("start")["session_id"]
        self.committed("record", **self.record(session_id))
        page = self.get(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]) + f"?session={session_id}",
            asset_id=self.asset_id,
        )
        self.assertContains(page, "Place then: North cabinet")

    def test_the_checker_sees_the_named_author_of_an_earlier_check(self):
        session_id = self.committed("start")["session_id"]
        self.committed("record", **self.record(session_id))
        page = self.get(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]) + f"?session={session_id}",
            asset_id=self.asset_id,
        )
        self.assertContains(page, "by " + self.crew.display_name)

    def test_count_form_shows_the_published_expected_count(self):
        self.publish_checklist(
            [
                {
                    "name": "Battery packs",
                    "instructions": "Count the packs.",
                    "kind": "count",
                    "expected_count": 2,
                    "unit": "packs",
                    "draft_item_id": str(uuid4()),
                }
            ],
            previous=self.publication,
            expected_revision=0,
        )
        session_id = self.committed("start")["session_id"]
        page = self.get(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]) + f"?session={session_id}",
            asset_id=self.asset_id,
        )
        self.assertContains(page, "Expected count: 2 packs.")
        self.assertContains(page, 'name="outcome" required')
        self.assertNotContains(page, 'name="outcome" value="PASSED"')

    def test_a_second_person_is_warned_of_a_newer_check(self):
        """AC-77(5)."""
        self.committed("record", **self.record(""))
        answer = self.send("record", user=self.supervisor, **self.record(""))
        self.assertEqual(answer.status_code, 409, answer.content)
        self.assertEqual(json.loads(answer.content)["status"], "CONFLICT")
