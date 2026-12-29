"""Every action of an asset's check page with the real commands behind it (EQC-7, issue #840)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import json
from uuid import uuid4

from django.test import RequestFactory
from django.urls import reverse

from cya.core.audit_commands import CommandRefused
from cya.equipment_maintenance import check_pages
from cya.equipment_maintenance.models import EquipmentChecklistVersionItem
from cya.equipment_maintenance.tests.test_check_pages import EquipmentCheckPageCase
from cya.vehicle_checks import facade as vehicle_checks


class CheckPageActionTests(EquipmentCheckPageCase):
    def setUp(self):
        super().setUp()
        self.version_id = self.publish_checklist(
            [
                {
                    "name": "Power",
                    "instructions": "",
                    "kind": "condition",
                    "draft_item_id": str(uuid4()),
                }
            ]
        )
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
            **self.record(session_id, failure_outcome="UNABLE_TO_INSPECT", explanation=""),
            "quantity": "17",
            "summary": "Loose connector",
        }
        request = RequestFactory().post(path, values)
        request.cya_user = self.crew
        with patch.object(
            check_pages.vehicle_checks,
            "record_asset_check_for_page",
            side_effect=CommandRefused("EXPLANATION_REQUIRED"),
        ):
            response = check_pages.asset_check(request, self.asset_id)
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Add a reason before saving Unable to inspect")
        self.assertContains(response, 'name="quantity" inputmode="numeric" value="17"')
        self.assertContains(response, 'name="summary" maxlength="200" value="Loose connector"')

    def test_json_refusal_returns_the_specific_reason_code(self):
        session_id = self.committed("start")["session_id"]
        with patch.object(
            check_pages.vehicle_checks,
            "record_asset_check_for_page",
            side_effect=CommandRefused("EXPLANATION_REQUIRED"),
        ):
            response = self.send(
                "record",
                **self.record(session_id, failure_outcome="UNABLE_TO_INSPECT"),
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(json.loads(response.content)["code"], "EXPLANATION_REQUIRED")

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
            ]
        ).body["version_id"]
        session_id = self.committed("start")["session_id"]
        page = self.get(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]) + f"?session={session_id}",
            asset_id=self.asset_id,
        )
        self.assertContains(page, "Expected count: 2 packs.")

    def test_a_second_person_is_warned_of_a_newer_check(self):
        """AC-77(5)."""
        self.committed("record", **self.record(""))
        answer = self.send("record", user=self.supervisor, **self.record(""))
        self.assertEqual(answer.status_code, 409, answer.content)
        self.assertEqual(json.loads(answer.content)["status"], "CONFLICT")
