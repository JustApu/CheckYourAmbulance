"""Equipment checking pages keep setup, viewing and recording rights separate (EQC-1, #840)."""

# ruff: noqa: E402
import json
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse

from cya.authorization.commands import change_role
from cya.core import admin_pages
from cya.equipment_maintenance import asset_pages, check_pages, checklist_commands
from cya.equipment_maintenance.models import EquipmentChecklistVersionItem
from cya.maintenance import assets
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.grants import set_role_groups
from cya.routing.modules import EQUIPMENT_MAINTENANCE, test_agency_modules
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup
from cya.vehicle_checks import facade as vehicle_checks


class EquipmentCheckPageCase(InventoryAuditCleanup, AgencyCase):
    modules = frozenset({EQUIPMENT_MAINTENANCE})

    def setUp(self):
        super().setUp()
        self.enterContext(test_agency_modules(self.modules, agency_id=str(self.org.pk)))
        self.enterContext(test_agency_modules(self.modules))
        self.enterContext(patch("cya.maintenance.check_gate._OPEN", True))
        bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)
        self.asset_id = assets.create_equipment_asset(
            values={"asset_tag": "CHECK-PAGE", "name": "Portable monitor"},
            **admin_pages.context_ids(self.admin),
        ).body["asset_id"]

    def get(self, view, user, path, **kwargs):
        request = RequestFactory().get(path)
        request.cya_user = user
        return view(request, **kwargs)

    def post(self, view, user, path, data, **kwargs):
        request = RequestFactory().post(path, data)
        request.cya_user = user
        return view(request, **kwargs)

    def publish_checklist(self, items, *, previous=None, expected_revision=0):
        saved = checklist_commands.save_checklist_draft(
            asset_id=self.asset_id,
            checklist_id=previous.body["checklist_id"] if previous else None,
            source_version_id=previous.body["version_id"] if previous else None,
            expected_revision=expected_revision,
            expected_draft_id=None,
            items=items,
            user=self.admin,
            **admin_pages.context_ids(self.admin),
        )
        return checklist_commands.publish_checklist_draft(
            asset_id=self.asset_id,
            expected_revision=saved.body["revision"],
            expected_draft_id=saved.body["draft_id"],
            user=self.admin,
            **admin_pages.context_ids(self.admin),
        )

    def open_session(self):
        return vehicle_checks.open_asset_check_session(
            asset_id=self.asset_id,
            **admin_pages.context_ids(self.crew),
        )


class EquipmentCheckPageTests(EquipmentCheckPageCase):
    def test_checker_can_read_check_page_without_maintenance_details(self):
        from cya.maintenance.check_policy import check_access

        self.assertTrue(check_access(self.crew).may("open_join_inspection_session"))
        detail = self.get(
            asset_pages.asset_detail,
            self.crew,
            reverse("equipment-asset", args=[self.asset_id]),
            asset_id=self.asset_id,
        )
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Check this asset")
        self.assertNotContains(detail, "Maintenance of this asset")
        self.assertNotContains(detail, "Asset details")

        page = self.get(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]),
            asset_id=self.asset_id,
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Portable monitor")
        self.assertContains(page, "Read the equipment check schedule")
        self.assertNotContains(page, "Maintenance of this asset")
        self.assertNotContains(page, "Start or join check")

    def test_view_only_user_gets_read_only_check_page(self):
        from cya.maintenance.check_policy import check_access

        viewer = self.make_user("equipment-viewer")
        change_role(
            target_id=str(viewer.pk),
            role="CREW",
            action="REVOKE",
            **self.context(),
        )
        self.grant(viewer, "VEHICLE_OFFICER")
        set_role_groups(
            module=EQUIPMENT_MAINTENANCE,
            role_id="VEHICLE_OFFICER",
            expected_groups={"check_equipment"},
            groups={"view"},
            organization_id=str(self.org.pk),
            actor_id=str(self.admin.pk),
            operation_id=str(uuid4()),
            correlation_id=str(uuid4()),
            request_attempt_id=str(uuid4()),
        )
        self.assertTrue(check_access(viewer).may("see_equipment_checks"))
        self.assertFalse(check_access(viewer).may("open_join_inspection_session"))
        page = self.get(
            check_pages.asset_check,
            viewer,
            reverse("equipment-asset-check", args=[self.asset_id]),
            asset_id=self.asset_id,
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Read the equipment check schedule")
        self.assertNotContains(page, "Start or join check")
        self.assertNotContains(page, 'name="action" value="record"')

    def test_module_gate_hides_check_page(self):
        path = reverse("equipment-asset-check", args=[self.asset_id])
        request = RequestFactory().get(path)
        request.cya_user = self.crew
        with patch("cya.maintenance.check_gate._OPEN", False):
            with self.assertRaises(Http404):
                check_pages.asset_check(request, self.asset_id)

    def test_check_only_user_cannot_post_maintenance_asset_changes(self):
        response = self.post(
            asset_pages.asset_detail,
            self.crew,
            reverse("equipment-asset", args=[self.asset_id]),
            {"action": "retire", "reason": "not an authorized maintenance action"},
            asset_id=self.asset_id,
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(assets.asset_subjects(str(self.org.pk), [self.asset_id])[0].active)

    def test_retired_asset_check_page_remains_readable_but_cannot_start_a_check(self):
        assets.retire_equipment_asset(
            asset_id=self.asset_id,
            revision=1,
            reason="Replaced",
            **admin_pages.context_ids(self.admin),
        )
        page = self.get(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]),
            asset_id=self.asset_id,
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "New checks cannot be recorded")
        self.assertContains(page, "Read the equipment check schedule")
        self.assertNotContains(page, 'name="action" value="start"')
        self.assertNotContains(page, 'name="action" value="record"')

    def test_retired_asset_session_can_finish_or_resume_but_cannot_record(self):
        self.publish_checklist(
            [
                {
                    "name": "Power",
                    "instructions": "",
                    "kind": "condition",
                    "draft_item_id": str(uuid4()),
                }
            ]
        )
        opened = self.open_session()
        session_id = opened.body["session_id"]
        assets.retire_equipment_asset(
            asset_id=self.asset_id,
            revision=1,
            reason="Replaced",
            **admin_pages.context_ids(self.admin),
        )
        path = f"{reverse('equipment-asset-check', args=[self.asset_id])}?session={session_id}"
        page = self.get(check_pages.asset_check, self.crew, path, asset_id=self.asset_id)
        self.assertContains(page, "Finish this check")
        self.assertNotContains(page, 'name="action" value="record"')

        ended = self.post(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]),
            {"action": "end", "session_id": session_id, "operation_id": str(uuid4())},
            asset_id=self.asset_id,
        )
        self.assertEqual(ended.status_code, 302)
        reopened = self.post(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]),
            {"action": "reopen", "session_id": session_id, "operation_id": str(uuid4())},
            asset_id=self.asset_id,
        )
        self.assertEqual(reopened.status_code, 302)
        rejected = self.post(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]),
            {
                "action": "record",
                "session_id": session_id,
                "equipment_version_id": opened.body["equipment_version_id"],
                "item_id": "00000000-0000-4000-8000-000000000001",
                "operation_id": str(uuid4()),
            },
            asset_id=self.asset_id,
        )
        self.assertEqual(rejected.status_code, 403)

    def test_open_session_keeps_its_pinned_version_after_publication(self):
        first = self.publish_checklist(
            [
                {
                    "name": "Power",
                    "instructions": "",
                    "kind": "condition",
                    "draft_item_id": str(uuid4()),
                }
            ]
        )
        opened = self.open_session()
        session_id = opened.body["session_id"]
        power_item_id = str(
            EquipmentChecklistVersionItem.objects.get(version_id=first.body["version_id"]).item_id
        )
        self.publish_checklist(
            [
                {
                    "name": "Power",
                    "instructions": "",
                    "kind": "condition",
                    "item_id": power_item_id,
                },
                {
                    "name": "Battery",
                    "instructions": "",
                    "kind": "condition",
                    "draft_item_id": str(uuid4()),
                },
            ],
            previous=first,
            expected_revision=0,
        )

        path = f"{reverse('equipment-asset-check', args=[self.asset_id])}?session={session_id}"
        pinned = self.get(check_pages.asset_check, self.crew, path, asset_id=self.asset_id)
        self.assertContains(pinned, "Power")
        self.assertNotContains(pinned, "Battery")
        self.assertContains(pinned, "This check uses the checklist from when it was started")
        self.assertContains(
            pinned, f'name="equipment_version_id" value="{first.body["version_id"]}"'
        )

        current = self.get(
            check_pages.asset_check,
            self.crew,
            reverse("equipment-asset-check", args=[self.asset_id]),
            asset_id=self.asset_id,
        )
        self.assertContains(current, "Battery")
        self.assertNotContains(current, "This check uses the checklist from when it was started")

    def test_malformed_asset_id_is_not_found(self):
        path = reverse("equipment-asset-check", args=["not-a-uuid"])
        request = RequestFactory().get(path)
        request.cya_user = self.crew
        with self.assertRaises(Http404):
            check_pages.asset_check(request, "not-a-uuid")

    def test_json_session_command_returns_the_shared_committed_contract(self):
        operation_id = str(uuid4())
        session_id = str(uuid4())
        path = reverse("equipment-asset-check", args=[self.asset_id])
        request = RequestFactory().post(
            path,
            json.dumps({"action": "start", "operation_id": operation_id}),
            content_type="application/json",
        )
        request.cya_user = self.crew
        with patch.object(
            check_pages.vehicle_checks,
            "open_asset_check_session",
            return_value=SimpleNamespace(
                operation_reused=False,
                body={"session_id": session_id},
            ),
        ) as command:
            response = check_pages.asset_check(request, self.asset_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            json.loads(response.content),
            {
                "status": "COMMITTED",
                "operation_id": operation_id,
                "result": {"session_id": session_id},
            },
        )
        command.assert_called_once()

    def test_malformed_json_command_is_rejected_without_running_a_command(self):
        path = reverse("equipment-asset-check", args=[self.asset_id])
        request = RequestFactory().post(path, "{", content_type="application/json")
        request.cya_user = self.crew
        with patch.object(check_pages.vehicle_checks, "open_asset_check_session") as command:
            response = check_pages.asset_check(request, self.asset_id)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            json.loads(response.content),
            {
                "status": "REJECTED",
                "code": "MALFORMED_REQUEST",
                "message": "The request could not be read. Review your entries and try again.",
            },
        )
        command.assert_not_called()
