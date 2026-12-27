"""Two people changing the same work or reading at once (SPEC 19.0.0 §11.5, issue #808)."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from decimal import Decimal
from threading import Barrier

from django.db import connections

from cya.core.audit_commands import CommandRefused
from cya.maintenance import problems, readings, work
from cya.maintenance.models import (
    MaintenanceCompletion,
    MaintenanceProblemLink,
    MaintenanceWork,
    MaintenanceWorkDraft,
    MaintenanceWorkVersion,
)
from cya.maintenance.tests.test_problems import ProblemCase
from cya.maintenance.tests.test_readings import day
from cya.odometer.models import OdometerEntry, ReadingEvent
from cya.testing.agency_case import ids


class WorkRaceTests(ProblemCase):
    """Each call has its own connection, and all of them start together."""

    def together(self, *calls):
        """What each call answers: its result, or the reason it was refused."""
        ready = Barrier(len(calls))

        def run(command, values):
            try:
                ready.wait(timeout=20)
                return command(**{**self.context(self.officer), **values})
            except CommandRefused as refused:
                return refused.reason_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            # The modules that the test turned on are in its context, which a thread does not get.
            running = [
                pool.submit(copy_context().run, run, command, values) for command, values in calls
            ]
            return [one.result(timeout=60) for one in running]

    def one_wins(self, answers, reason):
        refused = [one for one in answers if isinstance(one, str)]
        self.assertEqual((len(answers) - len(refused), refused), (1, [reason]))

    def new_draft(self):
        values = {"vehicle_id": str(self.medic1.pk), "text": self.text()}
        return self.do(work.save_draft, **values)

    def test_two_corrections_of_one_version(self):
        work_id = self.post()["work_id"]
        values = {"work_id": work_id, "expected_revision": 1}
        self.one_wins(
            self.together(
                (work.correct_work, {**values, "text": self.text(rule_ids=()), "reason": "One"}),
                (work.correct_work, {**values, "text": self.text(rule_ids=()), "reason": "Two"}),
            ),
            "STALE_WORK",
        )
        self.assertEqual(
            list(
                MaintenanceWorkVersion.objects.order_by("revision").values_list(
                    "revision", flat=True
                )
            ),
            [1, 2],
        )

    def test_one_draft_posted_and_changed_at_once(self):
        draft = self.new_draft()
        values = {
            "vehicle_id": str(self.medic1.pk),
            "text": self.text(odometer=40000),
            "draft_id": draft["draft_id"],
            "expected_revision": 1,
        }
        answers = self.together((work.post_work, values), (work.post_work, values))
        self.one_wins(answers, "DRAFT_CLOSED")
        self.assertEqual(MaintenanceWork.objects.count(), 1)
        self.assertEqual(MaintenanceCompletion.objects.count(), 1)
        self.assertEqual(OdometerEntry.objects.count(), 1)
        draft = self.new_draft()
        values["draft_id"] = draft["draft_id"]
        self.one_wins(
            self.together((work.save_draft, values), (work.save_draft, values)), "STALE_DRAFT"
        )
        self.assertEqual(MaintenanceWorkDraft.objects.get(pk=draft["draft_id"]).revision, 2)

    def test_one_command_sent_twice_at_once_is_done_once(self):
        values = {
            "vehicle_id": str(self.medic1.pk),
            "text": self.text(odometer=40000),
            **ids(),
        }
        first, second = self.together((work.post_work, values), (work.post_work, values))
        self.assertEqual(first.body, second.body)
        self.assertEqual(MaintenanceWork.objects.count(), 1)
        self.assertEqual(OdometerEntry.objects.count(), 1)

    def test_two_corrections_of_one_reading(self):
        entry = self.record(100, day(1, 9))["odometer"]
        values = {
            "vehicle_id": str(self.medic1.pk),
            "kind": "odometer",
            "reading_id": entry,
            "expected_tip_id": entry,
        }
        answers = self.together(
            (readings.correct_reading, {**values, "value": Decimal(101), "reason": "One"}),
            (readings.correct_reading, {**values, "value": Decimal(102), "reason": "Two"}),
        )
        self.one_wins(answers, "READING_CHANGED")
        self.assertEqual(ReadingEvent.objects.count(), 1)

    def test_one_problem_linked_twice(self):
        values = {"work_id": self.post()["work_id"], "problem_id": self.problem()}
        self.one_wins(
            self.together((problems.link_problem, values), (problems.link_problem, values)),
            "NO_CHANGE",
        )
        self.assertEqual(MaintenanceProblemLink.objects.count(), 1)
