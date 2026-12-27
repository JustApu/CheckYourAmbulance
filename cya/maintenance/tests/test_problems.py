"""Problem links and a vehicle's reading history (SPEC 19.0.0 MWK-7, ODO-7, MTR-3, AC-60(3))."""

from decimal import Decimal
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext

from cya.accounts.models import Organization
from cya.checklists.tests.support import ChecklistCase
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.deficiencies.categories import ensure_default_categories
from cya.deficiencies.commands import report_deficiency
from cya.deficiencies.models import DeficiencyCategory, DeficiencyEvent, DeficiencyProjection
from cya.deficiencies.severity import ensure_default_severities
from cya.maintenance import problems, readings, work
from cya.maintenance.models import MaintenanceProblemLink
from cya.maintenance.tests.test_grants import BOTH
from cya.maintenance.tests.test_readings import ReadingCase, day
from cya.maintenance.tests.test_work import WorkCase
from cya.maintenance.vehicles import problems as vehicle_problems
from cya.maintenance.vehicles import readings_history
from cya.odometer.models import OdometerEntry
from cya.routing.modules import VEHICLE_CHECKS, test_agency_modules


class ProblemCase(WorkCase, ChecklistCase):
    """Medic 1 and Medic 2 are the checklist's vehicles, as a problem needs a place on it."""

    def setUp(self):
        self.at(day(1, 9))
        super().setUp()
        self.with_modules(*BOTH, VEHICLE_CHECKS)
        ensure_default_severities(str(self.org.pk), day(1, 1))
        ensure_default_categories(str(self.org.pk), day(1, 1))
        self.published_version()

    def vehicle(self, name, organization=None, **values):
        return self.vehicles[int(name[-1]) - 1]

    def with_modules(self, *modules):
        for values in ({}, {"agency_id": str(self.org.pk)}):
            chosen = test_agency_modules(set(modules), **values)
            chosen.__enter__()
            self.addCleanup(chosen.__exit__, None, None, None)

    def problem(self, vehicle=None, summary="Brakes squeal"):
        vehicle = vehicle or self.medic1
        category = DeficiencyCategory.objects.filter(organization=self.org).first()
        cabinet = self.own_row(self.cabinet, vehicle)
        return report_deficiency(
            vehicle_id=str(vehicle.pk),
            target={"compartment_id": str(cabinet.pk)},
            category_id=str(category.stable_category_id),
            severity="MEDIUM",
            summary=summary,
            description="When stopping",
            **self.context(self.crew),
        ).body["deficiency_id"]

    def link(self, work_id, problem_id, *, command=problems.link_problem, actor=None):
        return self.do(command, actor=actor, work_id=work_id, problem_id=problem_id)

    def linked(self, work_id):
        return [row.pk for row in problems.problems_of(str(self.org.pk), work_id)]


class LinkTests(ProblemCase):
    def test_a_link_shows_on_both_sides_and_changes_neither(self):
        """AC-60(3)."""
        problem, work_id = self.problem(), self.post()["work_id"]
        before = list(DeficiencyEvent.objects.values()), list(DeficiencyProjection.objects.values())
        self.link(work_id, problem)
        self.assertEqual(self.linked(work_id), [problem])
        shown = problems.work_of_problem(self.officer, problem)
        self.assertEqual([str(row.work_id) for row in shown], [work_id])
        self.correct(work_id, self.text(description="Pads replaced"))
        self.void(work_id, revision=2)
        (row,) = problems.work_of_problem(self.officer, problem)
        self.assertEqual((row.event, row.description), ("VOIDED", "Pads replaced"))
        # A wrong link can still be removed from voided work, but none is added to it.
        self.link(work_id, problem, command=problems.unlink_problem)
        self.assertEqual(
            (self.linked(work_id), problems.work_of_problem(self.officer, problem)), ([], [])
        )
        self.not_done("WORK_VOIDED", self.link, work_id, problem)
        after = list(DeficiencyEvent.objects.values()), list(DeficiencyProjection.objects.values())
        self.assertEqual(after, before)

    def test_a_link_is_made_once_and_can_be_made_again(self):
        problem, work_id = self.problem(), self.post()["work_id"]
        unlink = problems.unlink_problem
        self.not_done("NO_CHANGE", self.link, work_id, problem, command=unlink)
        self.link(work_id, problem)
        self.not_done("NO_CHANGE", self.link, work_id, problem)
        self.link(work_id, problem, command=unlink)
        self.link(work_id, problem)
        events = MaintenanceProblemLink.objects.order_by("revision")
        self.assertEqual([row.event for row in events], ["LINKED", "UNLINKED", "LINKED"])
        self.assertEqual(
            AuditEvent.objects.filter(action=problems.LINK, outcome="SUCCEEDED").count(), 2
        )

    def test_only_a_problem_of_the_same_vehicle_and_agency(self):
        problem, work_id = self.problem(self.medic2), self.post()["work_id"]
        for target in (problem, str(uuid4())):
            self.not_done("PROBLEM_NOT_FOUND", self.link, work_id, target, field="problem")
        self.not_done("WORK_NOT_FOUND", self.link, str(uuid4()), problem)
        for bad in ("", "x", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.link(work_id, bad)
        # The database refuses it too, whatever the application asks for.
        receipt = self.receipt(problems.LINK)
        values = {
            "organization": self.org,
            "work_id": work_id,
            "revision": 1,
            "event": "LINKED",
            "command": receipt,
            "actor_user": self.officer,
            "actor_roles_at_time": ["VEHICLE_OFFICER"],
            "recorded_at": receipt.recorded_at,
        }
        with (
            self.assertRaisesMessage(DatabaseError, "work links to problems of its own vehicle"),
            transaction.atomic(),
        ):
            MaintenanceProblemLink.objects.create(problem_id=problem, **values)
        own = self.problem()
        with (
            self.assertRaisesMessage(DatabaseError, "a problem link cannot change that way"),
            transaction.atomic(),
        ):
            MaintenanceProblemLink.objects.create(
                **{**values, "problem_id": own, "event": "UNLINKED"}
            )

    def test_another_agencys_problem_does_not_exist_here(self):
        work_id, problem = self.post()["work_id"], self.problem()
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        self.assertEqual(vehicle_problems(str(other.pk), problem_ids=[problem]), [])
        self.assertEqual(problems.problems_of(str(other.pk), work_id), [])

    def test_nothing_is_shown_or_linked_without_ambulance_checks(self):
        problem, work_id = self.problem(), self.post()["work_id"]
        self.link(work_id, problem)
        self.with_modules(*BOTH)
        self.assertEqual(self.linked(work_id), [])
        self.assertEqual(problems.work_of_problem(self.officer, problem), [])
        self.assertEqual(vehicle_problems(str(self.org.pk), vehicle_id=str(self.medic1.pk)), [])
        for command in (problems.link_problem, problems.unlink_problem):
            self.not_done("PROBLEM_NOT_FOUND", self.link, work_id, problem, command=command)

    def test_who_may_link_and_who_sees_the_work(self):
        problem, work_id = self.problem(), self.post()["work_id"]
        for command in (problems.link_problem, problems.unlink_problem):
            with self.assertRaises(CommandDenied):
                self.link(work_id, problem, command=command, actor=self.crew)
        self.link(work_id, problem)
        self.assertEqual(problems.work_of_problem(self.crew, problem), [])
        self.with_modules(VEHICLE_CHECKS)
        self.assertEqual(problems.work_of_problem(self.officer, problem), [])

    def test_the_problems_offered_are_the_vehicles_open_ones(self):
        mine = self.problem()
        self.problem(self.medic2)
        found = vehicle_problems(str(self.org.pk), vehicle_id=str(self.medic1.pk))
        self.assertEqual(
            [(row.pk, row.summary, row.status) for row in found], [(mine, "Brakes squeal", "Open")]
        )


class HistoryTests(ProblemCase):
    def history(self, **values):
        values = {"kind": "odometer", **values}
        return readings_history(str(self.org.pk), str(self.medic1.pk), **values)

    def test_every_reading_once_with_its_source_and_what_became_of_it(self):
        """AC-59(6), MTR-3."""
        self.reading(self.medic1, 40000)
        self.at(day(1, 12))
        old = self.record(39000, day(1, 5))["odometer"]
        self.at(day(1, 13))
        tip = ReadingCase.correct(self, old, 39100)["odometer"]
        self.at(day(1, 14))
        new = self.replace(old, 39100, day(1, 6))["odometer"]
        wrong = self.record(39500, day(1, 8))["odometer"]
        self.do(
            readings.invalidate_reading,
            actor=self.admin,
            vehicle_id=str(self.medic1.pk),
            kind="odometer",
            reading_id=wrong,
            reason="Other vehicle",
        )
        rows, total = self.history()
        self.assertEqual(total, 4)
        self.assertEqual(
            [(row.source, row.status, row.current.value, row.taken_at) for row in rows],
            [
                ("LIVE", "EFFECTIVE", 40000, day(1, 10)),
                ("MAINTENANCE", "INVALIDATED", 39500, day(1, 8)),
                ("MAINTENANCE", "EFFECTIVE", 39100, day(1, 6)),
                ("MAINTENANCE", "REPLACED", 39100, day(1, 5)),
            ],
        )
        first = rows[3]
        self.assertEqual(
            ([value.value for value in first.values], first.current.entry_id, first.current.reason),
            ([39000, 39100], tip, "Misread"),
        )
        self.assertEqual((first.replaced_by, first.ended_reason), (new, "Wrong day"))
        self.assertEqual((rows[2].replaces, first.entered_at), (old, day(1, 12)))
        self.assertEqual((rows[1].ended_by, rows[1].ended_reason), (self.admin, "Other vehicle"))
        # As it was known then: neither the correction nor what came later.
        known, count = self.history(as_of=day(1, 12, 18))
        self.assertEqual(count, 2)
        self.assertEqual(
            [(row.status, row.current.value) for row in known],
            [("EFFECTIVE", 40000), ("EFFECTIVE", 39000)],
        )
        (one,), _total = self.history(root_id=old)
        self.assertEqual(one.root_id, old)
        page, total = self.history(offset=1, limit=2)
        self.assertEqual(([row.root_id for row in page], total), ([wrong, new], 4))

    def test_reading_a_long_history_takes_no_more_queries(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                self.history()
            return len(queries)

        self.record(100, day(1, 2))
        few = count()
        for number in range(3, 8):
            self.record(100 * number, day(1, number))
        self.assertEqual(count(), few)

    def test_engine_hours_are_their_own_history(self):
        self.record(hours=Decimal("120.5"), taken_at=day(1, 4))
        rows, total = self.history(kind="hours")
        self.assertEqual(
            (total, rows[0].unit, rows[0].current.value), (1, "engine_hours", Decimal("120.5"))
        )
        self.assertEqual(self.history(), ([], 0))


class ModuleOffTests(ProblemCase):
    def test_every_command_is_refused_and_audited_without_the_module(self):
        """AC-57(3), for someone who holds every permission of the module."""
        work_id, problem = self.post()["work_id"], self.problem()
        linked = self.problem()
        self.do(problems.link_problem, work_id=work_id, problem_id=linked)
        entry = str(OdometerEntry.objects.get().pk)
        vehicle = {"vehicle_id": str(self.medic1.pk)}
        draft = self.do(work.save_draft, **vehicle, text=self.text())["draft_id"]
        revision = {"expected_revision": 1}
        reading = {**vehicle, "kind": "odometer", "reading_id": entry, "reason": "x"}
        given = {"readings": {"odometer": (Decimal(40001), "mi")}}
        calls = (
            (work.save_draft, {**vehicle, "text": self.text()}),
            (work.cancel_draft, {"draft_id": draft, **revision}),
            (work.post_work, {**vehicle, "text": self.text()}),
            (
                work.correct_work,
                {"work_id": work_id, **revision, "text": self.text(), "reason": "x"},
            ),
            (work.void_work, {"work_id": work_id, **revision, "reason": "x"}),
            (problems.link_problem, {"work_id": work_id, "problem_id": problem}),
            (problems.unlink_problem, {"work_id": work_id, "problem_id": linked}),
            (readings.record_readings, {**vehicle, **given}),
            (
                readings.correct_reading,
                {**reading, "expected_tip_id": entry, "value": Decimal(40001)},
            ),
            (
                readings.replace_readings,
                {
                    **vehicle,
                    **given,
                    "replacing": {"odometer": entry},
                    "taken_at": day(1, 9),
                    "reason": "x",
                },
            ),
            (readings.invalidate_reading, reading),
        )
        receipts = CommandReceipt.objects.count()
        self.with_modules(VEHICLE_CHECKS)
        for command, values in calls:
            with self.subTest(command=command.__name__):
                denied = AuditEvent.objects.filter(outcome="DENIED").count()
                with self.assertRaises(CommandDenied):
                    self.do(command, **values)
                self.assertEqual(AuditEvent.objects.filter(outcome="DENIED").count(), denied + 1)
        self.assertEqual(CommandReceipt.objects.count(), receipts)
