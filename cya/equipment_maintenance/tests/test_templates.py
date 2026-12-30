"""Checklist templates, applying one and copying a checklist (SPEC §11.12 EQC-6, issue #835)."""

import importlib
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date, time, timedelta
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, connections
from django.utils import timezone

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.equipment_maintenance import (
    check_templates,
    checklist_commands,
    checklist_copies,
    schedules,
)
from cya.equipment_maintenance.models import (
    EquipmentChecklist,
    EquipmentChecklistDraft,
    EquipmentChecklistItem,
    EquipmentChecklistOpen,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
    EquipmentCheckSchedule,
    EquipmentCheckTemplate,
)
from cya.equipment_maintenance.tests.test_schedules import DAILY, KINDS, ScheduleCase
from cya.maintenance import assets
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.check_schedule import DAY, HOUR
from cya.routing.modules import EQUIPMENT_MAINTENANCE, INVENTORY, test_agency_modules
from cya.testing.agency_case import other_agency
from cya.testing.equipment_checks import open_equipment_checks

ITEMS = [
    {"name": "Vacuum", "kind": "measurement", "unit": "mmHg", "minimum": "300", "maximum": ""},
    {"name": "Canisters", "kind": "count", "expected_count": 2, "unit": "canisters"},
    {"name": "Case", "kind": "condition", "instructions": "Look for cracks"},
    {"name": "Filter", "kind": "expiration_date"},
]
MONTHLY = {
    "repeat": "months",
    "weekdays": [],
    "every": 1,
    "due_time": time(8),
    "window_seconds": 3 * DAY,
    "grace_seconds": 3 * DAY,
}
FIRST = date(2027, 1, 31)


class TemplateCase(ScheduleCase):
    """The base case, whose asset has a checklist, and assets that have none."""

    def save(self, user=None, operation_id=None, **values):
        return self.run_as(
            user or self.admin,
            check_templates.save_template,
            operation_id=operation_id,
            **{"name": "Portable suction unit", "items": ITEMS, "schedule": MONTHLY, **values},
        )

    def template(self, **values):
        saved = self.save(**values).body
        return EquipmentCheckTemplate.objects.get(
            template_key=saved["template_id"], revision=saved["revision"]
        )

    def pumps(self, count=2):
        return [self.new_asset(uuid4().hex[:8], f"Suction pump {i}") for i in range(count)]

    def apply(self, template, asset_ids, *, user=None, operation_id=None, **values):
        return self.run_as(
            user or self.admin,
            check_templates.apply_template,
            operation_id=operation_id,
            **{
                "template_id": str(template.template_key),
                "expected_revision": template.revision,
                "asset_ids": asset_ids,
                "skipped": {},
                "first_date": FIRST if template.schedule else None,
                **values,
            },
        )

    def copy(self, target, *, source=None, keep=False, user=None, operation_id=None, **values):
        source = source or self.asset_id
        found = checklist_copies.source_of(str(self.org.pk), source, timezone.now())
        kept = {"schedule_id": found[3].pk, "first_date": FIRST} if keep else {}
        return self.run_as(
            user or self.admin,
            checklist_copies.copy_checklist,
            operation_id=operation_id,
            **{
                "asset_id": target,
                "source_asset_id": source,
                "source_version_id": found[1].pk if found else str(uuid4()),
                **kept,
                **values,
            },
        )

    def draft_of(self, asset_id):
        return EquipmentChecklistDraft.objects.get(asset_id=asset_id)

    def publish_draft(self, asset_id, **values):
        draft = self.draft_of(asset_id)
        return self.run_as(
            self.admin,
            checklist_commands.publish_checklist_draft,
            asset_id=asset_id,
            expected_revision=draft.revision,
            expected_draft_id=str(draft.pk),
            **values,
        )

    def items_of(self, asset_id):
        """What each item of the asset's newest version says, in order."""
        version = EquipmentChecklistVersion.objects.filter(asset_id=asset_id).latest("revision")
        rows = EquipmentChecklistVersionItem.objects.filter(version_id=version.pk)
        return [checklist_copies.item_values(row) for row in rows.order_by("position")]

    def retire(self, asset_id):
        self.run_as(
            self.admin,
            assets.retire_equipment_asset,
            asset_id=asset_id,
            revision=1,
            reason="Broken",
        )

    def assertRefusedBy(self, code, change, *args, field=None, **values):
        tables = (EquipmentCheckTemplate, EquipmentChecklist, EquipmentChecklistDraft)
        before = [table.objects.count() for table in tables]
        with self.assertRaises(CommandRefused) as caught:
            change(*args, **values)
        self.assertEqual(caught.exception.reason_code, code)
        self.assertEqual(getattr(caught.exception, "field", None), field)
        self.assertEqual([table.objects.count() for table in tables], before)
        failed = AuditEvent.objects.filter(organization=self.org, outcome="FAILED")
        self.assertTrue(failed.filter(reason_code=code).exists())


class TemplateTests(TemplateCase):
    def test_a_template_keeps_its_items_in_order_and_its_schedule(self):
        template = self.template()
        self.assertEqual((template.revision, template.active), (1, True))
        self.assertEqual(
            [item["name"] for item in template.items], ["Vacuum", "Canisters", "Case", "Filter"]
        )
        self.assertFalse({"item_id", "draft_item_id"} & set().union(*template.items))
        self.assertNotIn("first_date", template.schedule)
        self.assertEqual(
            schedules.build_schedule(**MONTHLY, first_date=FIRST),
            check_templates.schedule_for(template, FIRST),
        )
        self.assertIsNone(self.template(schedule=None).schedule)

    def test_each_change_is_kept_as_a_revision(self):
        first = self.template()
        named = {"template_id": str(first.template_key)}
        self.save(**named, expected_revision=1, name="Suction unit", items=ITEMS[:2])
        for revision, active in ((2, False), (3, True)):
            self.run_as(
                self.admin,
                check_templates.set_template_active,
                **named,
                expected_revision=revision,
                active=active,
            )
        rows = list(check_templates.template_revisions(str(self.org.pk), first.template_key))
        self.assertEqual(
            [(row.revision, row.name, row.active, len(row.items)) for row in rows],
            [
                (1, "Portable suction unit", True, 4),
                (2, "Suction unit", True, 2),
                (3, "Suction unit", False, 2),
                (4, "Suction unit", True, 2),
            ],
        )
        self.assertEqual(check_templates.templates(str(self.org.pk)), rows[-1:])
        changed = AuditEvent.objects.get(
            organization=self.org,
            action="EQUIPMENT_CHECK_TEMPLATE_SAVE",
            prior_snapshot__isnull=False,
        )
        self.assertEqual(changed.prior_snapshot["values"]["name"], "Portable suction unit")
        self.assertEqual(changed.new_snapshot["values"]["name"], "Suction unit")

    def test_what_a_template_cannot_say(self):
        condition = {"name": "Case", "kind": "condition"}
        for code, values in (
            ("INVALID_TEMPLATE_NAME", {"name": " "}),
            ("INVALID_TEMPLATE_NAME", {"name": None}),
            ("INVALID_TEMPLATE_NAME", {"name": "x" * 201}),
            ("TEMPLATE_NEEDS_ITEMS", {"items": []}),
            ("INVALID_CHECKLIST_ITEMS", {"items": "Case"}),
            ("INVALID_CHECKLIST_ITEMS", {"items": [condition] * 101}),
            ("INVALID_CHECKLIST_ITEM", {"items": ["Case"]}),
            ("INVALID_CHECKLIST_ITEM", {"items": [{**condition, "section": "Bag"}]}),
            ("INVALID_CHECKLIST_ITEM", {"items": [{**condition, "items": [condition]}]}),
            ("INVALID_CHECKLIST_ITEM", {"items": [{**condition, "item_id": str(uuid4())}]}),
            ("INVALID_CHECKLIST_ITEM", {"items": [{**condition, "draft_item_id": str(uuid4())}]}),
        ):
            with self.subTest(code, **values):
                self.assertRefusedBy(code, self.save, **values)
        for message, item in (
            ("Item 2: The item cannot be read", "Case"),
            ("Case: It is an item of a checklist", {**condition, "item_id": str(uuid4())}),
            ("Case: An item has fields the form does not allow", {**condition, "section": "Bag"}),
            ("Item 2: Enter a valid item name", {**condition, "name": " "}),
        ):
            with self.subTest(message), self.assertRaisesMessage(CommandRefused, message):
                self.save(items=[condition, item])
        for field, schedule in (
            ("repeat", {}),
            ("repeat", {**MONTHLY, "first_date": FIRST}),
            ("repeat", "monthly"),
            ("every", {**MONTHLY, "every": 0}),
            ("due_time", {**MONTHLY, "due_time": "08:00"}),
        ):
            with self.subTest(field, schedule=schedule):
                self.assertRefusedBy(
                    "INVALID_CHECK_SCHEDULE", self.save, field=field, schedule=schedule
                )
        self.assertRefusedBy(
            "SCHEDULE_OVERLAP",
            self.save,
            field="overlap",
            schedule={**MONTHLY, "grace_seconds": 25 * DAY},
        )

    def test_a_change_needs_the_revision_that_the_person_saw(self):
        template = self.template()
        named = {"template_id": str(template.template_key)}
        self.assertRefusedBy("NO_CHANGE", self.save, **named, expected_revision=1)
        self.save(**named, expected_revision=1, name="Suction unit")
        self.assertRefusedBy("STALE_CHECK_TEMPLATE", self.save, **named, expected_revision=1)
        for reference in (
            {"template_id": "x", "expected_revision": 1},
            {**named, "expected_revision": "2"},
            {**named, "expected_revision": True},
            {**named},
        ):
            with self.subTest(**reference):
                self.assertRefusedBy("INVALID_TEMPLATE_REFERENCE", self.save, **reference)
        self.assertRefusedBy(
            "TEMPLATE_NOT_FOUND", self.save, template_id=str(uuid4()), expected_revision=1
        )

    def test_a_repeated_operation_adds_nothing(self):
        operation_id = str(uuid4())
        first = self.save(operation_id=operation_id)
        again = self.save(operation_id=operation_id)
        self.assertTrue(again.replayed)
        self.assertEqual(again.body, first.body)
        self.assertTrue(self.save(operation_id=operation_id, name="Other").operation_reused)
        self.assertEqual(EquipmentCheckTemplate.objects.count(), 1)


class ApplyTests(TemplateCase):
    def test_each_asset_gets_a_checklist_of_its_own(self):
        """AC-74(3): four suction units in one step."""
        Organization.objects.filter(pk=self.org.pk).update(station_zone="America/New_York")
        template, pumps = self.template(), self.pumps(4)
        self.apply(template, pumps)
        opened = EquipmentChecklistOpen.objects.filter(asset_id__in=pumps)
        self.assertEqual(len({row.checklist_id for row in opened}), 4)
        identities = set()
        for asset_id in pumps:
            with self.subTest(asset_id):
                self.assertEqual(self.items_of(asset_id)[1:], template.items[1:])
                self.assertEqual(self.items_of(asset_id)[0]["measurement_min"], "300.000")
                version = EquipmentChecklistVersion.objects.get(asset_id=asset_id)
                self.assertEqual(version.effective_at, version.recorded_at)
                schedule = EquipmentCheckSchedule.objects.get(asset_id=asset_id)
                self.assertEqual(schedule.effective_at, version.effective_at)
                self.assertEqual((schedule.revision, schedule.zone), (1, "America/New_York"))
                self.assertEqual(schedule.first_date, FIRST)
                items = EquipmentChecklistItem.objects.filter(asset_id=asset_id)
                identities |= {row.pk for row in items}
        self.assertEqual(len(identities), 16)
        self.assertFalse(EquipmentChecklistDraft.objects.filter(asset_id__in=pumps).exists())
        applied = AuditEvent.objects.get(
            organization=self.org, action="EQUIPMENT_CHECK_TEMPLATE_APPLY", outcome="SUCCEEDED"
        )
        self.assertEqual(set(applied.new_snapshot["values"]["checklists"]), set(pumps))

    def test_afterwards_neither_changes_the_other(self):
        template, (first, second) = self.template(schedule=None), self.pumps()
        self.apply(template, [first, second])
        before = self.items_of(second)
        named = {"template_id": str(template.template_key)}
        self.save(**named, expected_revision=1, items=ITEMS[:1], schedule=None)
        version = EquipmentChecklistVersion.objects.get(asset_id=first)
        self.run_as(
            self.admin,
            checklist_commands.save_checklist_draft,
            asset_id=first,
            checklist_id=str(version.checklist_id),
            source_version_id=str(version.pk),
            items=[{"name": "Only this", "kind": "condition", "draft_item_id": str(uuid4())}],
        )
        self.publish_draft(first)
        self.assertEqual([item["name"] for item in self.items_of(first)], ["Only this"])
        self.assertEqual(self.items_of(second), before)
        latest = check_templates.template_revisions(str(self.org.pk), template.template_key).last()
        self.assertEqual([item["name"] for item in latest.items], ["Vacuum"])

    def test_a_change_after_the_preview_refuses_all(self):
        """AC-74(3): none, when one of them got a checklist, a draft or was retired meanwhile."""
        template = self.template()

        def draft(asset_id):
            self.run_as(
                self.admin,
                checklist_commands.save_checklist_draft,
                asset_id=asset_id,
                items=[],
            )

        for change in (self.publish, draft, self.retire):
            with self.subTest(change.__name__):
                pumps = self.pumps(3)
                change(pumps[1])
                self.assertRefusedBy("TEMPLATE_ASSETS_CHANGED", self.apply, template, pumps)

    def test_what_was_left_out_has_to_be_as_the_preview_said(self):
        template = self.template()
        start, retired, drafted = self.pumps(3)
        self.retire(retired)
        self.copy(drafted)
        why = {self.asset_id: "CHECKLIST", retired: "RETIRED", drafted: "DRAFT"}
        for wrong in ({**why, drafted: "CHECKLIST"}, {**why, self.new_asset("N", "New"): "DRAFT"}):
            with self.subTest(wrong):
                self.assertRefusedBy(
                    "TEMPLATE_ASSETS_CHANGED", self.apply, template, [start], skipped=wrong
                )
        self.apply(template, [start], skipped=why)
        self.assertEqual(EquipmentChecklistOpen.objects.count(), 2)

    def test_the_lists_themselves_are_checked(self):
        template, (first, second) = self.template(), self.pumps()
        for code, asset_ids, skipped in (
            ("TEMPLATE_ASSET_COUNT", [], {}),
            ("TEMPLATE_ASSET_COUNT", [str(uuid4()) for _ in range(101)], {}),
            ("INVALID_CHECKLIST_REFERENCE", [first, first], {}),
            ("INVALID_CHECKLIST_REFERENCE", [first], {first: "DRAFT"}),
            ("INVALID_CHECKLIST_REFERENCE", ["pump"], {}),
            ("INVALID_CHECKLIST_REFERENCE", [first], [second]),
            ("INVALID_CHECKLIST_REFERENCE", None, {}),
            ("ASSET_NOT_FOUND", [first, str(uuid4())], {}),
        ):
            with self.subTest(code, asset_ids=str(asset_ids)[:60]):
                self.assertRefusedBy(code, self.apply, template, asset_ids, skipped=skipped)

    def test_only_the_newest_revision_in_use_is_applied(self):
        template, pumps = self.template(), self.pumps()
        named = {"template_id": str(template.template_key)}
        self.save(**named, expected_revision=1, name="Suction unit")
        self.assertRefusedBy("STALE_CHECK_TEMPLATE", self.apply, template, pumps)
        self.run_as(
            self.admin,
            check_templates.set_template_active,
            **named,
            expected_revision=2,
            active=False,
        )
        self.assertRefusedBy(
            "CHECK_TEMPLATE_NOT_IN_USE", self.apply, template, pumps, expected_revision=3
        )

    def test_the_first_date_belongs_to_a_schedule(self):
        pumps, wrong = self.pumps(), {"field": "first_date"}
        with_one, without = self.template(), self.template(schedule=None)
        for template, first_date in (
            (with_one, None),
            (with_one, "2027-01-31"),
            (with_one, date(2200, 1, 1)),
            (without, FIRST),
        ):
            with self.subTest(first_date):
                self.assertRefusedBy(
                    "INVALID_CHECK_SCHEDULE",
                    self.apply,
                    template,
                    pumps,
                    first_date=first_date,
                    **wrong,
                )
        self.apply(without, pumps)
        self.assertFalse(EquipmentCheckSchedule.objects.exists())

    def test_the_first_date_can_make_the_schedule_overlap(self):
        """From February on, three months are a day shorter than from January."""
        close = {**MONTHLY, "every": 3, "window_seconds": 45 * DAY, "grace_seconds": 44 * DAY}
        template, pumps = self.template(schedule=close), self.pumps()
        self.assertRefusedBy(
            "SCHEDULE_OVERLAP",
            self.apply,
            template,
            pumps,
            first_date=date(2027, 2, 1),
            field="overlap",
        )
        self.apply(template, pumps, first_date=date(2027, 1, 1))

    def test_a_repeated_operation_starts_nothing_twice(self):
        template, pumps, operation_id = self.template(), self.pumps(), str(uuid4())
        first = self.apply(template, pumps, operation_id=operation_id)
        again = self.apply(template, pumps, operation_id=operation_id)
        self.assertTrue(again.replayed)
        self.assertEqual(again.body, first.body)
        self.assertEqual(EquipmentChecklist.objects.filter(asset_id__in=pumps).count(), 2)

    def test_two_at_once_start_each_checklist_once(self):
        template, pumps, ready = self.template(), self.pumps(), Barrier(2)

        def attempt(asset_ids):
            try:
                ready.wait(timeout=20)
                self.apply(template, asset_ids)
                return "APPLIED"
            except CommandRefused as refusal:
                return refusal.reason_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(copy_context().run, attempt, order) for order in (pumps, pumps[::-1])
            ]
            outcomes = sorted(job.result(timeout=60) for job in jobs)
        self.assertEqual(outcomes, ["APPLIED", "TEMPLATE_ASSETS_CHANGED"])
        self.assertEqual(EquipmentChecklist.objects.filter(asset_id__in=pumps).count(), 2)


class CopyTests(TemplateCase):
    def test_a_copy_is_a_draft_with_the_same_items_and_nothing_else(self):
        """AC-74(4)."""
        source, target = self.pumps()
        self.apply(self.template(), [source])
        self.copy(target, source=source)
        draft = self.draft_of(target)
        self.assertEqual((draft.revision, draft.checklist_id, draft.schedule), (1, None, None))
        self.assertFalse(EquipmentChecklistOpen.objects.filter(asset_id=target).exists())
        self.publish_draft(target)
        self.assertEqual(self.items_of(target), self.items_of(source))
        identities = [
            set(EquipmentChecklistItem.objects.filter(asset_id=pk).values_list("pk", flat=True))
            for pk in (source, target)
        ]
        self.assertFalse(identities[0] & identities[1])
        self.assertFalse(EquipmentCheckSchedule.objects.filter(asset_id=target).exists())

    def test_a_kept_schedule_comes_with_the_first_version(self):
        self.set(**KINDS["chosen days"])
        (target,) = self.pumps(1)
        self.copy(target, keep=True)
        self.assertFalse(EquipmentCheckSchedule.objects.filter(asset_id=target).exists())
        later = timezone.now() + timedelta(days=3)
        self.publish_draft(target, effective_at=later)
        row, source = EquipmentCheckSchedule.objects.get(asset_id=target), self.rows()[0]
        self.assertEqual((row.revision, row.event, row.first_date), (1, "SET", FIRST))
        self.assertEqual(row.effective_at, later)
        for name in ("repeat", "weekdays", "every", "due_time", "window_seconds", "grace_seconds"):
            self.assertEqual(getattr(row, name), getattr(source, name), name)
        # From here on it is an ordinary schedule.
        self.checklist_id = str(row.checklist_id)
        after = (later + timedelta(days=1)).replace(tzinfo=None)
        self.set(asset_id=target, revision=1, due_time=time(9), effective_at=after)
        self.assertEqual([row.due_time.hour for row in self.rows()], [7, 9])

    def test_the_draft_keeps_the_schedule_until_it_is_left_out(self):
        self.set()
        (target,) = self.pumps(1)
        self.copy(target, keep=True)

        def save(**values):
            draft = self.draft_of(target)
            items = [{"name": "Case", "kind": "condition", "draft_item_id": str(uuid4())}]
            self.run_as(
                self.admin,
                checklist_commands.save_checklist_draft,
                asset_id=target,
                expected_revision=draft.revision,
                expected_draft_id=str(draft.pk),
                items=items,
                **values,
            )
            return self.draft_of(target).schedule

        self.assertEqual(save()["first_date"], "2027-01-31")
        self.assertRefusedBy("INVALID_CHECKLIST_ITEMS", save, leave_out_schedule="1")
        self.assertIsNone(save(leave_out_schedule=True))
        self.publish_draft(target)
        self.assertFalse(EquipmentCheckSchedule.objects.filter(asset_id=target).exists())

    def test_which_schedule_is_copied(self):
        def shown():
            row = checklist_copies.source_of(str(self.org.pk), self.asset_id, timezone.now())[3]
            return row and row.due_time.hour

        soon = (timezone.now() + timedelta(days=5)).replace(tzinfo=None)
        self.assertIsNone(shown())
        self.set(due_time=time(6), effective_at=soon)
        self.assertEqual(shown(), 6)
        self.assertRefused("STALE_CHECK_SCHEDULE", self.set)
        with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(days=6)):
            self.assertEqual(shown(), 6)
            self.set(revision=1, due_time=time(7), effective_at=soon + timedelta(days=9))
            self.assertEqual(shown(), 6)
            self.end(revision=2, effective_at=soon + timedelta(days=10))
        with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(days=30)):
            self.assertIsNone(shown())

    def test_the_source_has_to_be_as_the_person_saw_it(self):
        self.set()
        (target,) = self.pumps(1)
        found = checklist_copies.source_of(str(self.org.pk), self.asset_id, timezone.now())
        seen = {"source_version_id": found[1].pk}
        kept = {**seen, "schedule_id": found[3].pk, "first_date": FIRST}
        self.set(revision=1, due_time=time(9))
        self.assertRefusedBy("COPY_SOURCE_CHANGED", self.copy, target, **kept)
        version = found[1]
        self.run_as(
            self.admin,
            checklist_commands.save_checklist_draft,
            asset_id=self.asset_id,
            checklist_id=self.checklist_id,
            source_version_id=str(version.pk),
            items=[{"name": "New", "kind": "condition", "draft_item_id": str(uuid4())}],
        )
        self.publish_draft(self.asset_id, effective_at=timezone.now() + timedelta(days=9))
        self.assertRefusedBy("COPY_SOURCE_CHANGED", self.copy, target, **seen)
        # The newest version is the one that is copied, also while it still waits.
        self.copy(target)
        self.assertEqual([item["name"] for item in self.draft_of(target).items], ["New"])

    def test_an_ended_checklist_is_no_source_and_a_retired_asset_is(self):
        first, second = self.pumps()
        self.retire(self.asset_id)
        self.copy(first)
        self.run_as(
            self.admin,
            checklist_commands.end_checklist,
            asset_id=self.asset_id,
            checklist_id=self.checklist_id,
            reason="Replaced",
        )
        self.assertRefusedBy("COPY_SOURCE_CHANGED", self.copy, second)
        self.assertRefusedBy("COPY_SOURCE_CHANGED", self.copy, second, source=first)

    def test_an_asset_that_cannot_start_one_gets_no_copy(self):
        drafted, retired = self.pumps()
        self.copy(drafted)
        self.retire(retired)
        for code, target in (
            ("CHECKLIST_EXISTS", self.asset_id),
            ("CHECKLIST_EXISTS", drafted),
            ("ASSET_RETIRED", retired),
            ("ASSET_NOT_FOUND", str(uuid4())),
            ("INVALID_CHECKLIST_REFERENCE", "pump"),
        ):
            with self.subTest(code, target=target):
                self.assertRefusedBy(code, self.copy, target)
        (target,) = self.pumps(1)
        self.assertRefusedBy("INVALID_CHECKLIST_REFERENCE", self.copy, target, schedule_id="x")

    def test_a_kept_schedule_needs_its_new_first_date(self):
        self.set()
        (target,) = self.pumps(1)
        for first_date in (None, "2027-01-31", date(1899, 1, 1)):
            with self.subTest(first_date):
                self.assertRefusedBy(
                    "INVALID_CHECK_SCHEDULE",
                    self.copy,
                    target,
                    keep=True,
                    first_date=first_date,
                    field="first_date",
                )

    def test_a_repeated_operation_makes_one_draft(self):
        (target,), operation_id = self.pumps(1), str(uuid4())
        first = self.copy(target, operation_id=operation_id)
        again = self.copy(target, operation_id=operation_id)
        self.assertTrue(again.replayed)
        self.assertEqual(again.body, first.body)


class RightsTests(TemplateCase):
    def commands(self, user):
        template, (first, second) = self.template(), self.pumps()
        named = {"template_id": str(template.template_key), "expected_revision": 1}
        return {
            "save": lambda: self.save(user=user, **named, name="Other"),
            "active": lambda: self.run_as(
                user, check_templates.set_template_active, **named, active=False
            ),
            "apply": lambda: self.apply(template, [first], user=user),
            "copy": lambda: self.copy(second, user=user),
        }

    def assertAllDenied(self, commands):
        for name, command in commands.items():
            with self.subTest(name), self.assertRaises(CommandDenied):
                command()

    def test_every_command_needs_manage_checks(self):
        # With the starting grants a crew member may check equipment and not set it up (MAZ-2).
        self.assertAllDenied(self.commands(self.crew))
        denied = AuditEvent.objects.filter(organization=self.org, outcome="DENIED")
        self.assertEqual(denied.count(), 4)

    def test_closed_or_without_the_module_every_command_is_refused(self):
        commands = self.commands(self.admin)
        with open_equipment_checks(False):
            self.assertAllDenied(commands)
        with (
            test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY}),
        ):
            self.assertAllDenied(commands)

    def test_nothing_of_another_agency_is_used(self):
        org, user = other_agency()
        self.enterContext(test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(org.pk)))
        bootstrap_maintenance_access(str(org.pk), EQUIPMENT_MAINTENANCE)
        theirs = self.new_asset("THEIRS", "Their pump", user=user)
        their_source = self.new_asset("THEIRS-2", "Their monitor", user=user)
        self.publish(their_source, user=user)
        their_template = EquipmentCheckTemplate.objects.get(
            template_key=self.save(user=user).body["template_id"]
        )
        (ours,) = self.pumps(1)
        self.assertRefusedBy("TEMPLATE_NOT_FOUND", self.apply, their_template, [ours])
        self.assertRefusedBy(
            "TEMPLATE_NOT_FOUND",
            self.save,
            template_id=str(their_template.template_key),
            expected_revision=1,
        )
        self.assertRefusedBy("ASSET_NOT_FOUND", self.apply, self.template(), [ours, theirs])
        self.assertRefusedBy("ASSET_NOT_FOUND", self.copy, ours, source=their_source)
        self.assertEqual(check_templates.templates(str(org.pk)), [their_template])


class DatabaseTests(TemplateCase):
    """The database's own rules."""

    def receipt(self, command_type):
        return CommandReceipt.objects.filter(
            organization=self.org, command_type=command_type
        ).latest("recorded_at")

    def insert(self, receipt, **values):
        return EquipmentCheckTemplate.objects.create(
            **{
                "organization": self.org,
                "template_key": str(uuid4()),
                "revision": 1,
                "name": "Suction unit",
                "active": True,
                "items": [{"name": "Case", "kind": "condition", "instructions": ""}],
                "recorded_at": receipt.recorded_at,
                "command": receipt,
                "actor_user": self.admin,
                **values,
            }
        )

    def test_a_template_revision_follows_the_last_one_under_its_own_receipt(self):
        template = self.template()
        receipt = self.receipt("EQUIPMENT_CHECK_TEMPLATE_SAVE")
        other = self.receipt("EQUIPMENT_CHECKLIST_PUBLISH")
        for name, given, values in (
            ("a first revision that is not 1", receipt, {"revision": 2}),
            ("the same revision again", receipt, {"template_key": template.template_key}),
            (
                "a revision left out",
                receipt,
                {"template_key": template.template_key, "revision": 3},
            ),
            ("the receipt of another command", other, {}),
            ("another person than the receipt's", receipt, {"actor_user": self.crew}),
            (
                "another time than the receipt's",
                receipt,
                {"recorded_at": receipt.recorded_at + timedelta(seconds=1)},
            ),
            ("no name", receipt, {"name": " "}),
            ("no items", receipt, {"items": []}),
            ("items that are no list", receipt, {"items": {"name": "Case"}}),
        ):
            with self.subTest(name), self.assertRaises(DatabaseError):
                self.insert(given, **values)
        self.insert(receipt, template_key=template.template_key, revision=2)

    def test_a_template_is_never_changed_or_deleted(self):
        rows = EquipmentCheckTemplate.objects.filter(pk=self.template().pk)
        with self.assertRaisesRegex(DatabaseError, "append-only"):
            rows.update(name="Other")
        with self.assertRaisesRegex(DatabaseError, "append-only"):
            rows.delete()

    def test_only_a_first_revision_comes_with_a_version(self):
        """A later change of a schedule still needs the receipt of its own command."""
        self.set()
        first = self.rows()[0]
        publish = self.receipt("EQUIPMENT_CHECKLIST_PUBLISH")
        columns = schedules.schedule_columns(schedules.build_schedule(**DAILY), "UTC")
        row = {
            "organization": self.org,
            "event": "SET",
            "recorded_at": publish.recorded_at,
            "command": publish,
            "actor_user": self.admin,
            **columns,
        }
        with self.assertRaisesRegex(DatabaseError, "receipt attribution mismatch"):
            EquipmentCheckSchedule.objects.create(
                **row,
                asset_id=self.asset_id,
                checklist_id=self.checklist_id,
                revision=2,
                prior_id=first.pk,
                effective_at=timezone.now() + timedelta(hours=HOUR),
            )
        (pump,) = self.pumps(1)
        self.copy(pump)
        copied = self.receipt("EQUIPMENT_CHECKLIST_COPY")
        with self.assertRaisesRegex(DatabaseError, "receipt attribution mismatch"):
            EquipmentChecklist.objects.create(
                organization=self.org,
                asset_id=pump,
                recorded_at=copied.recorded_at,
                command=copied,
                actor_user=self.admin,
            )

    def test_only_a_first_draft_brings_a_schedule(self):
        self.set()
        (pump,) = self.pumps(1)
        self.copy(pump, keep=True)
        schedule = self.draft_of(pump).schedule
        version = EquipmentChecklistVersion.objects.get(checklist_id=self.checklist_id)
        self.run_as(
            self.admin,
            checklist_commands.save_checklist_draft,
            asset_id=self.asset_id,
            checklist_id=self.checklist_id,
            source_version_id=str(version.pk),
            items=[],
        )
        with self.assertRaises(DatabaseError):
            EquipmentChecklistDraft.objects.filter(asset_id=self.asset_id).update(schedule=schedule)

    def test_the_migration_is_not_reversed_over_templates_or_kept_schedules(self):
        guard = importlib.import_module(
            "cya.equipment_maintenance.migrations.0006_check_template_rules"
        ).refuse_reverse_with_rows
        apps = importlib.import_module("django.apps").apps
        editor = SimpleNamespace(connection=connection)
        guard(apps, editor)
        self.set()
        (pump,) = self.pumps(1)
        self.copy(pump, keep=True)
        with self.assertRaisesRegex(RuntimeError, "cannot reverse equipment check templates"):
            guard(apps, editor)
        self.publish_draft(pump)
        guard(apps, editor)
        self.template()
        with self.assertRaisesRegex(RuntimeError, "cannot reverse equipment check templates"):
            guard(apps, editor)
