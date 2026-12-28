"""Asset checklist drafts, publication and history (SPEC §11.12, issue #833)."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Barrier
from uuid import uuid4

from django.db import DatabaseError, IntegrityError
from django.http import Http404
from django.test import RequestFactory
from unittest.mock import patch

from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.equipment_maintenance import checklist_commands, checklist_pages
from cya.equipment_maintenance.models import (
    EquipmentChecklist,
    EquipmentChecklistDraft,
    EquipmentChecklistEnd,
    EquipmentChecklistItem,
    EquipmentChecklistOpen,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionPublication,
    EquipmentChecklistVersionItem,
)
from cya.maintenance import assets
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.routing.modules import EQUIPMENT_MAINTENANCE, test_agency_modules
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup, other_agency
from cya.testing.installed import requires_full_install


class EquipmentChecklistCase(InventoryAuditCleanup, AgencyCase):
    modules = frozenset({EQUIPMENT_MAINTENANCE})

    def setUp(self):
        super().setUp()
        bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)
        self.enterContext(test_agency_modules(self.modules, agency_id=str(self.org.pk)))
        self.enterContext(test_agency_modules(self.modules))
        self.enterContext(patch("cya.maintenance.check_gate._OPEN", True))
        self.asset_id = assets.create_equipment_asset(
            values={"asset_tag": "CHECK-1", "name": "Portable oxygen monitor"},
            **admin_pages.context_ids(self.admin),
        ).body["asset_id"]

    def command(self, function, *, operation_id=None, actor=None, **values):
        user = actor or self.admin
        context = admin_pages.context_ids(user)
        if operation_id is not None:
            context["operation_id"] = operation_id
        return function(user=user, **values, **context)

    def draft(self, items, *, expected_revision=0, checklist_id=None, source_version_id=None):
        return self.command(
            checklist_commands.save_checklist_draft,
            asset_id=self.asset_id,
            checklist_id=checklist_id,
            source_version_id=source_version_id,
            expected_revision=expected_revision,
            items=items,
        )

    @staticmethod
    def condition(name, *, item_id=None, draft_item_id=None):
        result = {"name": name, "instructions": "", "kind": "condition"}
        if item_id:
            result["item_id"] = item_id
        if draft_item_id:
            result["draft_item_id"] = draft_item_id
        return result

    def test_closed_gate_hides_page_and_refuses_command(self):
        request = RequestFactory().get(f"/equipment-maintenance/assets/{self.asset_id}/checklist/")
        request.cya_user = self.admin
        with patch("cya.maintenance.check_gate._OPEN", False):
            with self.assertRaises(Http404):
                checklist_pages.checklist_settings(request, self.asset_id)
            with self.assertRaises(CommandDenied):
                self.command(
                    checklist_commands.save_checklist_draft,
                    asset_id=self.asset_id,
                    expected_revision=0,
                    items=[],
                )

    def test_setup_page_is_for_manage_checks_and_separate_from_checking(self):
        path = f"/equipment-maintenance/assets/{self.asset_id}/checklist/"
        manager_request = RequestFactory().get(path)
        manager_request.cya_user = self.admin
        manager = checklist_pages.checklist_settings(manager_request, self.asset_id)
        self.assertEqual(manager.status_code, 200)
        self.assertContains(manager, "Checklist setup for Portable oxygen monitor")
        self.assertContains(manager, "Keep items in one flat ordered list")
        self.assertContains(manager, "Vehicles are checked in")
        self.assertContains(manager, "separate equipment-checking page")

        viewer_request = RequestFactory().get(path)
        viewer_request.cya_user = self.supervisor
        viewer = checklist_pages.checklist_settings(viewer_request, self.asset_id)
        self.assertEqual(viewer.status_code, 403)

    def test_publish_edit_preserves_identity_and_kind_change_replaces_it(self):
        draft_item_id = str(uuid4())
        saved = self.draft([self.condition("Power indicator", draft_item_id=draft_item_id)])
        self.assertEqual(saved.body["revision"], 1)
        published = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )
        checklist_id = published.body["checklist_id"]
        first_version_id = published.body["version_id"]
        first_item_id = str(
            EquipmentChecklistVersionItem.objects.get(version_id=first_version_id).item_id
        )
        with self.assertRaises(DatabaseError):
            EquipmentChecklistVersionItem.objects.filter(version_id=first_version_id).update(
                name="Changed after publication"
            )
        with self.assertRaises(DatabaseError):
            EquipmentChecklistVersionItem.objects.create(
                organization=self.org,
                version_id=first_version_id,
                checklist_id=published.body["checklist_id"],
                item_id=str(uuid4()),
                asset_id=self.asset_id,
                position=2,
                name="Added after publication",
                kind="condition",
            )
        with self.assertRaises(DatabaseError):
            EquipmentChecklistVersion.objects.filter(id=first_version_id).update(revision=4)
        with self.assertRaises(DatabaseError):
            EquipmentChecklistVersionPublication.objects.filter(
                version_id=first_version_id
            ).delete()

        updated = self.draft(
            [self.condition("Power indicator", item_id=first_item_id)],
            expected_revision=0,
            checklist_id=checklist_id,
            source_version_id=first_version_id,
        )
        self.assertEqual(updated.body["revision"], 1)
        changed_kind = self.draft(
            [
                {
                    "name": "Power indicator",
                    "instructions": "",
                    "kind": "count",
                    "expected_count": 2,
                    "unit": "batteries",
                    "item_id": first_item_id,
                }
            ],
            expected_revision=1,
            checklist_id=checklist_id,
            source_version_id=first_version_id,
        )
        self.assertNotIn("item_id", changed_kind.body)
        changed_draft = EquipmentChecklistDraft.objects.get(asset_id=self.asset_id)
        self.assertNotEqual(changed_draft.items[0]["draft_item_id"], first_item_id)

        second = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=2,
        )
        rows = list(
            EquipmentChecklistVersionItem.objects.filter(version_id=second.body["version_id"])
        )
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(str(rows[0].item_id), first_item_id)
        self.assertEqual(rows[0].kind, "count")
        self.assertFalse(EquipmentChecklistDraft.objects.filter(asset_id=self.asset_id).exists())

    def test_replay_is_safe_and_empty_publication_is_refused(self):
        operation_id = str(uuid4())
        items = [self.condition("Pressure gauge", draft_item_id=str(uuid4()))]
        first = self.command(
            checklist_commands.save_checklist_draft,
            operation_id=operation_id,
            asset_id=self.asset_id,
            expected_revision=0,
            items=items,
        )
        replay = self.command(
            checklist_commands.save_checklist_draft,
            operation_id=operation_id,
            asset_id=self.asset_id,
            expected_revision=0,
            items=items,
        )
        self.assertTrue(replay.replayed)
        self.assertFalse(replay.operation_reused)
        self.assertEqual(first.body, replay.body)
        self.assertEqual(EquipmentChecklistDraft.objects.filter(asset_id=self.asset_id).count(), 1)
        # Discard the nonempty draft, then verify the server refuses an empty publication.
        self.command(
            checklist_commands.discard_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )
        self.draft([])
        with self.assertRaises(CommandRefused) as caught:
            self.command(
                checklist_commands.publish_checklist_draft,
                asset_id=self.asset_id,
                expected_revision=1,
            )
        self.assertEqual(caught.exception.reason_code, "CHECKLIST_NEEDS_ITEMS")

    def test_invalid_items_are_refused_and_denials_are_audited(self):
        with self.assertRaises(CommandRefused) as caught:
            self.draft(
                [
                    {
                        "name": "Nested item",
                        "instructions": "",
                        "kind": "condition",
                        "draft_item_id": str(uuid4()),
                        "sections": [],
                    }
                ]
            )
        self.assertEqual(caught.exception.reason_code, "INVALID_CHECKLIST_ITEM")
        failed = AuditEvent.objects.filter(
            action="EQUIPMENT_CHECKLIST_DRAFT_SAVE", outcome="FAILED"
        ).latest("recorded_at")
        self.assertEqual(failed.reason_code, "INVALID_CHECKLIST_ITEM")

        with self.assertRaises(CommandDenied):
            self.command(
                checklist_commands.save_checklist_draft,
                actor=self.supervisor,
                asset_id=self.asset_id,
                expected_revision=0,
                items=[],
            )
        denied = AuditEvent.objects.filter(
            action="EQUIPMENT_CHECKLIST_DRAFT_SAVE", outcome="DENIED"
        ).latest("recorded_at")
        self.assertEqual(denied.actor_user_id, self.supervisor.pk)

    def test_only_one_concurrent_first_draft_succeeds(self):
        barrier = Barrier(2)
        item_sets = [
            [self.condition("Power", draft_item_id=str(uuid4()))],
            [self.condition("Battery", draft_item_id=str(uuid4()))],
        ]

        def save(items):
            barrier.wait(timeout=20)
            try:
                return self.command(
                    checklist_commands.save_checklist_draft,
                    asset_id=self.asset_id,
                    expected_revision=0,
                    items=items,
                )
            except CommandRefused as refused:
                return refused.reason_code

        contexts = [copy_context(), copy_context()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(context.run, save, items)
                for context, items in zip(contexts, item_sets, strict=True)
            ]
            answers = [future.result(timeout=60) for future in futures]
        successes = [answer for answer in answers if not isinstance(answer, str)]
        refusals = [answer for answer in answers if isinstance(answer, str)]
        self.assertEqual((len(successes), refusals), (1, ["STALE_CHECKLIST_DRAFT"]))
        self.assertEqual(EquipmentChecklistDraft.objects.filter(asset_id=self.asset_id).count(), 1)

    def test_end_retains_history_and_allows_a_new_checklist(self):
        self.draft([self.condition("Serial number", draft_item_id=str(uuid4()))])
        published = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )
        ended = self.command(
            checklist_commands.end_checklist,
            asset_id=self.asset_id,
            checklist_id=published.body["checklist_id"],
            reason="Asset replaced",
        )
        self.assertEqual(ended.body["code"], "ENDED")
        self.assertFalse(EquipmentChecklistOpen.objects.filter(asset_id=self.asset_id).exists())
        self.assertTrue(
            EquipmentChecklistEnd.objects.filter(
                checklist_id=published.body["checklist_id"], reason="Asset replaced"
            ).exists()
        )
        self.draft([self.condition("New serial number", draft_item_id=str(uuid4()))])
        replacement = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )
        self.assertNotEqual(replacement.body["checklist_id"], published.body["checklist_id"])
        self.assertEqual(EquipmentChecklist.objects.filter(asset_id=self.asset_id).count(), 2)
        self.assertEqual(EquipmentChecklistItem.objects.filter(asset_id=self.asset_id).count(), 2)
        self.assertEqual(EquipmentChecklistVersion.objects.filter(asset_id=self.asset_id).count(), 2)
        self.assertEqual(
            EquipmentChecklistVersionPublication.objects.filter(asset_id=self.asset_id).count(), 2
        )

    @requires_full_install
    def test_composite_asset_key_rejects_another_agencys_asset(self):
        self.draft([self.condition("Power", draft_item_id=str(uuid4()))])
        published = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )
        receipt = CommandReceipt.objects.filter(
            organization=self.org, command_type="EQUIPMENT_CHECKLIST_PUBLISH"
        ).latest("recorded_at")
        other_org, other_user = other_agency()
        with test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(other_org.pk)):
            bootstrap_maintenance_access(str(other_org.pk), EQUIPMENT_MAINTENANCE)
            other_asset_id = assets.create_equipment_asset(
                values={"asset_tag": "CHECK-OTHER", "name": "Other agency asset"},
                **admin_pages.context_ids(other_user),
            ).body["asset_id"]
        with self.assertRaises(IntegrityError):
            EquipmentChecklist.objects.create(
                id=str(uuid4()),
                organization=self.org,
                asset_id=other_asset_id,
                recorded_at=receipt.recorded_at,
                command=receipt,
                actor_user=self.admin,
            )
        self.assertTrue(
            EquipmentChecklist.objects.filter(id=published.body["checklist_id"]).exists()
        )

