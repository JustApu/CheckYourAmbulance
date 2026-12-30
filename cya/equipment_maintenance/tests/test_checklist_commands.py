"""Asset checklist drafts, publication and history (SPEC §11.12, issue #833)."""

import importlib
import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, IntegrityError, connection
from django.http import Http404
from django.test import RequestFactory
from django.utils import timezone

from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.equipment_maintenance import asset_pages, checklist_commands, checklist_pages
from cya.equipment_maintenance.models import (
    EquipmentChecklist,
    EquipmentChecklistDraft,
    EquipmentChecklistEnd,
    EquipmentChecklistItem,
    EquipmentChecklistOpen,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
    EquipmentChecklistVersionPublication,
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
        self.enterContext(patch("cya.maintenance.check_gate._OPEN", True))
        self.enterContext(test_agency_modules(self.modules, agency_id=str(self.org.pk)))
        self.enterContext(test_agency_modules(self.modules))
        bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)
        self.asset_id = assets.create_equipment_asset(
            values={"asset_tag": "CHECK-1", "name": "Portable oxygen monitor"},
            **admin_pages.context_ids(self.admin),
        ).body["asset_id"]

    def command(self, function, *, operation_id=None, actor=None, **values):
        user = actor or self.admin
        context = admin_pages.context_ids(user)
        if (
            function
            in {
                checklist_commands.save_checklist_draft,
                checklist_commands.publish_checklist_draft,
                checklist_commands.discard_checklist_draft,
            }
            and "expected_draft_id" not in values
        ):
            draft = EquipmentChecklistDraft.objects.filter(
                organization_id=user.organization_id, asset_id=values["asset_id"]
            ).first()
            values["expected_draft_id"] = str(draft.id) if draft else None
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
        self.assertContains(manager, "Checklist setup · Portable oxygen monitor")
        self.assertContains(manager, "Keep items in one flat ordered list")
        self.assertContains(manager, "Vehicles are checked in")
        self.assertContains(manager, "separate equipment-checking page")
        self.assertContains(manager, "Save the draft to add another item")
        self.assertEqual(manager.content.decode().count("<h1"), 1)

        viewer_request = RequestFactory().get(path)
        viewer_request.cya_user = self.crew
        viewer = checklist_pages.checklist_settings(viewer_request, self.asset_id)
        self.assertEqual(viewer.status_code, 403)

        asset_form_request = RequestFactory().get("/equipment-maintenance/assets/new/")
        asset_form_request.cya_user = self.admin
        asset_form = asset_pages.asset_new(asset_form_request)
        self.assertContains(asset_form, "Vehicles are checked in Vehicle checks.")
        self.assertNotRegex(asset_form.content.decode(), r"<a[^>]*>Vehicle checks</a>")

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

    def test_database_rejects_a_version_kind_that_differs_from_item_identity(self):
        self.draft([self.condition("Power", draft_item_id=str(uuid4()))])
        published = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )
        original = EquipmentChecklistVersionItem.objects.get(
            version_id=published.body["version_id"]
        )
        receipt = CommandReceipt.objects.filter(
            organization=self.org, command_type="EQUIPMENT_CHECKLIST_PUBLISH"
        ).latest("recorded_at")
        version = EquipmentChecklistVersion.objects.create(
            id=str(uuid4()),
            organization=self.org,
            checklist_id=published.body["checklist_id"],
            asset_id=self.asset_id,
            revision=2,
            effective_at=timezone.now() + timedelta(days=1),
            recorded_at=receipt.recorded_at,
            command=receipt,
            actor_user=self.admin,
        )

        with self.assertRaises(IntegrityError):
            EquipmentChecklistVersionItem.objects.create(
                organization=self.org,
                version_id=version.id,
                checklist_id=published.body["checklist_id"],
                item_id=original.item_id,
                asset_id=self.asset_id,
                position=1,
                name="Power",
                instructions="",
                kind="count",
                expected_count=1,
                count_unit="items",
            )

    def test_internal_composite_keys_reject_another_assets_id(self):
        self.draft([self.condition("Power", draft_item_id=str(uuid4()))])
        published = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )
        original = EquipmentChecklistVersionItem.objects.get(
            version_id=published.body["version_id"]
        )
        publish_receipt = CommandReceipt.objects.filter(
            organization=self.org, command_type="EQUIPMENT_CHECKLIST_PUBLISH"
        ).latest("recorded_at")
        other_asset_id = assets.create_equipment_asset(
            values={"asset_tag": "CHECK-OTHER-ASSET", "name": "Other checklist asset"},
            **admin_pages.context_ids(self.admin),
        ).body["asset_id"]

        with self.assertRaises(IntegrityError):
            EquipmentChecklistOpen.objects.create(
                checklist_id=str(uuid4()),
                organization=self.org,
                asset_id=other_asset_id,
                recorded_at=publish_receipt.recorded_at,
                command=publish_receipt,
                actor_user=self.admin,
            )
        with self.assertRaises(IntegrityError):
            EquipmentChecklistItem.objects.create(
                id=str(uuid4()),
                organization=self.org,
                checklist_id=published.body["checklist_id"],
                asset_id=other_asset_id,
                kind=original.kind,
                recorded_at=publish_receipt.recorded_at,
                command=publish_receipt,
                actor_user=self.admin,
            )
        with self.assertRaises(IntegrityError):
            EquipmentChecklistVersion.objects.create(
                id=str(uuid4()),
                organization=self.org,
                checklist_id=published.body["checklist_id"],
                asset_id=other_asset_id,
                revision=2,
                effective_at=timezone.now() + timedelta(days=2),
                recorded_at=publish_receipt.recorded_at,
                command=publish_receipt,
                actor_user=self.admin,
            )

        draft_receipt = CommandReceipt.objects.filter(
            organization=self.org, command_type="EQUIPMENT_CHECKLIST_DRAFT_SAVE"
        ).latest("recorded_at")
        with self.assertRaises(IntegrityError):
            EquipmentChecklistDraft.objects.create(
                id=str(uuid4()),
                organization=self.org,
                asset_id=other_asset_id,
                checklist_id=published.body["checklist_id"],
                source_version_id=published.body["version_id"],
                revision=1,
                items=[],
                removed_item_ids=[],
                removed_draft_item_ids=[],
                recorded_at=draft_receipt.recorded_at,
                command=draft_receipt,
                actor_user=self.admin,
            )

        version = EquipmentChecklistVersion.objects.create(
            id=str(uuid4()),
            organization=self.org,
            checklist_id=published.body["checklist_id"],
            asset_id=self.asset_id,
            revision=2,
            effective_at=timezone.now() + timedelta(days=1),
            recorded_at=publish_receipt.recorded_at,
            command=publish_receipt,
            actor_user=self.admin,
        )
        with self.assertRaises(IntegrityError):
            EquipmentChecklistVersionItem.objects.create(
                organization=self.org,
                version_id=version.id,
                checklist_id=published.body["checklist_id"],
                item_id=original.item_id,
                asset_id=other_asset_id,
                position=1,
                name=original.name,
                instructions=original.instructions,
                kind=original.kind,
            )
        EquipmentChecklistVersionItem.objects.create(
            organization=self.org,
            version_id=version.id,
            checklist_id=published.body["checklist_id"],
            item_id=original.item_id,
            asset_id=self.asset_id,
            position=1,
            name=original.name,
            instructions=original.instructions,
            kind=original.kind,
        )
        with self.assertRaises(IntegrityError):
            EquipmentChecklistVersionPublication.objects.create(
                version_id=version.id,
                organization=self.org,
                checklist_id=published.body["checklist_id"],
                asset_id=other_asset_id,
                recorded_at=publish_receipt.recorded_at,
                command=publish_receipt,
                actor_user=self.admin,
            )

        ended = self.command(
            checklist_commands.end_checklist,
            asset_id=self.asset_id,
            checklist_id=published.body["checklist_id"],
            reason="Direct key test",
        )
        end_receipt = CommandReceipt.objects.filter(
            organization=self.org, command_type="EQUIPMENT_CHECKLIST_END"
        ).latest("recorded_at")
        self.assertEqual(ended.body["code"], "ENDED")
        with self.assertRaises(IntegrityError):
            EquipmentChecklistEnd.objects.create(
                checklist_id=str(uuid4()),
                organization=self.org,
                asset_id=other_asset_id,
                reason="Invalid parent pin",
                recorded_at=end_receipt.recorded_at,
                command=end_receipt,
                actor_user=self.admin,
            )

    def test_replay_is_safe_and_empty_publication_is_refused(self):
        operation_id = str(uuid4())
        items = [self.condition("Pressure gauge", draft_item_id=str(uuid4()))]
        first = self.command(
            checklist_commands.save_checklist_draft,
            operation_id=operation_id,
            asset_id=self.asset_id,
            expected_revision=0,
            expected_draft_id=None,
            items=items,
        )
        replay = self.command(
            checklist_commands.save_checklist_draft,
            operation_id=operation_id,
            asset_id=self.asset_id,
            expected_revision=0,
            expected_draft_id=None,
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

        with self.assertRaises(CommandRefused) as malformed:
            self.command(
                checklist_commands.save_checklist_draft,
                asset_id=self.asset_id,
                expected_revision=0,
                items="not a list",
            )
        self.assertEqual(malformed.exception.reason_code, "INVALID_CHECKLIST_ITEMS")
        self.assertFalse(EquipmentChecklistDraft.objects.filter(asset_id=self.asset_id).exists())

        with self.assertRaises(CommandDenied):
            self.command(
                checklist_commands.save_checklist_draft,
                actor=self.crew,
                asset_id=self.asset_id,
                expected_revision=0,
                items=[],
            )
        denied = AuditEvent.objects.filter(
            action="EQUIPMENT_CHECKLIST_DRAFT_SAVE", outcome="DENIED"
        ).latest("recorded_at")
        self.assertEqual(denied.actor_user_id, self.crew.pk)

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

    def test_publish_races_with_discard_end_and_retirement(self):
        def new_asset(asset_tag):
            return assets.create_equipment_asset(
                values={"asset_tag": asset_tag, "name": f"Race asset {asset_tag}"},
                **admin_pages.context_ids(self.admin),
            ).body["asset_id"]

        def race(left, right):
            barrier = Barrier(2)

            def invoke(action):
                barrier.wait(timeout=20)
                try:
                    return action()
                except CommandRefused as refused:
                    return refused.reason_code

            contexts = [copy_context(), copy_context()]
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(context.run, invoke, action)
                    for context, action in zip(contexts, (left, right), strict=True)
                ]
                return [future.result(timeout=60) for future in futures]

        discard_asset = new_asset("RACE-DISCARD")
        self.command(
            checklist_commands.save_checklist_draft,
            asset_id=discard_asset,
            expected_revision=0,
            items=[self.condition("Power", draft_item_id=str(uuid4()))],
        )
        outcomes = race(
            lambda: self.command(
                checklist_commands.publish_checklist_draft,
                asset_id=discard_asset,
                expected_revision=1,
            ),
            lambda: self.command(
                checklist_commands.discard_checklist_draft,
                asset_id=discard_asset,
                expected_revision=1,
            ),
        )
        self.assertEqual(sum(isinstance(result, str) for result in outcomes), 1)
        self.assertFalse(EquipmentChecklistDraft.objects.filter(asset_id=discard_asset).exists())
        self.assertIn(EquipmentChecklist.objects.filter(asset_id=discard_asset).count(), (0, 1))

        end_asset = new_asset("RACE-END")
        self.command(
            checklist_commands.save_checklist_draft,
            asset_id=end_asset,
            expected_revision=0,
            items=[self.condition("Power", draft_item_id=str(uuid4()))],
        )
        first = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=end_asset,
            expected_revision=1,
        )
        first_item_id = EquipmentChecklistVersionItem.objects.get(
            version_id=first.body["version_id"]
        ).item_id
        self.command(
            checklist_commands.save_checklist_draft,
            asset_id=end_asset,
            checklist_id=first.body["checklist_id"],
            source_version_id=first.body["version_id"],
            expected_revision=0,
            items=[self.condition("Power", item_id=str(first_item_id))],
        )
        outcomes = race(
            lambda: self.command(
                checklist_commands.publish_checklist_draft,
                asset_id=end_asset,
                expected_revision=1,
            ),
            lambda: self.command(
                checklist_commands.end_checklist,
                asset_id=end_asset,
                checklist_id=first.body["checklist_id"],
                reason="Race ended",
            ),
        )
        self.assertTrue(EquipmentChecklistEnd.objects.filter(asset_id=end_asset).exists())
        end_versions = EquipmentChecklistVersion.objects.filter(asset_id=end_asset).count()
        self.assertIn(end_versions, (1, 2))
        self.assertEqual(
            EquipmentChecklistDraft.objects.filter(asset_id=end_asset).exists(),
            end_versions == 1,
        )
        self.assertTrue(any(not isinstance(result, str) for result in outcomes))

        retire_asset = new_asset("RACE-RETIRE")
        self.command(
            checklist_commands.save_checklist_draft,
            asset_id=retire_asset,
            expected_revision=0,
            items=[self.condition("Power", draft_item_id=str(uuid4()))],
        )
        outcomes = race(
            lambda: self.command(
                checklist_commands.publish_checklist_draft,
                asset_id=retire_asset,
                expected_revision=1,
            ),
            lambda: self.command(
                assets.retire_equipment_asset,
                asset_id=retire_asset,
                revision=1,
                reason="Race retired",
            ),
        )
        self.assertTrue(any(not isinstance(result, str) for result in outcomes))
        self.assertEqual(
            EquipmentChecklist.objects.filter(asset_id=retire_asset).count(),
            0 if EquipmentChecklistDraft.objects.filter(asset_id=retire_asset).exists() else 1,
        )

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

        request = RequestFactory().get(f"/equipment-maintenance/assets/{self.asset_id}/checklist/")
        request.cya_user = self.admin
        page = checklist_pages.checklist_settings(request, self.asset_id)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Start a checklist")
        self.assertRegex(
            page.content.decode(),
            r'<button type="submit" class="button primary">Save draft</button>',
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
        self.assertEqual(
            EquipmentChecklistVersion.objects.filter(asset_id=self.asset_id).count(), 2
        )
        self.assertEqual(
            EquipmentChecklistVersionPublication.objects.filter(asset_id=self.asset_id).count(), 2
        )

    def test_ended_checklist_shows_scheduled_version_never_took_effect(self):
        self.draft([self.condition("Power", draft_item_id=str(uuid4()))])
        first = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )
        first_item_id = str(
            EquipmentChecklistVersionItem.objects.get(version_id=first.body["version_id"]).item_id
        )
        self.draft(
            [self.condition("Power", item_id=first_item_id)],
            expected_revision=0,
            checklist_id=first.body["checklist_id"],
            source_version_id=first.body["version_id"],
        )
        scheduled_at = timezone.now() + timedelta(days=2)
        published = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
            effective_at=scheduled_at,
        )
        self.command(
            checklist_commands.end_checklist,
            asset_id=self.asset_id,
            checklist_id=published.body["checklist_id"],
            reason="Asset retired before the version took effect",
        )
        self.command(
            assets.retire_equipment_asset,
            asset_id=self.asset_id,
            revision=1,
            reason="No longer in service",
        )

        request = RequestFactory().get(f"/equipment-maintenance/assets/{self.asset_id}/checklist/")
        request.cya_user = self.admin
        page = checklist_pages.checklist_settings(request, self.asset_id)

        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "is scheduled for")
        self.assertNotContains(page, "takes effect")
        self.assertContains(page, "never took effect")
        self.assertIn("<ul>", page.content.decode())
        self.assertNotIn("<ol>", page.content.decode())
        self.assertIn("</li> <li>", page.content.decode())

    def test_a_first_draft_is_saved_again_with_what_its_page_holds(self):
        first = self.draft([self.condition("Power", draft_item_id=str(uuid4()))])
        path = f"/equipment-maintenance/assets/{self.asset_id}/checklist/"
        request = RequestFactory().get(path)
        request.cya_user = self.admin
        page = checklist_pages.checklist_settings(request, self.asset_id).content.decode()
        (form,) = [
            form for form in re.findall(r"<form.*?</form>", page, re.S) if "/draft/save/" in form
        ]
        held = {
            name: re.search(rf'name="{name}" value="([^"]*)"', form).group(1)
            for name in (
                "operation_id",
                "checklist_id",
                "source_version_id",
                "expected_revision",
                "expected_draft_id",
            )
        }
        self.assertEqual(held["source_version_id"], "")
        blank = ["", ""]
        request = RequestFactory().post(
            f"{path}draft/save/",
            data={
                **held,
                "item_id": blank,
                "draft_item_id": [str(uuid4()), str(uuid4())],
                "item_name": ["Power", "Leads"],
                "instructions": blank,
                "kind": ["condition", "condition"],
                "expected_count": blank,
                "unit": blank,
                "minimum": blank,
                "maximum": blank,
                "position": ["1", "2"],
            },
        )
        request.cya_user = self.admin
        answer = checklist_pages.save_draft(request, self.asset_id)
        self.assertEqual(answer.status_code, 302, answer.content)
        draft = EquipmentChecklistDraft.objects.get(pk=first.body["draft_id"])
        self.assertEqual([item["name"] for item in draft.items], ["Power", "Leads"])

    def test_stale_save_keeps_posted_revision_and_item_positions(self):
        first_draft = self.draft([self.condition("First draft", draft_item_id=str(uuid4()))])
        expected_draft_id = first_draft.body["draft_id"]
        self.draft(
            [self.condition("Other person's saved change", draft_item_id=str(uuid4()))],
            expected_revision=1,
        )

        def post_stale_save(operation_id, *, expected_count=""):
            request = RequestFactory().post(
                f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/save/",
                data={
                    "operation_id": operation_id,
                    "checklist_id": "",
                    "source_version_id": "",
                    "expected_revision": "1",
                    "expected_draft_id": expected_draft_id,
                    "item_id": [""],
                    "draft_item_id": [str(uuid4())],
                    "item_name": ["My unsaved change"],
                    "instructions": ["Keep this input visible"],
                    "kind": ["condition"],
                    "expected_count": [expected_count],
                    "unit": [""],
                    "minimum": [""],
                    "maximum": [""],
                    "position": ["4"],
                },
            )
            request.cya_user = self.admin
            return checklist_pages.save_draft(request, self.asset_id)

        first_refusal = post_stale_save(str(uuid4()))

        self.assertEqual(first_refusal.status_code, 409)
        self.assertContains(first_refusal, 'name="expected_revision" value="1"', status_code=409)
        self.assertContains(first_refusal, "My unsaved change", status_code=409)
        self.assertContains(first_refusal, "Keep this input visible", status_code=409)
        self.assertContains(first_refusal, "Reload the latest draft", status_code=409)
        self.assertContains(
            first_refusal,
            'name="position" min="1" step="1" value="1"',
            status_code=409,
        )

        malformed_refusal = post_stale_save(str(uuid4()), expected_count="2")

        self.assertEqual(malformed_refusal.status_code, 400)
        self.assertContains(
            malformed_refusal, 'name="expected_revision" value="1"', status_code=400
        )
        self.assertContains(malformed_refusal, "Reload the latest draft", status_code=400)

        publish_request = RequestFactory().post(
            f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/publish/",
            data={
                "operation_id": str(uuid4()),
                "expected_revision": "1",
                "expected_draft_id": expected_draft_id,
                "effective_at": "",
            },
        )
        publish_request.cya_user = self.admin
        stale_publish = checklist_pages.publish_draft(publish_request, self.asset_id)
        self.assertEqual(stale_publish.status_code, 409)
        self.assertContains(stale_publish, 'name="expected_revision" value="1"', status_code=409)
        self.assertContains(stale_publish, "Reload the latest draft", status_code=409)

        discard_request = RequestFactory().post(
            f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/discard/",
            data={
                "operation_id": str(uuid4()),
                "checklist_id": "",
                "expected_revision": "1",
                "expected_draft_id": expected_draft_id,
            },
        )
        discard_request.cya_user = self.admin
        stale_discard = checklist_pages.discard_draft(discard_request, self.asset_id)
        self.assertEqual(stale_discard.status_code, 409)
        self.assertContains(stale_discard, 'name="expected_revision" value="1"', status_code=409)
        self.assertContains(stale_discard, "Reload the latest draft", status_code=409)

        second_refusal = post_stale_save(str(uuid4()))

        self.assertEqual(second_refusal.status_code, 409)
        self.assertEqual(EquipmentChecklistDraft.objects.get(asset_id=self.asset_id).revision, 2)
        self.assertEqual(
            EquipmentChecklistDraft.objects.get(asset_id=self.asset_id).items[0]["name"],
            "Other person's saved change",
        )

    def test_stale_edit_keeps_source_version_after_another_person_publishes(self):
        self.draft([self.condition("Power", draft_item_id=str(uuid4()))])
        initial = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )
        checklist_id = initial.body["checklist_id"]
        source_version_id = initial.body["version_id"]
        source_item_id = str(
            EquipmentChecklistVersionItem.objects.get(version_id=source_version_id).item_id
        )

        self.draft(
            [
                self.condition("Power", item_id=source_item_id),
                self.condition("Battery", draft_item_id=str(uuid4())),
            ],
            checklist_id=checklist_id,
            source_version_id=source_version_id,
        )
        self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )

        def stale_save(operation_id):
            request = RequestFactory().post(
                f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/save/",
                data={
                    "operation_id": operation_id,
                    "checklist_id": checklist_id,
                    "source_version_id": source_version_id,
                    "expected_revision": "0",
                    "expected_draft_id": "",
                    "item_id": [source_item_id],
                    "draft_item_id": [""],
                    "item_name": ["Power"],
                    "instructions": [""],
                    "kind": ["condition"],
                    "expected_count": [""],
                    "unit": [""],
                    "minimum": [""],
                    "maximum": [""],
                    "position": ["1"],
                },
            )
            request.cya_user = self.admin
            return checklist_pages.save_draft(request, self.asset_id)

        first_refusal = stale_save(str(uuid4()))
        self.assertEqual(first_refusal.status_code, 409)
        self.assertContains(
            first_refusal, f'name="checklist_id" value="{checklist_id}"', status_code=409
        )
        self.assertContains(
            first_refusal,
            f'name="source_version_id" value="{source_version_id}"',
            status_code=409,
        )
        self.assertContains(first_refusal, 'name="expected_revision" value="0"', status_code=409)
        self.assertContains(first_refusal, 'name="expected_draft_id" value=""', status_code=409)
        self.assertContains(first_refusal, "Reload the latest draft", status_code=409)
        self.assertFalse(EquipmentChecklistDraft.objects.filter(asset_id=self.asset_id).exists())

        second_refusal = stale_save(str(uuid4()))
        self.assertEqual(second_refusal.status_code, 409)
        self.assertContains(
            second_refusal,
            f'name="checklist_id" value="{checklist_id}"',
            status_code=409,
        )
        self.assertContains(
            second_refusal,
            f'name="source_version_id" value="{source_version_id}"',
            status_code=409,
        )
        self.assertContains(second_refusal, 'name="expected_revision" value="0"', status_code=409)
        self.assertFalse(EquipmentChecklistDraft.objects.filter(asset_id=self.asset_id).exists())

    def test_stale_publish_parse_error_preserves_revision_and_reload(self):
        first_draft = self.draft([self.condition("First draft", draft_item_id=str(uuid4()))])
        expected_draft_id = first_draft.body["draft_id"]
        self.draft(
            [self.condition("Other person's saved change", draft_item_id=str(uuid4()))],
            expected_revision=1,
        )
        request = RequestFactory().post(
            f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/publish/",
            data={
                "operation_id": str(uuid4()),
                "expected_revision": "1",
                "expected_draft_id": expected_draft_id,
                "effective_at": "not-a-time",
            },
        )
        request.cya_user = self.admin

        response = checklist_pages.publish_draft(request, self.asset_id)

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'name="expected_revision" value="1"', status_code=400)
        self.assertContains(response, "Reload the latest draft", status_code=400)

    def test_recreated_draft_rejects_stale_save_publish_and_discard(self):
        original = self.draft([self.condition("Original", draft_item_id=str(uuid4()))])
        old_draft_id = original.body["draft_id"]
        self.command(
            checklist_commands.discard_checklist_draft,
            asset_id=self.asset_id,
            checklist_id=None,
            expected_revision=1,
            expected_draft_id=old_draft_id,
        )
        replacement = self.draft([self.condition("Replacement", draft_item_id=str(uuid4()))])
        self.assertNotEqual(replacement.body["draft_id"], old_draft_id)
        self.assertEqual(replacement.body["revision"], 1)

        for command in (
            checklist_commands.save_checklist_draft,
            checklist_commands.publish_checklist_draft,
            checklist_commands.discard_checklist_draft,
        ):
            with self.subTest(command=command.__name__):
                values = {
                    "asset_id": self.asset_id,
                    "expected_revision": 1,
                    "expected_draft_id": old_draft_id,
                }
                if command is checklist_commands.save_checklist_draft:
                    values["items"] = [
                        self.condition("Stale replacement", draft_item_id=str(uuid4()))
                    ]
                elif command is checklist_commands.publish_checklist_draft:
                    values["effective_at"] = None
                else:
                    values["checklist_id"] = None
                with self.assertRaises(CommandRefused) as stale:
                    self.command(command, **values)
                self.assertEqual(stale.exception.reason_code, "STALE_CHECKLIST_DRAFT")

        current = EquipmentChecklistDraft.objects.get(asset_id=self.asset_id)
        self.assertEqual(str(current.id), replacement.body["draft_id"])
        self.assertEqual(current.items[0]["name"], "Replacement")

    def test_invalid_discard_revision_fails_closed_with_reload(self):
        current_draft = self.draft([self.condition("Current draft", draft_item_id=str(uuid4()))])
        request = RequestFactory().post(
            f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/discard/",
            data={
                "operation_id": str(uuid4()),
                "checklist_id": "",
                "expected_revision": "not-a-number",
                "expected_draft_id": current_draft.body["draft_id"],
            },
        )
        request.cya_user = self.admin

        response = checklist_pages.discard_draft(request, self.asset_id)

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'name="expected_revision" value="-1"', status_code=400)
        self.assertContains(response, "Reload the latest draft", status_code=400)
        self.assertEqual(EquipmentChecklistDraft.objects.get(asset_id=self.asset_id).revision, 1)

    def test_invalid_save_revision_uses_a_safe_message_and_keeps_references(self):
        checklist_id = str(uuid4())
        source_version_id = str(uuid4())
        request = RequestFactory().post(
            f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/save/",
            data={
                "operation_id": str(uuid4()),
                "checklist_id": checklist_id,
                "source_version_id": source_version_id,
                "expected_revision": "not-a-number",
                "expected_draft_id": "",
                "item_id": [""],
                "draft_item_id": [""],
                "item_name": ["My item"],
                "instructions": ["Keep my text"],
                "kind": ["condition"],
                "expected_count": [""],
                "unit": [""],
                "minimum": [""],
                "maximum": [""],
                "position": ["1"],
            },
        )
        request.cya_user = self.admin

        response = checklist_pages.save_draft(request, self.asset_id)

        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response, "The checklist draft changed. Reload the page.", status_code=400
        )
        self.assertNotContains(response, "invalid literal", status_code=400)
        self.assertContains(
            response,
            f'name="checklist_id" value="{checklist_id}"',
            status_code=400,
        )
        self.assertContains(
            response,
            f'name="source_version_id" value="{source_version_id}"',
            status_code=400,
        )
        self.assertContains(response, "Keep my text", status_code=400)

    def test_item_fields_that_do_not_match_kind_are_refused_with_item_name(self):
        request = RequestFactory().post(
            f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/save/",
            data={
                "operation_id": str(uuid4()),
                "checklist_id": "",
                "source_version_id": "",
                "expected_revision": "0",
                "item_id": [""],
                "draft_item_id": [str(uuid4())],
                "item_name": ["Pressure gauge"],
                "instructions": [""],
                "kind": ["condition"],
                "expected_count": ["2"],
                "unit": [""],
                "minimum": [""],
                "maximum": [""],
                "position": ["3"],
            },
        )
        request.cya_user = self.admin

        response = checklist_pages.save_draft(request, self.asset_id)

        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response,
            "Pressure gauge has values that do not match its selected kind.",
            status_code=400,
        )
        self.assertEqual(EquipmentChecklistDraft.objects.filter(asset_id=self.asset_id).count(), 0)

    def test_invalid_post_keeps_measurement_values_on_the_page(self):
        request = RequestFactory().post(
            f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/save/",
            data={
                "operation_id": str(uuid4()),
                "checklist_id": "",
                "source_version_id": "",
                "expected_revision": "0",
                "item_id": [""],
                "draft_item_id": [str(uuid4())],
                "item_name": ["Pressure gauge"],
                "instructions": ["Keep the submitted range"],
                "kind": ["measurement"],
                "expected_count": [""],
                "unit": ["psi"],
                "minimum": ["11"],
                "maximum": ["21"],
                "position": ["invalid"],
            },
        )
        request.cya_user = self.admin

        response = checklist_pages.save_draft(request, self.asset_id)

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'value="11"', status_code=400)
        self.assertContains(response, 'value="21"', status_code=400)
        self.assertContains(response, 'value="psi"', status_code=400)
        self.assertContains(response, "Keep the submitted range", status_code=400)

    def test_unknown_post_field_is_rejected(self):
        request = RequestFactory().post(
            f"/equipment-maintenance/assets/{self.asset_id}/checklist/draft/save/",
            data={
                "operation_id": str(uuid4()),
                "expected_revision": "0",
                "unexpected_field": "must not be accepted",
            },
        )
        request.cya_user = self.admin

        response = checklist_pages.save_draft(request, self.asset_id)

        self.assertEqual(response.status_code, 400)
        self.assertNotContains(response, "must not be accepted", status_code=400)

    def test_draft_can_be_discarded_after_asset_retirement(self):
        self.draft([self.condition("Power", draft_item_id=str(uuid4()))])
        self.command(
            assets.retire_equipment_asset,
            asset_id=self.asset_id,
            revision=1,
            reason="No longer in service",
        )

        result = self.command(
            checklist_commands.discard_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
        )

        self.assertEqual(result.body["code"], "DISCARDED")
        self.assertFalse(EquipmentChecklistDraft.objects.filter(asset_id=self.asset_id).exists())

    def test_scheduled_version_blocks_a_version_with_an_earlier_effective_time(self):
        self.draft([self.condition("Power", draft_item_id=str(uuid4()))])
        first_effective = timezone.now() + timedelta(days=3)
        first = self.command(
            checklist_commands.publish_checklist_draft,
            asset_id=self.asset_id,
            expected_revision=1,
            effective_at=first_effective,
        )
        first_item_id = EquipmentChecklistVersionItem.objects.get(
            version_id=first.body["version_id"]
        ).item_id
        self.draft(
            [self.condition("Power", item_id=str(first_item_id))],
            checklist_id=first.body["checklist_id"],
            source_version_id=first.body["version_id"],
        )

        with self.assertRaises(CommandRefused) as caught:
            self.command(
                checklist_commands.publish_checklist_draft,
                asset_id=self.asset_id,
                expected_revision=1,
                effective_at=timezone.now() + timedelta(days=2),
            )

        self.assertEqual(caught.exception.reason_code, "SCHEDULED_VERSION_BLOCKS_EARLIER")

    def test_reverse_migrations_refuse_while_a_draft_row_exists(self):
        self.draft([self.condition("Power", draft_item_id=str(uuid4()))])
        editor = SimpleNamespace(connection=connection)
        apps = importlib.import_module("django.apps").apps

        equipment_guard = importlib.import_module(
            "cya.equipment_maintenance.migrations.0002_database_rules"
        ).refuse_reverse_with_rows
        module_links_guard = importlib.import_module(
            "cya.module_links.migrations.0009_equipment_checklists"
        ).refuse_reverse_with_rows

        with self.assertRaisesRegex(RuntimeError, "cannot reverse equipment checklist tables"):
            equipment_guard(apps, editor)
        with self.assertRaisesRegex(RuntimeError, "cannot reverse cya_module_links"):
            module_links_guard(apps, editor)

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
