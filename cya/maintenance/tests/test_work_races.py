"""Two people changing the same work or reading at once (SPEC 19.0.0 §11.5, issue #808)."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from decimal import Decimal
from threading import Barrier

from django.db import connections

from cya.core.audit_commands import CommandRefused
from cya.maintenance import files, problems, readings, work
from cya.maintenance.models import (
    MAX_FILES,
    MaintenanceCompletion,
    MaintenanceFile,
    MaintenanceFileEvent,
    MaintenanceProblemLink,
    MaintenanceWork,
    MaintenanceWorkDraft,
    MaintenanceWorkVersion,
)
from cya.maintenance.tests.test_files import FileStore
from cya.maintenance.tests.test_problems import ProblemCase
from cya.maintenance.tests.test_readings import day
from cya.odometer.models import OdometerEntry, ReadingEvent
from cya.stored_files.models import PhotoPurgeOutbox, StoredFile
from cya.testing.agency_case import ids


class RaceCase(ProblemCase):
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


class WorkRaceTests(RaceCase):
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


class FileRaceTests(FileStore, RaceCase):
    """Two people changing the files of the same work at once (issue #809)."""

    def setUp(self):
        super().setUp()
        self.work_id = self.post()["work_id"]

    def test_two_files_for_the_last_place(self):
        for _ in range(MAX_FILES - 1):
            self.attach(work_id=self.work_id)
        uploads = [self.uploaded(work_id=self.work_id) for _ in range(2)]
        self.one_wins(
            self.together(*((files.add_file, upload) for upload in uploads)), "FILE_LIMIT_REACHED"
        )
        self.assertEqual(MaintenanceFile.objects.count(), MAX_FILES)
        self.assertEqual(StoredFile.objects.count(), MAX_FILES)

    def test_one_upload_sent_twice_at_once_is_added_once(self):
        # Each try writes its own copy to the store; only one becomes the record's file.
        sent = ids()
        first, second = self.together(
            *((files.add_file, {**self.uploaded(work_id=self.work_id), **sent}) for _ in range(2))
        )
        self.assertEqual(first.body, second.body)
        self.assertEqual({first.replayed, second.replayed}, {True, False})
        self.assertEqual((MaintenanceFile.objects.count(), StoredFile.objects.count()), (1, 1))

    def test_one_file_changed_twice_at_once(self):
        file_id = self.attach(work_id=self.work_id)

        def both(command, reason_code, **values):
            calls = [
                (command, {**self.context(self.admin), "file_id": file_id, **values})
                for _ in range(2)
            ]
            self.one_wins(self.together(*calls), reason_code)

        both(files.mark_file, "NO_CHANGE", invoice=True)
        both(files.remove_file, "FILE_REMOVED", reason="Wrong vehicle")
        both(files.purge_file, "FILE_PURGED", reason="Shows a patient")
        self.assertEqual(MaintenanceFileEvent.objects.count(), 3)
        self.assertEqual(PhotoPurgeOutbox.objects.count(), 1)
