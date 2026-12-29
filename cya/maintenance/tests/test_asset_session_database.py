"""The database rules for a session about an asset, written past the commands (issue #837).

As in test_asset_problem_database, the valid row is accepted first, so that each refusal is about
the one thing the test changed.
"""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from datetime import timedelta
from threading import Thread
from unittest.mock import patch

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from cya.core import admin_pages
from cya.equipment_maintenance import checklist_commands
from cya.equipment_maintenance.models import EquipmentChecklistVersion
from cya.inspections.models import (
    INACTIVITY_HOURS,
    InspectionSession,
    SessionEvent,
    SessionParticipant,
)
from cya.maintenance import assets
from cya.maintenance.tests.test_asset_problem_database import AssetProblemDatabaseCase
from cya.testing.equipment_checks import confirm

IN_PROGRESS = "another session of this asset checklist is in progress"
LIMIT = timedelta(hours=INACTIVITY_HOURS)
INSTANT = timedelta(microseconds=1)


class AssetSessionDatabaseCase(AssetProblemDatabaseCase):
    def stamped(self, command_type, at=None, actor=None):
        """A receipt recorded at `at`, which may lie ahead: nothing can be written before setUp."""
        if at is None:
            return self.stamp(command_type, actor)
        with patch("django.utils.timezone.now", return_value=at):
            return self.stamp(command_type, actor)

    @staticmethod
    def subject(asset):
        """What a session about this asset names: its newest version."""
        version = (
            EquipmentChecklistVersion.objects.filter(asset_id=asset[0])
            .order_by("-revision")
            .first()
        )
        return {
            "asset_id": asset[0],
            "equipment_checklist_id": version.checklist_id,
            "equipment_version_id": version.pk,
        }

    def header_row(self, stamp, **subject):
        return InspectionSession.all_subjects.create(
            opened_at=stamp["recorded_at"], resume_limit_hours=6, **subject, **stamp
        )

    def start(self, at=None, **subject):
        """A session with its first event, in one transaction."""
        with transaction.atomic():
            stamp = self.stamped("SESSION_OPEN_OR_JOIN", at)
            session = self.header_row(stamp, **subject)
            SessionParticipant.objects.create(session=session, user=stamp["actor_user"], **stamp)
            self.step(session, "OPEN", stamp)
        return session

    def step(self, session, event_type, stamp):
        last = SessionEvent.objects.filter(session=session).order_by("sequence").last()
        return SessionEvent.objects.create(
            session=session,
            sequence=last.sequence + 1 if last else 1,
            prior_event=last,
            event_type=event_type,
            effective_at=stamp["recorded_at"],
            persisted_activity_command=(
                stamp["command"] if event_type in ("OPEN", "REOPEN") else None
            ),
            **stamp,
        )

    def waits(self, call):
        """Another connection makes this call while ours holds the lock on the asset.

        A call that would be refused anyway shows the order: it waits, so it took the lock before
        it looked at anything.
        """
        found = []

        def other():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout=1")
                call()
                found.append("accepted")
            except DatabaseError as error:
                found.append(str(error))
            finally:
                connection.close()

        thread = Thread(target=other)
        thread.start()
        thread.join(30)
        self.assertEqual(len(found), 1)
        self.assertIn("Lock wait timeout", found[0])

    def end(self, session, at=None):
        with transaction.atomic():
            self.step(session, "END_INCOMPLETE", self.stamped("SESSION_END", at))


class SessionSubjectTests(AssetSessionDatabaseCase):
    def test_a_session_names_exactly_one_whole_subject(self):
        whole = self.subject(self.monitor)
        self.takes(lambda: self.start(**whole))
        # A trigger answers before the row rule where the version is missing.
        no_version = "session version is not in force at open"
        no_subject = "session version is not published at open"
        for wrong, refusal in (
            ({**whole, "vehicle": self.vehicles[0]}, "session_one_subject"),
            ({**whole, "equipment_checklist_id": None}, "session_one_subject"),
            ({**whole, "equipment_version_id": None}, no_version),
            ({"equipment_version_id": whole["equipment_version_id"]}, no_subject),
            ({}, no_subject),
        ):
            with self.subTest(wrong=sorted(wrong)):
                self.refuses(lambda wrong=wrong: self.start(**wrong), refusal)

    def test_the_version_belongs_to_the_asset(self):
        monitor, pump = self.subject(self.monitor), self.subject(self.pump)
        self.takes(lambda: self.start(**monitor))
        self.refuses(
            lambda: self.start(**{**monitor, "asset_id": pump["asset_id"]}),
            "session_equipment_version_fk",
        )
        self.refuses(
            lambda: self.start(
                **{**monitor, "equipment_checklist_id": pump["equipment_checklist_id"]}
            ),
            "session_equipment_version_fk",
        )

    def test_the_subject_never_changes(self):
        session = self.start(**self.subject(self.monitor))
        for name, value in self.subject(self.pump).items():
            with self.subTest(name):
                self.refuses(
                    lambda name=name, value=value: InspectionSession.all_subjects.filter(
                        pk=session.pk
                    ).update(**{name: value}),
                    "immutable session header",
                )

    def test_a_session_opens_with_the_version_in_force(self):
        first = self.subject(self.monitor)
        self.takes(lambda: self.start(**first))
        self.edited(*self.monitor)
        second = self.subject(self.monitor)
        self.assertNotEqual(first, second)
        self.takes(lambda: self.start(**second))
        self.refuses(lambda: self.start(**first), "session version is not in force at open")

    def test_a_version_that_is_not_yet_in_force_opens_nothing(self):
        first = self.subject(self.monitor)
        later = timezone.now() + timedelta(hours=1)
        with patch.object(self, "publish_asset", lambda asset_id: self.scheduled(asset_id, later)):
            self.edited(*self.monitor)
        second = self.subject(self.monitor)
        self.takes(lambda: self.start(**first))
        self.refuses(lambda: self.start(**second), "session version is not in force at open")
        self.refuses(
            lambda: self.start(at=later - INSTANT, **second), "session version is not in force"
        )
        self.takes(lambda: self.start(at=later, **second))

    def scheduled(self, asset_id, effective_at):
        draft = checklist_commands.EquipmentChecklistDraft.objects.get(asset_id=asset_id)
        return confirm(
            checklist_commands.publish_checklist_draft,
            user=self.admin,
            asset_id=asset_id,
            expected_draft_id=str(draft.pk),
            expected_revision=1,
            effective_at=effective_at,
            **admin_pages.context_ids(self.admin),
        ).body["version_id"]

    def test_an_ended_checklist_opens_nothing(self):
        subject = self.subject(self.monitor)
        self.takes(lambda: self.start(**subject))
        self.end_checklist(subject)
        self.refuses(lambda: self.start(**subject), "session checklist has ended")
        self.takes(lambda: self.start(**self.subject(self.pump)))

    def end_checklist(self, subject):
        confirm(
            checklist_commands.end_checklist,
            user=self.admin,
            asset_id=str(subject["asset_id"]),
            checklist_id=str(subject["equipment_checklist_id"]),
            reason="Synthetic end",
            **admin_pages.context_ids(self.admin),
        )

    def test_a_retired_asset_opens_nothing_but_an_ended_session_reopens(self):
        """Its checks may still be corrected, which needs their session open (EQC-13)."""
        subject = self.subject(self.monitor)
        session = self.start(**subject)
        self.end(session)
        reopen = lambda: self.step(session, "REOPEN", self.stamp("SESSION_REOPEN"))  # noqa: E731
        self.takes(reopen)
        assets.retire_equipment_asset(
            asset_id=subject["asset_id"],
            revision=1,
            reason="Synthetic retirement",
            **admin_pages.context_ids(self.admin),
        )
        self.takes(reopen)
        self.refuses(lambda: self.start(**subject), "session asset is not in use")


class OneSessionInProgressTests(AssetSessionDatabaseCase):
    """`takes` rolls back what it accepts, so only a plain call leaves a session behind."""

    def test_a_second_session_waits_for_the_end_of_the_first(self):
        subject = self.subject(self.monitor)
        first = self.start(**subject)
        self.refuses(lambda: self.start(**subject), IN_PROGRESS)
        self.takes(lambda: self.start(**self.subject(self.pump)))
        self.end(first)
        self.takes(lambda: self.start(**subject))

    def test_a_newer_version_is_the_same_checklist(self):
        self.start(**self.subject(self.monitor))
        self.edited(*self.monitor)
        self.refuses(lambda: self.start(**self.subject(self.monitor)), IN_PROGRESS)

    def test_a_session_that_ended_by_time_alone_does_not_block(self):
        """The job that writes the closing event may not have run yet (SES-9)."""
        subject = self.subject(self.monitor)
        ends = self.start(**subject).opened_at + LIMIT
        self.refuses(lambda: self.start(at=ends - INSTANT, **subject), IN_PROGRESS)
        self.takes(lambda: self.start(at=ends, **subject))

    def test_a_session_is_not_reopened_beside_another(self):
        subject = self.subject(self.monitor)
        first = self.start(**subject)
        self.end(first)
        reopen = lambda: self.step(first, "REOPEN", self.stamp("SESSION_REOPEN"))  # noqa: E731
        self.takes(reopen)
        self.end(self.start(**subject))
        self.takes(reopen)
        self.start(**subject)
        self.refuses(reopen, IN_PROGRESS)

    def test_two_starts_at_once_wait_for_each_other(self):
        subject = self.subject(self.monitor)
        with transaction.atomic():
            self.start(**subject)
            self.waits(lambda: self.start(**subject))
        self.refuses(lambda: self.start(**subject), IN_PROGRESS)
        self.assertEqual(InspectionSession.all_subjects.count(), 1)

    def test_a_start_waits_before_it_looks_at_the_checklist(self):
        """So it never misses a version or an end that is being saved."""
        old = self.subject(self.monitor)
        self.edited(*self.monitor)
        start = lambda: self.start(**old)  # noqa: E731
        self.refuses(start, "session version is not in force at open")
        with transaction.atomic():
            assets.asset_subjects(self.org.pk, [old["asset_id"]], lock=True)
            self.waits(start)
