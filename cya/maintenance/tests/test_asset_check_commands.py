"""The commands of sessions and checks about an asset (SPEC §11.12 EQC-1 to EQC-18, issue #837)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timedelta
from io import StringIO
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connections
from django.test import SimpleTestCase
from django.utils import timezone

from cya.checks import asset_checks
from cya.checks.commands import CheckError
from cya.checks.conflicts import CheckConflict
from cya.checks.models import CheckEvent, CheckObligationLink, CheckRecord
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.deficiencies import commands
from cya.deficiencies.models import Deficiency, DeficiencyEvent, DeficiencyEvidence
from cya.inspections import asset_sessions
from cya.inspections.commands import SessionError, auto_close_inactive_sessions
from cya.inspections.models import InspectionSession, SessionEvent, SessionParticipant
from cya.maintenance import assets
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.models import MaintenanceRule
from cya.maintenance.tests.test_asset_check_database import AssetCheckDatabaseCase
from cya.maintenance.tests.test_asset_problem_commands import AssetProblemCommandCase
from cya.maintenance.tests.test_asset_problem_database import MODULES
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_CHECKS, test_agency_modules
from cya.testing.agency_case import other_agency
from cya.testing.equipment_checks import open_equipment_checks

HOUR = timedelta(hours=1)


def at(instant):
    return patch("django.utils.timezone.now", return_value=instant)


class JudgeTests(SimpleTestCase):
    """EQC-3, without a database."""

    today = datetime(2030, 6, 15).date()

    def judge(self, item, outcome=None, **found):
        base = {
            "expected_count": None,
            "measurement_unit": None,
            "measurement_min": None,
            "measurement_max": None,
        }
        values = {"quantity": None, "measurement": None, "observed_date": None, **found}
        try:
            result = asset_checks._result(outcome, **values)
            return asset_checks.judge(SimpleNamespace(**{**base, **item}), result, self.today)
        except CheckError as error:
            return error.code

    def test_a_condition_is_what_the_person_says(self):
        item = {"kind": "condition"}
        self.assertEqual(self.judge(item, "PASSED"), "PASSED")
        self.assertEqual(self.judge(item, "FAILED"), "FAILED")
        self.assertEqual(self.judge(item), "INVALID_OUTCOME")
        self.assertEqual(self.judge(item, "PASSED", quantity=1), "INVALID_OBSERVATION")
        self.assertEqual(self.judge(item, "NOT_APPLICABLE"), "INVALID_OUTCOME")

    def test_a_count_passes_only_when_it_is_the_expected_number(self):
        item = {"kind": "count", "expected_count": 4}
        for quantity, outcome in ((3, "FAILED"), (4, "PASSED"), (5, "FAILED"), (0, "FAILED")):
            self.assertEqual(self.judge(item, quantity=quantity), outcome)
        self.assertEqual(self.judge(item, "PASSED", quantity=3), "INVALID_OUTCOME")
        self.assertEqual(self.judge(item, "PASSED"), "INVALID_OBSERVATION")
        for wrong in (-1, 1.5, "4", True):
            self.assertEqual(self.judge(item, quantity=wrong), "INVALID_OBSERVATION")

    def test_a_measurement_passes_within_its_limits(self):
        def read(value, unit="psi"):
            return {"measurement": {"value": value, "unit": unit}}

        item = {
            "kind": "measurement",
            "measurement_unit": "psi",
            "measurement_min": 500,
            "measurement_max": 2000,
        }
        for value, outcome in (
            ("499.999", "FAILED"),
            ("500", "PASSED"),
            ("2000", "PASSED"),
            ("2000.0000000001", "FAILED"),
        ):
            self.assertEqual(self.judge(item, **read(value)), outcome)
        for value in ("many", "NaN", "Infinity", ""):
            self.assertEqual(self.judge(item, **read(value)), "INVALID_OBSERVATION")
        self.assertEqual(self.judge(item, **read("600", "bar")), "INVALID_OBSERVATION")
        lowest = {**item, "measurement_max": None}
        self.assertEqual(self.judge(lowest, **read("9999")), "PASSED")
        self.assertEqual(self.judge(lowest, **read("1")), "FAILED")
        free = {**lowest, "measurement_min": None}
        self.assertEqual(self.judge(free, **read("1")), "INVALID_OUTCOME")
        self.assertEqual(self.judge(free, "PASSED", **read("1")), "PASSED")
        self.assertEqual(self.judge(free, "FAILED", **read("1")), "FAILED")

    def test_a_date_passes_through_its_own_day(self):
        item = {"kind": "expiration_date"}
        self.assertEqual(self.judge(item, observed_date="2030-06-15"), "PASSED")
        self.assertEqual(self.judge(item, observed_date="2030-06-14"), "FAILED")
        self.assertEqual(self.judge(item, "PASSED", observed_date="2030-06-14"), "INVALID_OUTCOME")
        # Missing or unreadable: the person says Failed, and no date is kept.
        self.assertEqual(self.judge(item, "FAILED"), "FAILED")
        self.assertEqual(self.judge(item, "PASSED"), "INVALID_OBSERVATION")
        for wrong in ("06/15/2030", "2030-02-30", 20300615, "20300615", "2030-W24-6"):
            self.assertEqual(self.judge(item, observed_date=wrong), "INVALID_OBSERVATION")

    def test_nothing_is_measured_when_it_could_not_be_inspected(self):
        for kind in ("condition", "count", "measurement", "expiration_date"):
            self.assertEqual(self.judge({"kind": kind}, "UNABLE_TO_INSPECT"), "UNABLE_TO_INSPECT")
            self.assertEqual(
                self.judge({"kind": kind}, "UNABLE_TO_INSPECT", quantity=1), "INVALID_OBSERVATION"
            )


class AssetCheckCommandCase(AssetCheckDatabaseCase, AssetProblemCommandCase):
    """The crew checks and the supervisor manages; `officer` starts with *check equipment* too."""

    def setUp(self):
        super().setUp()
        self.partner = self.make_user("partner")
        self.grant(self.partner, "CREW")

    def new_problem(self):
        values = self.values()
        return {"create": {k: v for k, v in values.items() if k != "asset_id"}}

    def record(self, pin=None, actor=None, context=None, **values):
        pin = pin or self.power
        return asset_checks.record_asset_check(
            **{
                "asset_id": pin["asset_id"],
                "item_id": pin["asset_item_id"],
                "equipment_version_id": pin["asset_item_version_id"],
                **values,
            },
            **(context or self.context(actor or self.crew)),
        ).body

    def passes(self, pin=None, actor=None, **values):
        return self.record(pin, actor, outcome="PASSED", **values)

    def fails(self, pin=None, actor=None, **values):
        return self.record(
            pin, actor, **{"outcome": "FAILED", "deficiency": self.new_problem(), **values}
        )

    def correct_check(self, check_id, actor=None, **values):
        return asset_checks.correct_asset_check(
            **{"check_id": check_id, "expected_tip_check_id": check_id, **values},
            **self.context(actor or self.crew),
        ).body

    def invalidate(self, check_id, actor=None):
        return asset_checks.invalidate_asset_check(
            check_id=check_id, explanation="Synthetic", **self.context(actor or self.admin)
        ).body

    def refuses_check(self, code, call):
        before = CheckRecord.all_subjects.count(), CheckEvent.objects.count()
        with self.assertRaises(CheckError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual((CheckRecord.all_subjects.count(), CheckEvent.objects.count()), before)

    def refuses_session(self, code, call):
        with self.assertRaises(SessionError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)

    def open(self, actor=None, asset_id=None, **values):
        return asset_sessions.open_or_join_asset_session(
            asset_id=asset_id or self.asset_id, **values, **self.context(actor or self.crew)
        ).body

    def close(self, session_id, actor=None):
        return asset_sessions.end_asset_session(
            session_id=session_id, **self.context(actor or self.crew)
        ).body

    def reopen(self, session_id, actor=None):
        return asset_sessions.reopen_asset_session(
            session_id=session_id, **self.context(actor or self.crew)
        ).body

    def pending(self, *pins):
        """A repaired problem about these items, waiting for its verification."""
        problem_id = self.in_progress(item_ids=[pin["asset_item_id"] for pin in pins])
        self.do(commands.record_correction, problem_id, self.crew)
        return problem_id

    def verify_problem(self, problem_id, pin=None, outcome="PASSED", **values):
        return self.record(
            pin,
            outcome=outcome,
            purpose="VERIFICATION",
            verification_for_deficiency_id=problem_id,
            **values,
        )

    @staticmethod
    def at_once(*calls):
        """What each call answered, or the code it was refused with."""
        ready = Barrier(len(calls))

        def run(call):
            try:
                ready.wait(timeout=20)
                return call()
            except (CheckError, CheckConflict, SessionError) as error:
                return error.code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            tasks = [pool.submit(copy_context().run, run, call) for call in calls]
            return [task.result(timeout=60) for task in tasks]


class AssetSessionCommandTests(AssetCheckCommandCase):
    def test_a_second_person_joins_the_session_in_progress(self):
        first = self.open()
        self.assertEqual(first["code"], "SESSION_OPENED")
        again, joined = self.open(), self.open(self.partner)
        self.assertEqual(again["code"], "ALREADY_PARTICIPANT")
        self.assertEqual(
            (joined["code"], joined["session_id"]), ("SESSION_JOINED", first["session_id"])
        )
        self.assertEqual(SessionParticipant.objects.count(), 2)
        self.refuses_session("SESSION_IN_PROGRESS", lambda: self.open(separate=True))
        self.assertEqual(self.open(asset_id=self.pump[0])["code"], "SESSION_OPENED")
        self.assertEqual(InspectionSession.objects.count(), 0)  # none is about a vehicle

    def test_a_session_keeps_its_version_and_the_next_one_takes_the_new(self):
        first = self.open()
        newer = self.edited(*self.monitor)
        self.assertEqual(self.open()["equipment_version_id"], first["equipment_version_id"])
        self.passes(session_id=first["session_id"])
        self.refuses_check(
            "SESSION_MISMATCH",
            lambda: self.passes(newer[0], session_id=first["session_id"]),
        )
        self.close(first["session_id"])
        self.assertEqual(self.open()["equipment_version_id"], newer[0]["asset_item_version_id"])

    def test_what_opens_no_session(self):
        bare = assets.create_equipment_asset(
            values={"asset_tag": "BARE-1", "name": "Synthetic bare"}, **self.context(self.admin)
        ).body["asset_id"]
        self.refuses_session("NO_CHECKLIST", lambda: self.open(asset_id=bare))
        self.refuses_session("NOT_FOUND", lambda: self.open(asset_id=str(uuid4())))
        self.end_checklist()
        self.refuses_session("NO_CHECKLIST", self.open)
        self.retire(self.pump[0])
        self.refuses_session("ASSET_RETIRED", lambda: self.open(asset_id=self.pump[0]))

    def test_a_participant_ends_and_reopens(self):
        session_id = self.open()["session_id"]
        for step in (self.close, self.reopen):
            with self.assertRaises(CommandDenied):
                step(session_id, self.partner)
            with self.assertRaises(CommandDenied):
                step(str(uuid4()))
        self.close(session_id)
        self.assertEqual(self.reopen(session_id)["code"], "SESSION_REOPENED")
        self.close(session_id)
        other = self.open(self.partner)["session_id"]
        self.refuses_session("SESSION_IN_PROGRESS", lambda: self.reopen(session_id))
        self.close(other, self.partner)
        self.reopen(session_id)

    def test_a_session_ends_by_time_and_the_job_writes_it(self):
        session_id = self.open()["session_id"]
        opened = InspectionSession.all_subjects.get(pk=session_id).opened_at
        with at(opened + 3 * HOUR):
            self.passes(session_id=session_id)
        self.assertEqual(auto_close_inactive_sessions()["closed"], 0)
        # The resume deadline (six hours from the start) comes before six hours of inactivity.
        with at(opened + 7 * HOUR):
            self.assertEqual(self.open(self.partner)["code"], "SESSION_OPENED")
            counts = auto_close_inactive_sessions()
            self.assertEqual((counts["closed"], counts["failed"]), (1, 0))
            self.refuses_session("SESSION_DEADLINE_PASSED", lambda: self.reopen(session_id))
        last = SessionEvent.objects.filter(session_id=session_id).order_by("sequence").last()
        self.assertEqual(
            (last.event_type, last.effective_at), ("DEADLINE_INCOMPLETE", opened + 6 * HOUR)
        )

    def test_the_job_follows_the_module_and_the_gate(self):
        self.open()
        later = timezone.now() + 7 * HOUR

        def run():
            out = StringIO()
            call_command("close_inactive_sessions", stdout=out)
            return out.getvalue()

        with at(later):
            with open_equipment_checks(False):
                self.assertIn("closed=0", run())
            with test_agency_modules({VEHICLE_CHECKS}):
                self.assertIn("closed=0", run())
            with test_agency_modules({EQUIPMENT_MAINTENANCE}):
                self.assertIn("closed=1", run())

    def test_two_starts_at_once_give_one_session(self):
        answers = self.at_once(self.open, lambda: self.open(self.partner))
        self.assertEqual(
            {answer["code"] for answer in answers}, {"SESSION_OPENED", "SESSION_JOINED"}
        )
        self.assertEqual(InspectionSession.all_subjects.count(), 1)


class AssetCheckAccessTests(AssetCheckCommandCase):
    def test_only_who_checks_equipment_records_and_refusals_are_audited(self):
        self.groups("SUPPLY_OFFICER", "view")
        for call in (
            lambda: self.passes(actor=self.officer),
            lambda: self.open(self.officer),
        ):
            before = AuditEvent.objects.filter(outcome="DENIED").count()
            with self.assertRaises(CommandDenied):
                call()
            self.assertEqual(AuditEvent.objects.filter(outcome="DENIED").count(), before + 1)
        self.groups("CREW", "view")
        with self.assertRaises(CommandDenied):
            self.passes()
        self.assertFalse(CheckRecord.all_subjects.exists())

    def test_nothing_happens_while_checks_are_closed_or_the_module_is_off(self):
        check_id = self.passes()["check_id"]
        session_id = self.open()["session_id"]
        calls = (
            self.passes,
            self.open,
            lambda: self.close(session_id),
            lambda: self.reopen(session_id),
            lambda: self.correct_check(check_id, explanation="Synthetic"),
            lambda: self.invalidate(check_id),
        )
        for off in (
            lambda: open_equipment_checks(False),
            lambda: test_agency_modules({VEHICLE_CHECKS}),
        ):
            for call in calls:
                with off(), self.assertRaises(CommandDenied):
                    call()
        self.assertEqual(CheckRecord.all_subjects.count(), 1)

    def test_another_agencys_records_are_unknown(self):
        """The other agency's user may do everything there, so only the agency check refuses."""
        other, stranger = other_agency()
        self.enterContext(test_agency_modules(MODULES, agency_id=str(other.pk)))
        bootstrap_maintenance_access(str(other.pk), EQUIPMENT_MAINTENANCE)
        there = lambda: {**self.context(stranger), "organization_id": str(other.pk)}  # noqa: E731
        check_id = self.passes()["check_id"]
        session_id = self.open()["session_id"]
        self.refuses_check("NOT_FOUND", lambda: self.passes(context=there()))
        self.refuses_check(
            "NOT_FOUND",
            lambda: asset_checks.correct_asset_check(
                check_id=check_id, expected_tip_check_id=check_id, outcome="PASSED", **there()
            ),
        )
        self.refuses_check(
            "NOT_FOUND",
            lambda: asset_checks.invalidate_asset_check(
                check_id=check_id, explanation="Synthetic", **there()
            ),
        )
        self.refuses_session(
            "NOT_FOUND",
            lambda: asset_sessions.open_or_join_asset_session(asset_id=self.asset_id, **there()),
        )
        for step in (asset_sessions.end_asset_session, asset_sessions.reopen_asset_session):
            with self.assertRaises(CommandDenied):
                step(session_id=session_id, **there())
        self.assertEqual(asset_checks.newest_checks(str(other.pk), self.asset_id), {})

    def test_a_reference_to_nothing_is_not_found(self):
        unknown = str(uuid4())
        for call in (
            lambda: self.passes({**self.power, "asset_id": unknown}),
            lambda: self.passes(basis_check_id=unknown),
            lambda: self.passes(session_id=unknown),
            lambda: self.invalidate(unknown),
            lambda: self.correct_check(unknown),
        ):
            self.refuses_check("NOT_FOUND", call)
        self.refuses_check("MALFORMED_REQUEST", lambda: self.passes(basis_check_id="nothing"))


class AssetCheckRecordTests(AssetCheckCommandCase):
    def test_a_check_needs_no_session_and_no_schedule(self):
        body = self.passes()
        row = CheckRecord.all_subjects.get(pk=body["check_id"])
        self.assertEqual(
            (str(row.asset_id), str(row.asset_item_id), row.session_id, row.vehicle_id),
            (self.asset_id, self.power["asset_item_id"], None, None),
        )
        self.assertEqual(CheckRecord.objects.count(), 0)
        self.assertFalse(CheckObligationLink.objects.exists())
        self.assertFalse(Deficiency.all_subjects.exists())

    def test_each_kind_is_judged_by_the_server(self):
        condition, count, limited, free, expires = self.mixed()
        day = timezone.now().date()
        for pin, values, outcome in (
            (condition, {"outcome": "PASSED"}, "PASSED"),
            (count, {"quantity": 4}, "PASSED"),
            (count, {"quantity": 3}, "FAILED"),
            (limited, {"measurement": {"value": "2000.5", "unit": "psi"}}, "PASSED"),
            (limited, {"measurement": {"value": "499", "unit": "psi"}}, "FAILED"),
            (free, {"outcome": "FAILED", "measurement": {"value": "9", "unit": "hours"}}, "FAILED"),
            (expires, {"observed_date": str(day + timedelta(days=3))}, "PASSED"),
            (expires, {"observed_date": str(day - timedelta(days=3))}, "FAILED"),
            (expires, {"outcome": "FAILED"}, "FAILED"),
        ):
            with self.subTest(values=values):
                if outcome == "FAILED":
                    self.refuses_check(
                        "DEFICIENCY_REQUIRED",
                        lambda pin=pin, values=values: self.record(pin, **values),
                    )
                    values = {**values, "deficiency": self.new_problem()}
                self.assertEqual(self.record(pin, **values)["outcome"], outcome)

    def test_a_date_is_judged_by_the_agencys_day(self):
        expires = self.mixed()[4]
        self.org.station_zone = "Pacific/Auckland"
        self.org.save(update_fields=["station_zone"])
        now = timezone.now()
        # Noon UTC tomorrow is already the day after in Auckland.
        noon = (now + timedelta(days=1)).replace(hour=12, minute=30, second=0, microsecond=0)
        day = noon.date()
        with at(noon):
            self.refuses_check(
                "DEFICIENCY_REQUIRED", lambda: self.record(expires, observed_date=str(day))
            )
            self.assertEqual(
                self.record(expires, observed_date=str(day + timedelta(days=1)))["outcome"],
                "PASSED",
            )

    def test_unable_to_inspect_needs_a_reason_and_a_problem(self):
        unable = {"outcome": "UNABLE_TO_INSPECT"}
        self.refuses_check("EXPLANATION_REQUIRED", lambda: self.record(**unable))
        self.refuses_check(
            "DEFICIENCY_REQUIRED", lambda: self.record(**unable, explanation="Locked away")
        )
        self.record(**unable, explanation="Locked away", deficiency=self.new_problem())

    def test_what_takes_no_new_check(self):
        newer = self.edited(*self.monitor)
        self.refuses_check("CHECKLIST_CHANGED", self.passes)
        self.passes(newer[0])
        foreign = {**newer[0], "asset_item_id": self.pump[1][0]["asset_item_id"]}
        self.refuses_check("ITEM_NOT_IN_CHECKLIST", lambda: self.passes(foreign))
        session = self.open()["session_id"]
        self.end_checklist()
        self.refuses_check("NO_CHECKLIST", lambda: self.passes(newer[0]))
        self.refuses_check("NO_CHECKLIST", lambda: self.passes(newer[0], session_id=session))
        self.retire(self.pump[0])
        self.refuses_check("ASSET_RETIRED", lambda: self.passes(self.pump[1][0]))

    def test_a_session_takes_checks_of_its_participants_while_it_is_open(self):
        session_id = self.open()["session_id"]
        self.refuses_check(
            "NOT_FOUND", lambda: self.passes(None, self.partner, session_id=session_id)
        )
        self.passes(session_id=session_id)
        self.refuses_check(
            "SESSION_MISMATCH", lambda: self.passes(self.pump[1][0], session_id=session_id)
        )
        self.close(session_id)
        self.refuses_check("SESSION_NOT_OPEN", lambda: self.passes(session_id=session_id))

    def test_the_place_is_the_one_recorded_when_the_check_was_saved(self):
        check_id = self.passes()["check_id"]
        assets.move_equipment_asset(
            asset_id=self.asset_id,
            revision=1,
            place_kind="NAMED",
            place_name="Synthetic bay",
            note="Moved earlier, recorded now",
            **self.context(self.admin),
        )
        later = self.passes()["check_id"]
        rows = CheckRecord.all_subjects.in_bulk([check_id, later])
        self.assertEqual(rows[check_id].place_kind, "UNKNOWN")
        self.assertEqual(
            (rows[later].place_kind, rows[later].place_name), ("NAMED", "Synthetic bay")
        )
        corrected = self.correct_check(check_id, outcome="PASSED", explanation="Note")["check_id"]
        self.assertEqual(CheckRecord.all_subjects.get(pk=corrected).place_kind, "UNKNOWN")

    def test_the_same_operation_records_once(self):
        context = self.context(self.crew)
        values = {"outcome": "FAILED", "deficiency": self.new_problem()}
        first, again = (self.record(context=context, **values) for _ in range(2))
        self.assertEqual(first, again)
        self.assertEqual(
            (CheckRecord.all_subjects.count(), Deficiency.all_subjects.count()), (1, 1)
        )

    def test_a_check_changes_nothing_else_about_the_asset(self):
        before = assets.asset_subjects(self.org.pk, [self.asset_id])
        self.fails()
        self.assertEqual(assets.asset_subjects(self.org.pk, [self.asset_id]), before)
        self.assertFalse(MaintenanceRule.objects.exists())
        for vehicle in self.vehicles:
            active = vehicle.active
            vehicle.refresh_from_db()
            self.assertEqual(vehicle.active, active)

    def test_a_check_and_the_end_of_the_checklist_at_once(self):
        answer, _ended = self.at_once(self.passes, self.end_checklist)
        saved = 0 if answer == "NO_CHECKLIST" else 1
        self.assertEqual(CheckRecord.all_subjects.count(), saved)
        self.refuses_check("NO_CHECKLIST", self.passes)


class AssetCheckConflictTests(AssetCheckCommandCase):
    def test_the_newest_effective_check_of_each_item_is_read(self):
        first, second = self.passes()["check_id"], self.passes()["check_id"]
        other = self.passes(self.leads)["check_id"]

        def newest():
            found = asset_checks.newest_checks(self.org.pk, self.asset_id)
            return {item: str(row.pk) for item, row in found.items()}

        power, leads = self.power["asset_item_id"], self.leads["asset_item_id"]
        self.assertEqual(newest(), {power: second, leads: other})
        self.invalidate(second)
        self.assertEqual(newest(), {power: first, leads: other})

    def test_someone_elses_newer_check_warns_and_both_are_kept(self):
        first = self.passes()["check_id"]
        with self.assertRaises(CheckConflict) as caught:
            self.passes(actor=self.partner)
        self.assertEqual(caught.exception.newest["check_id"], first)
        self.passes(actor=self.partner, acknowledges_check_id=first)
        self.assertEqual(CheckRecord.all_subjects.count(), 2)

    def test_the_check_that_was_shown_does_not_warn_and_a_later_one_does(self):
        shown = self.passes()["check_id"]
        self.passes(actor=self.partner, basis_check_id=shown)
        with self.assertRaises(CheckConflict):
            self.passes(basis_check_id=shown)
        self.passes(actor=self.partner)  # their own check is no news to them
        with self.assertRaises(CheckConflict):
            self.passes(acknowledges_check_id=shown)

    def test_the_item_is_the_same_in_a_newer_version(self):
        self.passes()
        newer = self.edited(*self.monitor)
        with self.assertRaises(CheckConflict):
            self.passes(newer[0], self.partner)
        self.passes(newer[1], self.partner)  # another item is another matter (CON-1)
        self.refuses_check(
            "INVALID_LINK",
            lambda: self.passes(
                newer[1], basis_check_id=str(CheckRecord.all_subjects.earliest("recorded_at").pk)
            ),
        )

    def test_corrections_and_invalidations_count(self):
        check_id = self.passes()["check_id"]
        tip = self.correct_check(check_id, outcome="PASSED", explanation="Note")["check_id"]
        item = self.power["asset_item_id"]
        self.assertEqual(str(asset_checks.newest_checks(self.org.pk, self.asset_id)[item].pk), tip)
        with self.assertRaises(CheckConflict):
            self.passes(actor=self.partner, basis_check_id=check_id)
        self.invalidate(check_id)
        self.assertEqual(asset_checks.newest_checks(self.org.pk, self.asset_id), {})
        self.passes(actor=self.partner)

    def test_two_people_at_once(self):
        answers = self.at_once(self.passes, lambda: self.passes(actor=self.partner))
        self.assertEqual(sum(answer == "CHECK_CONFLICT" for answer in answers), 1)
        self.assertEqual(CheckRecord.all_subjects.count(), 1)


class AssetCheckProblemTests(AssetCheckCommandCase):
    def test_a_failed_check_opens_a_problem_and_the_next_adds_to_it(self):
        problem_id = self.fails()["deficiency_ids"][0]
        header = Deficiency.all_subjects.get(pk=problem_id)
        self.assertEqual(
            (str(header.asset_id), str(header.asset_item_id)),
            (self.asset_id, self.power["asset_item_id"]),
        )
        self.fails(self.leads, deficiency={"existing_id": problem_id})
        self.assertEqual(DeficiencyEvidence.objects.filter(deficiency_id=problem_id).count(), 2)
        self.passes()
        self.assertEqual(self.status(problem_id), "OPEN")

    def test_the_problem_named_is_an_open_one_of_this_asset(self):
        elsewhere = self.fails(self.pump[1][0])["deficiency_ids"][0]
        for code, problem_id in (
            ("DEFICIENCY_ASSET_MISMATCH", elsewhere),
            ("DEFICIENCY_ASSET_MISMATCH", self.on_a_vehicle()),
            ("NOT_FOUND", str(uuid4())),
        ):
            with self.subTest(code=code):
                self.refuses_check(
                    code, lambda p=problem_id: self.fails(deficiency={"existing_id": p})
                )
        self.refuses_check(
            "DEFICIENCY_NOT_ALLOWED", lambda: self.passes(deficiency=self.new_problem())
        )

    def test_only_a_passing_verification_of_every_item_closes_it(self):
        problem_id = self.pending(self.power, self.leads)
        self.passes()
        self.assertEqual(self.status(problem_id), "PENDING_VERIFICATION")
        first = self.verify_problem(problem_id)
        self.assertEqual(first["verification"]["remaining_scope_rows"], 1)
        self.assertEqual(self.status(problem_id), "PENDING_VERIFICATION")
        self.verify_problem(problem_id, self.leads)
        self.assertEqual(self.status(problem_id), "CLOSED_VERIFIED")

    def test_a_failed_verification_sends_it_back_to_work(self):
        problem_id = self.pending(self.power)
        self.refuses_check(
            "INVALID_OUTCOME",
            lambda: self.verify_problem(
                problem_id, outcome="UNABLE_TO_INSPECT", explanation="Locked"
            ),
        )
        self.refuses_check(
            "NOT_IN_VERIFICATION_SCOPE", lambda: self.verify_problem(problem_id, self.leads)
        )
        self.refuses_check(
            "DEFICIENCY_ASSET_MISMATCH",
            lambda: self.verify_problem(problem_id, self.pump[1][0]),
        )
        self.verify_problem(problem_id, outcome="FAILED")
        self.assertEqual(self.status(problem_id), "IN_PROGRESS")
        self.assertEqual(DeficiencyEvidence.objects.filter(deficiency_id=problem_id).count(), 1)
        self.refuses_check("VERIFICATION_NOT_PENDING", lambda: self.verify_problem(problem_id))

    def test_a_lost_verification_reopens_it(self):
        for lose in (
            lambda check_id: self.invalidate(check_id),
            lambda check_id: self.correct_check(check_id, outcome="FAILED"),
        ):
            problem_id = self.pending(self.power)
            check_id = self.verify_problem(problem_id)["check_id"]
            self.assertEqual(self.status(problem_id), "CLOSED_VERIFIED")
            lose(check_id)
            self.assertEqual(self.status(problem_id), "OPEN")
            last = DeficiencyEvent.objects.filter(deficiency_id=problem_id).latest("sequence")
            self.assertEqual(last.event_type, "VERIFICATION_REOPENED")

    def test_invalidating_the_failed_check_leaves_the_problem_open(self):
        body = self.fails()
        self.invalidate(body["check_id"])
        self.assertEqual(self.status(body["deficiency_ids"][0]), "OPEN")


class AssetCheckCorrectionTests(AssetCheckCommandCase):
    def test_only_the_author_corrects_and_only_an_administrator_invalidates(self):
        check_id = self.passes()["check_id"]
        for other in (self.partner, self.supervisor, self.admin):
            self.refuses_check(
                "AUTHOR_REQUIRED",
                lambda other=other: self.correct_check(check_id, other, outcome="PASSED"),
            )
        for other in (self.crew, self.partner, self.supervisor, self.officer):
            with self.assertRaises(CommandDenied):
                self.invalidate(check_id, other)
        own = self.passes(self.leads, self.admin)["check_id"]
        with self.assertRaises(CommandDenied) as caught:
            self.invalidate(own)
        self.assertEqual(caught.exception.code, "SELF_INVALIDATION_FORBIDDEN")
        self.invalidate(check_id)
        self.refuses_check("CHAIN_INVALIDATED", lambda: self.invalidate(check_id))
        self.refuses_check(
            "CHAIN_INVALIDATED", lambda: self.correct_check(check_id, outcome="PASSED")
        )

    def test_a_mistaken_failure_is_reported_in_error(self):
        body = self.fails()
        problem_id = body["deficiency_ids"][0]
        corrected = self.correct_check(body["check_id"], outcome="PASSED")
        self.assertEqual(corrected["deficiency_effects"][0]["event_type"], "REPORTED_IN_ERROR")
        self.assertEqual(self.status(problem_id), "REPORTED_IN_ERROR")
        self.invalidate(body["check_id"])
        self.assertEqual(self.status(problem_id), "OPEN")

    def test_a_correction_beside_other_evidence_only_gives_notice(self):
        body = self.fails()
        problem_id = body["deficiency_ids"][0]
        self.fails(self.leads, deficiency={"existing_id": problem_id})
        corrected = self.correct_check(body["check_id"], outcome="PASSED")
        self.assertEqual(corrected["deficiency_effects"][0]["event_type"], "CORRECTION_NOTICE")
        self.assertEqual(self.status(problem_id), "OPEN")

    def test_a_corrected_value_is_judged_again(self):
        count = self.mixed()[1]
        check_id = self.record(count, quantity=3, deficiency=self.new_problem())["check_id"]
        self.refuses_check(
            "INVALID_OUTCOME", lambda: self.correct_check(check_id, outcome="PASSED")
        )
        self.refuses_check("NOT_YET_SUPPORTED", lambda: self.correct_check(check_id, quantity=2))
        tip = self.correct_check(check_id, quantity=4)
        self.assertEqual(tip["outcome"], "PASSED")
        self.refuses_check("CHAIN_CHANGED", lambda: self.correct_check(check_id, quantity=4))
        row = CheckRecord.all_subjects.get(pk=tip["check_id"])
        self.assertEqual((row.quantity, str(row.root_check_id)), (4, check_id))

    def test_a_corrected_date_is_judged_by_the_day_of_the_check(self):
        expires = self.mixed()[4]
        day = timezone.now().date()
        past = str(day - timedelta(days=9))
        check_id = self.record(expires, observed_date=past, deficiency=self.new_problem())[
            "check_id"
        ]
        soon = str(day + timedelta(days=1))  # over by the time of the correction
        with at(timezone.now() + timedelta(days=5)):
            self.assertEqual(self.correct_check(check_id, observed_date=soon)["outcome"], "PASSED")

    def test_a_correction_in_a_session_needs_it_open(self):
        session_id = self.open()["session_id"]
        check_id = self.passes(session_id=session_id)["check_id"]
        self.close(session_id)
        note = {"outcome": "PASSED", "explanation": "Note"}
        self.refuses_check("SESSION_NOT_OPEN", lambda: self.correct_check(check_id, **note))
        self.retire(self.asset_id)
        self.reopen(session_id)
        self.refuses_check("ASSET_RETIRED", lambda: self.passes(session_id=session_id))
        self.correct_check(check_id, **note)

    def test_both_work_for_a_removed_item_an_ended_checklist_and_a_retired_asset(self):
        checks = [self.passes(pin)["check_id"] for pin in (self.power, self.leads)]
        self.new_version(self.leads["asset_item_id"])
        self.correct_check(checks[0], outcome="PASSED", explanation="Removed")
        self.end_checklist()
        self.correct_check(checks[1], outcome="PASSED", explanation="Ended")
        self.retire(self.asset_id)
        self.invalidate(checks[0])
        self.invalidate(checks[1])

    def test_a_correction_and_an_invalidation_at_once(self):
        check_id = self.passes()["check_id"]
        answers = self.at_once(
            lambda: self.correct_check(check_id, outcome="PASSED", explanation="Note"),
            lambda: self.invalidate(check_id),
        )
        self.assertEqual(answers[1]["code"], "CHECK_CHAIN_INVALIDATED")
        self.assertTrue(
            answers[0] == "CHAIN_INVALIDATED" or answers[0]["code"] == "CHECK_CORRECTED"
        )
        self.assertEqual(asset_checks.newest_checks(self.org.pk, self.asset_id), {})
