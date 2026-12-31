"""Nothing of equipment checks works without Equipment maintenance (SPEC AC-57(3), issue #845)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import re
from datetime import timedelta
from io import StringIO
from uuid import uuid4

from django.core.management import call_command
from django.test import SimpleTestCase
from django.urls import get_resolver, reverse
from django.utils import timezone

from cya.conditions import asset_uti
from cya.core import expiry_warnings
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.deficiencies import (
    acknowledgement,
    closure,
    commands,
    dependency,
    expansion,
    extensions,
    photo_commands,
    suspension,
)
from cya.deficiencies.models import DeficiencySeverity
from cya.equipment_maintenance import (
    check_templates,
    checklist_commands,
    checklist_copies,
    registry,
    schedules,
)
from cya.maintenance import assets
from cya.maintenance.tests.equipment_scenarios.base import EquipmentScenario, condition
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    MODULE_KEYS,
    PURCHASING,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
)

OTHERS = (VEHICLE_CHECKS, VEHICLE_MAINTENANCE, INVENTORY, PURCHASING)
JOBS = (
    "generate_obligations",
    "close_inactive_sessions",
    "notify_overdue",
    "notify_maintenance_due_alerts",
)


class CompleteTests(SimpleTestCase):
    def test_the_other_modules_are_all_but_this_one(self):
        self.assertEqual({*OTHERS, EQUIPMENT_MAINTENANCE}, set(MODULE_KEYS))


class WithoutTheModuleTests(EquipmentScenario):
    """An agency that ended the module and has every other one."""

    def setUp(self):
        super().setUp()
        self.plan(self.asset_id, "2030-02-01 00:00")
        self.unable = self.check_at(
            "2030-02-01 07:00",
            self.power,
            outcome="UNABLE_TO_INSPECT",
            explanation="Synthetic",
            deficiency=self.new_problem(),
        )
        self.session_id = self.open()["session_id"]
        self.problem_id = self.in_progress(item_id=self.leads["asset_item_id"])
        self.other_problem = self.report()
        self.pump_id = self.pump[0]
        self.save_items(self.asset_id, [condition("Power")])
        self.draft_row = checklist_commands.EquipmentChecklistDraft.objects.get(
            asset_id=self.asset_id
        )
        self.template_id = self.run_as(
            self.admin,
            check_templates.save_template,
            name="Pump",
            items=[condition("Case")],
            schedule=None,
        ).body["template_id"]
        self.empty = self.new_asset("EMPTY-1", "Synthetic empty case")
        self.browser_ = self.browser(self.admin)

    def of_problems(self):
        """(command, values) of every step of a problem."""
        later = timezone.now() + timedelta(days=2)
        say = {"explanation": "Synthetic"}
        level = DeficiencySeverity.objects.filter(organization=self.org).last().code
        items = [{"item_id": self.power["asset_item_id"]}]
        event = {"request_event_id": self.last(self.problem_id), "decision": "APPROVED", **say}
        return (
            (commands.assign_deficiency, {"assignee_id": str(self.supervisor.pk)}),
            (commands.set_deadline, {"deadline": later}),
            (commands.start_work, {}),
            (commands.record_correction, {}),
            (commands.regrade_severity, {**say, "severity": level}),
            (closure.close_administrator, say),
            (closure.close_empty_scope, say),
            (closure.reopen_administrator, say),
            (dependency.add_progress_note, {"note": "Synthetic"}),
            (dependency.enter_dependency, {**say, "follow_up_at": later}),
            (dependency.revise_dependency, {**say, "follow_up_at": later}),
            (dependency.end_dependency, {}),
            (expansion.expand_scope, {**say, "items": items}),
            (extensions.request_extension, {"reason": "Synthetic", "proposed_deadline": later}),
            (extensions.decide_extension, event),
            (suspension.suspend_checks, {**say, "items": items}),
            (suspension.end_suspension, {"suspension_id": str(uuid4())}),
            (
                acknowledgement.acknowledge_escalation,
                {**say, "action_plan": "Synthetic plan", "period_days": 2},
            ),
        )

    def of_photos(self):
        photo = {"photo_id": str(uuid4()), "reason": "Synthetic"}
        added = {
            "original_sha256": "0" * 64,
            "content_hash": "1" * 64,
            "stored_file_id": str(uuid4()),
            "width": 1,
            "height": 1,
            "size_bytes": 1,
        }
        return (
            (photo_commands.add_photo, added),
            (photo_commands.remove_photo, photo),
            (photo_commands.purge_photo, photo),
        )

    def of_checks(self):
        check_id = self.unable["check_id"]
        about = {"check_id": check_id, "explanation": "Synthetic"}
        related = {
            "deficiency_id": self.problem_id,
            "related_deficiency_id": self.other_problem,
            "about_asset": True,
        }
        return (
            lambda: self.passes(self.leads),
            lambda: self.correct_check(check_id, explanation="Synthetic"),
            lambda: self.invalidate(check_id),
            lambda: self.open(),
            lambda: self.close(self.session_id),
            lambda: self.reopen(self.session_id),
            lambda: self.report(),
            lambda: asset_uti.complete_unable_asset_obligation(
                obligation_id=self.unable["obligation_id"],
                **about,
                **self.context(self.supervisor),
            ),
            lambda: asset_uti.invalidate_asset_completion(
                determination_id=str(uuid4()),
                explanation="Synthetic",
                **self.context(self.admin),
            ),
            lambda: commands.add_link(**related, **self.context(self.supervisor)),
            lambda: commands.remove_link(**related, **self.context(self.supervisor)),
        )

    def of_setup(self):
        """(command, values) of the checklist, the schedule, the templates and the status."""
        checklist_id = str(self.draft_row.checklist_id)
        draft = {
            "asset_id": self.asset_id,
            "expected_draft_id": str(self.draft_row.pk),
            "expected_revision": self.draft_row.revision,
        }
        source = str(self.version(self.pump_id).pk)
        return (
            (
                checklist_commands.save_checklist_draft,
                {
                    "asset_id": self.empty,
                    "checklist_id": None,
                    "source_version_id": None,
                    "expected_draft_id": None,
                    "expected_revision": 0,
                    "items": [{**condition("Case"), "draft_item_id": str(uuid4())}],
                },
            ),
            (checklist_commands.publish_checklist_draft, draft),
            (checklist_commands.discard_checklist_draft, draft),
            (
                checklist_commands.end_checklist,
                {"asset_id": self.asset_id, "checklist_id": checklist_id, "reason": "Synthetic"},
            ),
            (
                checklist_copies.copy_checklist,
                {
                    "asset_id": self.empty,
                    "source_asset_id": self.pump_id,
                    "source_version_id": source,
                },
            ),
            (
                schedules.set_check_schedule,
                {
                    "asset_id": self.asset_id,
                    "checklist_id": checklist_id,
                    "expected_revision": 1,
                    "repeat": "daily",
                    "first_date": self.first_day,
                    "due_time": self.when(0, 9).time(),
                    "window_seconds": 3600,
                    "grace_seconds": 3600,
                },
            ),
            (schedules.end_check_schedule, self.end_plan(self.asset_id)),
            (
                check_templates.save_template,
                {"name": "Another", "items": [condition("Case")], "schedule": None},
            ),
            (
                check_templates.set_template_active,
                {"template_id": self.template_id, "expected_revision": 1, "active": False},
            ),
            (
                check_templates.apply_template,
                {
                    "template_id": self.template_id,
                    "expected_revision": 1,
                    "asset_ids": [self.empty],
                    "skipped": {},
                    "first_date": None,
                },
            ),
            (
                assets.set_equipment_asset_status,
                {
                    "asset_id": self.asset_id,
                    "revision": self.record_of(self.asset_id).revision,
                    "status": "OUT_OF_SERVICE",
                    "reason": "Synthetic",
                },
            ),
        )

    def commands(self):
        """(name, call) of every command of §11.12, each with values that it takes otherwise."""
        for number, call in enumerate(self.of_checks()):
            yield f"check {number}", call
        for command, values in self.of_problems():
            yield (
                command.__name__,
                lambda c=command, v=values: self.do(c, self.problem_id, self.admin, **v),
            )
        for command, values in self.of_photos():
            yield (
                command.__name__,
                lambda c=command, v=values: c(
                    deficiency_id=self.problem_id,
                    about_asset=True,
                    **v,
                    **self.context(self.admin),
                ),
            )
        for command, values in self.of_setup():
            yield (
                command.__name__,
                lambda c=command, v=values: self.run_as(self.admin, c, **v),
            )
        yield (
            "warning intervals",
            lambda: expiry_warnings.set_expiry_warnings(
                scope=expiry_warnings.EQUIPMENT_MAINTENANCE,
                days=[30],
                **self.context(self.admin),
            ),
        )

    def test_every_command_is_refused_and_its_refusal_is_audited(self):
        calls = list(self.commands())
        with self.using(*OTHERS):
            for name, call in calls:
                receipts = CommandReceipt.objects.count()
                denied = AuditEvent.objects.filter(outcome="DENIED").count()
                with self.subTest(command=name):
                    with self.assertRaises(CommandDenied):
                        call()
                    self.assertEqual(CommandReceipt.objects.count(), receipts)
                    self.assertGreater(AuditEvent.objects.filter(outcome="DENIED").count(), denied)

    def test_every_page_and_action_answers_404(self):
        """The routes of the module, with the ids of records that exist."""
        known = {"asset_id": self.asset_id, "deficiency_id": self.problem_id}
        patterns = get_resolver().reverse_dict
        with self.using(*OTHERS):
            for route in sorted(registry.ROUTES - registry.WEBSOCKET_ROUTES):
                [(_path, names)] = patterns.getlist(route)[0][0]
                url = reverse(route, kwargs={name: known.get(name, str(uuid4())) for name in names})
                token = self.browser_.cookies["csrftoken"].value
                with self.subTest(route=route):
                    self.assertEqual(self.browser_.get(url).status_code, 404)
                    sent = self.browser_.post(url, {"csrfmiddlewaretoken": token})
                    self.assertEqual(sent.status_code, 404)

    def run_jobs(self):
        """{job: how many receipts about assets it wrote}, two days later.

        By then checks are owed and missed, the session is long inactive, and the deadline of the
        problem has passed."""
        written = {}
        with self.clock("2030-02-03 09:30"):
            for job in JOBS:
                before = set(CommandReceipt.objects.values_list("pk", flat=True))
                named = ["--organization", str(self.org.pk)] if job == JOBS[0] else []
                call_command(job, *named, stdout=StringIO())
                rows = CommandReceipt.objects.exclude(pk__in=before)
                bodies = [row.response_body for row in rows]
                # The daily alerts write one line for each maintenance module, about its own.
                about = [body for body in bodies if body.get("module") != VEHICLE_MAINTENANCE]
                written[job] = len(about)
        return written

    def test_no_job_does_anything_about_an_asset(self):
        with self.clock("2030-02-01 08:00"):
            self.do(
                commands.set_deadline, self.problem_id, deadline=self.moment("2030-02-02 08:00")
            )
        with self.using(*OTHERS):
            self.assertEqual(self.run_jobs(), dict.fromkeys(JOBS, 0))
        with self.using(*OTHERS, EQUIPMENT_MAINTENANCE):
            for job, written in self.run_jobs().items():
                with self.subTest(job=job):
                    self.assertGreater(written, 0)

    def test_no_page_of_another_module_names_it(self):
        with self.using(*OTHERS):
            home = self.browser_.get("/").content.decode()
        self.assertEqual(re.findall(r'href="(/equipment-maintenance[^"]*)"', home), [])
