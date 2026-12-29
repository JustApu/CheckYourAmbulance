"""What a change of its schedule or checklist does to what an asset owes (SPEC EQC-9, #839)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from datetime import time, timedelta
from unittest.mock import patch

from django.test import override_settings

from cya.accounts.fields import new_id
from cya.conditions import asset_uti
from cya.core import admin_pages
from cya.core.audit_commands import CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.deficiencies import suspension
from cya.deficiencies.models import CheckSuspension
from cya.equipment_maintenance import checklist_commands, schedules
from cya.equipment_maintenance.changes import Change
from cya.equipment_maintenance.models import EquipmentCheckSchedule
from cya.maintenance.tests import test_asset_obligation_commands as base
from cya.obligations import asset_due
from cya.obligations.models import Obligation
from cya.routing import schema
from cya.testing.agency_case import other_agency
from cya.testing.equipment_checks import confirm

DAY = 86_400


class ChangeCase(base.DueCase):
    """Daily at 07:00 UTC, an hour each side, as in ``DueCase``; then something changes."""

    def owed(self, *when, pin=None):
        """{(day, hour, minute) due: state} of the item, from the newest due time on."""
        item = (pin or self.power)["asset_item_id"]
        found = asset_due.due_times(self.org.pk, self.asset_id, self.when(*when))
        return {
            (d.due_at.date() - self.first_day).days * 100 + d.due_at.hour: str(d.states[item].state)
            for d in found
            if item in d.states
        }

    def open_now(self, *when, pin=None):
        """What of it is not still to come."""
        return {due: s for due, s in self.owed(*when, pin=pin).items() if s != "UPCOMING"}

    def change(self, *when, due, revision=1, from_=None, **values):
        effective_at = from_ and self.when(*from_).replace(tzinfo=None)
        self.set_schedule(
            *when, revision=revision, due_time=due, effective_at=effective_at, **values
        )

    def end(self, *when, revision=1):
        with self.at(*when):
            confirm(
                schedules.end_check_schedule,
                asset_id=self.asset_id,
                checklist_id=self.checklist_id,
                expected_revision=revision,
                reason="Synthetic",
                user=self.admin,
                **admin_pages.context_ids(self.admin),
            )

    def suspend(self, *when, pin=None):
        item = (pin or self.power)["asset_item_id"]
        with self.at(*when):
            problem_id = self.in_progress(item_id=item)
            self.do(
                suspension.suspend_checks,
                problem_id,
                explanation="Synthetic",
                items=[{"item_id": item}],
            )
        return problem_id


class NewScheduleTests(ChangeCase):
    def test_one_already_due_stays_owed_until_the_new_schedules_first_window(self):
        self.change(0, 7, 30, due=time(12))  # The first window under it opens at 11:00.
        self.assertEqual(self.open_now(0, 7, 40), {7: "DUE"})
        self.assertEqual(self.open_now(0, 10, 59), {7: "OVERDUE"})
        self.assertEqual(self.open_now(0, 11), {7: "MISSED", 12: "CURRENT"})
        answer = self.check(0, 10, 59)
        self.assertEqual(answer["obligation_id"], str(self.row(0, 7).pk))

    def test_a_first_window_whose_time_has_come_is_open_at_once(self):
        self.change(0, 7, 30, due=time(8))
        self.assertEqual(self.open_now(0, 7, 30), {7: "MISSED", 8: "CURRENT"})

    def test_an_open_one_that_is_not_yet_due_is_replaced(self):
        self.change(0, 6, 30, due=time(9))
        self.assertEqual(self.owed(0, 6, 40), {9: "UPCOMING", 109: "UPCOMING"})
        self.assertIsNone(self.check(0, 6, 45)["obligation_id"])
        self.assertEqual(self.open_now(0, 8), {9: "CURRENT"})

    def test_a_moment_before_the_change_still_shows_what_was_owed(self):
        self.change(0, 6, 30, due=time(9))
        self.assertEqual(self.open_now(0, 6, 29), {7: "CURRENT"})

    def test_one_due_at_the_very_moment_belongs_to_the_new_schedule(self):
        self.change(0, 3, due=time(9), from_=(0, 7))
        self.assertEqual(self.open_now(0, 6, 59), {7: "CURRENT"})
        self.assertEqual(self.open_now(0, 7, 30), {})
        self.assertEqual(self.open_now(0, 8), {9: "CURRENT"})

    def test_what_was_satisfied_stays_and_its_date_is_not_asked_for_again(self):
        """AC-75(8), and EQC-9: moving the hour does not ask for the check of that day again."""
        self.check(0, 6, 10)
        self.change(0, 6, 30, due=time(12))
        self.assertEqual(self.owed(0, 6, 40), {7: "SATISFIED", 112: "UPCOMING"})
        self.assertEqual(self.open_now(0, 11, 30), {7: "SATISFIED"})
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 12, 0)])
        # The other item was not checked, so it is asked for at the new time.
        self.assertEqual(self.open_now(0, 11, 30, pin=self.leads), {12: "CURRENT"})
        self.assertIsNone(self.check(0, 11, 30)["obligation_id"])

    def test_a_late_check_after_the_change_counts_for_the_date_too(self):
        self.change(0, 7, 30, due=time(12))
        self.assertEqual(self.effective(), [(0, 7, 0), (0, 12, 0), (1, 12, 0)])
        self.check(0, 9)
        # Also before a run of the job has retired the row of 12:00.
        self.assertEqual(self.open_now(0, 11, 30), {7: "SATISFIED"})
        self.reconcile(0, 9, 30)
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 12, 0)])

    def test_a_check_taken_back_before_the_new_window_is_owed_until_then(self):
        check = self.check(0, 7, 10)
        self.change(0, 7, 30, due=time(12))
        with self.at(0, 8, 30):
            self.invalidate(check["check_id"])
        self.assertEqual(self.open_now(0, 9), {7: "OVERDUE"})
        self.assertEqual(self.effective(), [(0, 7, 0), (0, 12, 0), (1, 12, 0)])
        self.assertEqual(self.open_now(0, 11), {7: "MISSED", 12: "CURRENT"})

    def test_a_check_taken_back_after_the_new_window_opened_is_owed_under_it(self):
        check = self.check(0, 7, 10)
        self.change(0, 7, 30, due=time(12))
        self.assertEqual(self.open_now(0, 13, 30), {7: "SATISFIED"})
        with self.at(0, 13, 30):
            self.invalidate(check["check_id"])
        self.assertEqual(self.open_now(0, 13, 40), {7: "MISSED", 12: "OVERDUE"})
        self.assertEqual(self.row(0, 12).early_at, self.when(0, 11))

    def test_a_correction_after_the_change_counts_for_the_date_too(self):
        """Unable to inspect at 07:10, corrected to Passed under the new schedule."""
        first = self.check(0, 7, 10, outcome="UNABLE_TO_INSPECT")
        self.change(0, 7, 30, due=time(12))
        self.assertEqual(self.open_now(0, 11, 30), {7: "MISSED", 12: "CURRENT"})
        with self.at(0, 11, 40):
            self.correct_check(first["check_id"], outcome="PASSED", explanation="Synthetic")
        self.assertEqual(self.open_now(0, 11, 50), {7: "SATISFIED"})

    def test_a_completed_unable_to_inspect_counts_as_checked(self):
        first = self.check(0, 7, 10, outcome="UNABLE_TO_INSPECT")
        with self.at(0, 7, 20):
            asset_uti.complete_unable_asset_obligation(
                obligation_id=first["obligation_id"],
                check_id=first["check_id"],
                explanation="Synthetic",
                **self.context(self.supervisor),
            )
        self.change(0, 7, 30, due=time(12))
        self.assertEqual(self.open_now(0, 11, 30), {7: "SATISFIED"})

    def test_the_first_schedule_of_two_changes_on_one_day_still_counts(self):
        self.check(0, 6, 10)
        self.change(0, 6, 20, due=time(9))
        self.change(0, 6, 30, due=time(12), revision=2)
        self.assertEqual(self.open_now(0, 11, 30), {7: "SATISFIED"})
        self.assertEqual(self.open_now(0, 11, 30, pin=self.leads), {12: "CURRENT"})

    def test_many_changes_never_hide_what_is_open(self):
        self.check(0, 6, 1)
        for number in range(1, 8):
            hour = 8 if number % 2 else 9
            self.change(0, 6, number + 1, due=time(hour), window_seconds=9000, revision=number)
        self.assertEqual(self.open_now(0, 7), {7: "SATISFIED"})
        self.assertEqual(self.open_now(0, 7, pin=self.leads), {8: "CURRENT"})

    def test_a_longer_grace_takes_over_the_same_due_time_without_a_gap(self):
        self.change(0, 6, 30, due=time(7), grace_seconds=7200)
        self.assertEqual(self.owed(0, 8, 30)[7], "DUE")
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 7, 0), (2, 7, 0)])

    def test_a_change_for_later_leaves_the_open_window_until_then(self):
        self.change(0, 3, due=time(7), grace_seconds=7200, from_=(0, 6, 30))
        old = str(self.row(0, 7).pk)
        self.assertEqual(self.open_now(0, 6, 40), {7: "CURRENT"})  # No run since 06:30.
        self.reconcile(0, 6, 45)
        self.assertNotEqual(str(self.row(0, 7).pk), old)
        self.assertEqual(self.open_now(0, 8, 30), {7: "DUE"})

    def test_a_window_that_opens_before_a_change_for_later_can_be_met_until_then(self):
        """Every 20 days, 5 days before: open from day 15, and another hour from day 18."""
        self.change(
            0,
            1,
            due=time(7),
            repeat="days",
            every=20,
            first_date=self.first_day + timedelta(days=20),
            window_seconds=5 * DAY,
        )
        later = {
            "repeat": "days",
            "every": 20,
            "first_date": self.first_day + timedelta(days=20),
            "window_seconds": 5 * DAY,
        }
        self.change(1, due=time(10), revision=2, from_=(18,), **later)
        self.reconcile(14)
        self.assertEqual(self.open_now(16), {2007: "CURRENT"})
        self.check(17)
        self.reconcile(19)
        self.assertEqual(self.open_now(19), {2007: "SATISFIED"})
        self.assertEqual(self.open_now(19, pin=self.leads), {2010: "CURRENT"})


class SuspendedTests(ChangeCase):
    def test_after_a_new_schedule_the_new_due_time_is_suspended(self):
        self.suspend(0, 5)
        self.change(0, 6, 30, due=time(12))
        self.assertEqual(self.owed(0, 11), {12: "SUSPENDED", 112: "SUSPENDED"})

    def test_at_an_end_it_stays_suspended_also_when_the_problem_is_solved_later(self):
        problem_id = self.suspend(0, 5)
        self.end(0, 6, 30)
        self.assertEqual(self.open_now(0, 6, 40), {7: "SUSPENDED"})
        with self.at(0, 6, 50):
            started = CheckSuspension.objects.get(deficiency_id=problem_id)
            self.do(suspension.end_suspension, problem_id, suspension_id=str(started.pk))
        self.assertEqual(self.open_now(0, 8), {7: "SUSPENDED"})
        self.assertEqual(self.open_now(0, 8, pin=self.leads), {})

    def test_a_removed_item_stays_suspended(self):
        self.suspend(0, 5)
        with self.at(0, 6, 30):
            self.new_version(self.leads["asset_item_id"])
        self.assertEqual(self.open_now(0, 7), {7: "SUSPENDED"})


class EndTests(ChangeCase):
    def test_the_end_of_the_schedule(self):
        """AC-75(6)."""
        for when, state in (((0, 6, 30), None), ((0, 7), None), ((0, 7, 0, 1), "MISSED")):
            with self.subTest(when=when):
                moment = self.when(*when[:3]) + timedelta(microseconds=len(when) - 3)
                row = self.rows_with_end(moment)
                self.assertEqual(row, state)

    def rows_with_end(self, moment):
        """The state at 08:00 of the check due at 07:00, had the schedule ended then."""
        change = base_change(self, moment)
        rows = [self.row(0, 7)]
        found = asset_due.item_states(
            str(self.org.pk), self.asset_id, rows, self.when(0, 8), [], change
        )
        return str(found[0].state.state) if found else None

    def test_set_again_later_that_day_a_checked_item_is_not_asked_for_again(self):
        self.check(0, 6, 10)
        self.end(0, 6, 30)
        self.change(0, 7, 30, due=time(12), revision=2)
        self.assertEqual(self.open_now(0, 11, 30), {7: "SATISFIED"})
        self.assertEqual(self.open_now(0, 11, 30, pin=self.leads), {12: "CURRENT"})


def unconfirmed(command, **values):
    return command(**values)


def base_change(case, moment):
    row = EquipmentCheckSchedule(pk=new_id(), revision=2, event="ENDED", effective_at=moment)
    return Change(case.asset_id, case.checklist_id, moment, schedule=row)


class ZoneTests(ChangeCase):
    """Cape Verde is an hour behind UTC all year, so 07:00 there is 08:00 UTC (TIME-5)."""

    def change_zone(self, *effective, applied=None):
        with self.at(*(applied or effective)), override_settings(CYA_DATABASE_ROLE="schema_owner"):
            change = schema.zone_change_hook("ZoneChange")(
                new_id(), "UTC", "Atlantic/Cape_Verde", self.when(*effective), "The station moved."
            )
            schema.zone_change_hook("apply_zone_change")(str(self.org.pk), change)

    def test_an_open_one_that_nobody_acted_on_follows_the_new_zone(self):
        self.change_zone(0, 6, 30)
        self.reconcile(0, 6, 40)
        self.assertEqual(self.owed(0, 6, 40), {8: "UPCOMING", 108: "UPCOMING"})

    def test_a_checked_one_stays_and_its_date_is_not_asked_for_again(self):
        self.check(0, 6, 10)
        self.change_zone(0, 6, 30)
        self.reconcile(0, 6, 40)
        self.assertEqual(self.owed(0, 7, 30), {7: "SATISFIED", 108: "UPCOMING"})
        self.assertEqual(self.open_now(0, 7, 30, pin=self.leads), {8: "CURRENT"})

    def test_one_that_could_not_be_inspected_keeps_its_time(self):
        first = self.check(0, 6, 10, outcome="UNABLE_TO_INSPECT")
        self.change_zone(0, 6, 30)
        self.reconcile(0, 6, 40)
        self.assertEqual(self.owed(0, 7, 30), {7: "DUE", 108: "UPCOMING"})
        # It lasts until the next window that the item owes, not the one that it stands for.
        self.assertEqual(self.open_now(0, 12), {7: "OVERDUE"})
        self.assertEqual(self.check(0, 12)["obligation_id"], first["obligation_id"])
        self.assertEqual(self.open_now(1, 7), {108: "CURRENT"})

    def test_a_change_of_schedule_after_it_replaces_that_one_too(self):
        self.check(0, 6, 10, outcome="UNABLE_TO_INSPECT")
        self.change_zone(0, 6, 30)
        self.change(0, 6, 40, due=time(12), revision=2)  # 13:00 UTC
        self.assertEqual(self.open_now(0, 12), {13: "CURRENT"})

    def test_applied_late_it_holds_from_its_own_time(self):
        self.change_zone(0, 5, applied=(0, 7, 30))
        self.assertEqual(self.open_now(0, 7, 40), {})
        self.reconcile(0, 7, 45)
        self.assertEqual(self.open_now(0, 7, 45), {8: "CURRENT"})


class EffectTests(ChangeCase):
    """What the page shows before a change is what the change then does (CFG-6)."""

    def values(self, *, due=None, revision=1, from_=None, **values):
        found = {
            "asset_id": self.asset_id,
            "checklist_id": self.checklist_id,
            "expected_revision": revision,
            "effective_at": from_ and self.when(*from_).replace(tzinfo=None),
            "user": self.admin,
        }
        if due is None:
            return schedules.end_check_schedule, {**found, "reason": "Synthetic"}
        found |= {
            "repeat": "daily",
            "first_date": self.first_day,
            "due_time": due,
            "window_seconds": 3600,
            "grace_seconds": 3600,
        }
        return schedules.set_check_schedule, {**found, **values}

    def shown(self, *when, **values):
        command, values = self.values(**values)
        with self.at(*when):
            return command(**values, preview=True, **admin_pages.context_ids(self.admin))

    def do_shown(self, effect, *when, **values):
        command, values = self.values(**values)
        with self.at(*when):
            return command(**values, effect=effect, **admin_pages.context_ids(self.admin))

    def words(self, effect):
        """[(hour due, kind, hour until, number of items, whether it changes)]."""
        return [
            (o.due_at.hour, o.kind, o.until and o.until.hour, len(o.items), o.changed)
            for o in effect.outcomes
        ]

    def refuses_as_stale(self, call):
        before = EquipmentCheckSchedule.objects.count()
        with self.assertRaises(CommandRefused) as caught:
            call()
        self.assertEqual(caught.exception.reason_code, "STALE_EFFECT")
        self.assertEqual(EquipmentCheckSchedule.objects.count(), before)

    def test_each_kind_of_outcome(self):
        self.check(0, 6, 10, pin=self.leads)
        for when, values, words in (
            ((0, 5), {"due": time(12)}, []),
            ((0, 6, 30), {"due": time(12)}, [(7, "DROPPED", None, 1, True)]),
            ((0, 7, 5), {"due": time(12)}, [(7, "OWED", 11, 1, True)]),
            ((0, 7, 5), {"due": time(5)}, [(7, "OWED", 4, 1, True)]),
            (
                (0, 7, 30),
                {"due": time(8)},
                [(7, "MISSED", None, 1, True), (8, "NEW", None, 1, True)],
            ),
            ((0, 7, 30), {"due": time(7), "grace_seconds": 60}, [(7, "OWED", 6, 1, False)]),
            ((0, 6, 30), {}, [(7, "DROPPED", None, 1, True)]),
            ((0, 7, 30), {}, [(7, "MISSED", None, 1, True)]),
        ):
            with self.subTest(when=when, **values):
                self.assertEqual(self.words(self.shown(*when, **values)), words)

    def test_a_wider_window_that_is_open_at_once_is_shown(self):
        """The due time stays, and its row was created for a window that has not opened."""
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 7, 0)])
        values = {"due": time(7), "window_seconds": 7200}
        effect = self.shown(0, 5, 30, **values)
        self.assertEqual(self.words(effect), [(7, "NEW", None, 2, True)])
        self.do_shown(effect.digest, 0, 5, 30, **values)
        self.assertEqual(self.open_now(0, 5, 31), {7: "CURRENT"})

    def test_the_items_that_were_checked_for_the_next_date_are_counted(self):
        self.check(0, 6, 10)
        effect = self.shown(0, 6, 30, due=time(12))
        self.assertEqual(effect.checked, {self.first_day: 1})

    def test_one_that_is_open_for_longer_than_the_job_looks_back_is_shown(self):
        self.change(
            0,
            3,
            due=time(7),
            repeat="days",
            every=30,
            first_date=self.first_day + timedelta(days=1),
        )
        self.reconcile(1, 6)
        for day in (3, 12):
            with self.subTest(day=day):
                effect = self.shown(day, 3, due=time(12), revision=2)
                self.assertEqual(self.words(effect), [(7, "OWED", 11, 2, True)])
                self.refuses_as_stale(
                    lambda day=day: self.do_shown(None, day, 3, due=time(12), revision=2)
                )

    def test_a_change_for_later_shows_what_holds_then(self):
        effect = self.shown(0, 1, due=time(12), from_=(0, 7, 30))
        self.assertEqual(effect.at, self.when(0, 7, 30))
        self.assertEqual(self.words(effect), [(7, "OWED", 11, 2, True)])

    def test_a_change_for_far_later_counts_what_no_run_has_created_yet(self):
        effect = self.shown(0, 1, due=time(12), from_=(20, 6, 30))
        self.assertEqual(self.words(effect), [(7, "DROPPED", None, 2, True)])

    def test_it_stays_the_same_until_something_happens(self):
        effect = self.shown(0, 7, 10, due=time(12))
        self.assertEqual(self.shown(0, 7, 50, due=time(12)).digest, effect.digest)
        self.do_shown(effect.digest, 0, 7, 50, due=time(12))
        self.assertEqual(self.open_now(0, 8), {7: "DUE"})

    def test_a_check_in_between_refuses_the_change(self):
        effect = self.shown(0, 7, 10, due=time(12))
        self.check(0, 7, 20)
        self.refuses_as_stale(lambda: self.do_shown(effect.digest, 0, 7, 30, due=time(12)))
        failed = AuditEvent.objects.filter(organization=self.org, reason_code="STALE_EFFECT")
        self.assertEqual(failed.get().outcome, "FAILED")
        again = self.shown(0, 7, 30, due=time(12))
        self.do_shown(again.digest, 0, 7, 30, due=time(12))

    def test_a_due_time_that_passes_refuses_the_change(self):
        effect = self.shown(0, 6, 59, due=time(12))
        self.refuses_as_stale(lambda: self.do_shown(effect.digest, 0, 7, 1, due=time(12)))

    def test_the_effect_of_another_change_is_not_this_ones(self):
        effect = self.shown(0, 7, 10, due=time(12))
        self.refuses_as_stale(lambda: self.do_shown(effect.digest, 0, 7, 10, due=time(8)))

    def test_what_was_confirmed_is_what_was_shown_also_when_nothing_is_open(self):
        """Two changes with the same effect, none, have different digests (CFG-6)."""
        shown = self.shown(0, 5, due=time(12))
        self.assertFalse(shown.changes)
        for other in (
            {"due": time(13)},
            {"due": time(12), "grace_seconds": 60},
            {"due": time(12), "from_": (0, 5, 30)},
            {},
        ):
            with self.subTest(**other):
                self.assertFalse(self.shown(0, 5, **other).changes)
                self.refuses_as_stale(
                    lambda other=other: self.do_shown(shown.digest, 0, 5, **other)
                )
        self.do_shown(shown.digest, 0, 5, due=time(12))

    def test_a_next_due_time_that_has_passed_since_is_shown_again(self):
        """Its whole window lies in between, so neither moment has an outcome for it (CFG-6)."""
        before = self.shown(0, 3, due=time(4), window_seconds=1800, grace_seconds=0)
        self.assertFalse(before.outcomes)
        self.assertEqual([due.due_at.hour for due, _day in before.change.due_times], [4, 4, 4])
        values = {"due": time(4), "window_seconds": 1800, "grace_seconds": 0}
        self.assertFalse(self.shown(0, 5, **values).outcomes)
        self.refuses_as_stale(lambda: self.do_shown(before.digest, 0, 5, **values))
        self.do_shown(before.digest, 0, 3, 20, **values)

    def test_without_an_effect_it_goes_through_only_when_nothing_open_changes(self):
        self.refuses_as_stale(lambda: self.do_shown(None, 0, 7, 10, due=time(12)))
        self.do_shown(None, 0, 5, due=time(12))

    def test_the_same_operation_answers_once(self):
        effect = self.shown(0, 7, 10, due=time(12))
        command, values = self.values(due=time(12))
        ids = admin_pages.context_ids(self.admin)
        with self.at(0, 7, 10):
            first = command(**values, effect=effect.digest, **ids)
            again = command(**values, effect=effect.digest, **ids)
        self.assertEqual((again.replayed, again.body), (True, first.body))

    def test_a_preview_writes_nothing(self):
        before = CommandReceipt.objects.count(), Obligation.all_subjects.count()
        self.shown(0, 7, 10, due=time(12))
        self.assertEqual((CommandReceipt.objects.count(), Obligation.all_subjects.count()), before)

    def test_another_agencys_asset_is_unknown(self):
        _other, stranger = other_agency()
        command, values = self.values(due=time(12))
        with self.assertRaises(CommandRefused) as caught, self.at(0, 7):
            command(**{**values, "user": stranger}, preview=True, **self.ids(stranger))
        self.assertEqual(caught.exception.reason_code, "ASSET_NOT_FOUND")

    @staticmethod
    def ids(user):
        return admin_pages.context_ids(user)

    def test_a_check_and_a_change_at_once_give_one_answer(self):
        """The lock on the asset orders them; whoever is second sees what the first did."""
        effect = self.shown(0, 7, 10, due=time(12)).digest

        def change():
            try:
                self.do_shown(effect, 0, 7, 10, due=time(12))
            except CommandRefused as refusal:
                return refusal.reason_code
            return "CHANGED"

        with self.at(0, 7, 10):
            answer, changed = self.at_once(self.passes, change)
        self.assertIn(changed, ("CHANGED", "STALE_EFFECT"))
        # Either way the check counts for 07:00, which was already due.
        self.assertEqual(answer["obligation_id"], str(self.row(0, 7).pk))
        self.assertEqual(self.open_now(0, 11, 30), {7: "SATISFIED"})


class ChecklistEffectTests(ChangeCase):
    """Publishing a version and ending the checklist."""

    def preview(self, *when, **values):
        with self.at(*when):
            effect = checklist_commands.end_checklist(
                asset_id=self.asset_id,
                checklist_id=self.checklist_id,
                reason="Synthetic",
                user=self.admin,
                preview=True,
                **admin_pages.context_ids(self.admin),
            )
        return [(o.kind, len(o.items)) for o in effect.outcomes]

    def test_the_end_of_the_checklist(self):
        self.check(0, 6, 10)
        self.assertEqual(self.preview(0, 5), [])
        self.assertEqual(self.preview(0, 6, 30), [("DROPPED", 1)])
        self.assertEqual(self.preview(0, 7, 30), [("MISSED", 1)])

    def test_an_unconfirmed_end_or_version_is_refused(self):
        for change in (self.end_unconfirmed, self.remove_unconfirmed):
            with self.assertRaises(CommandRefused) as caught, self.at(0, 7, 30):
                change()
            self.assertEqual(caught.exception.reason_code, "STALE_EFFECT")

    def end_unconfirmed(self):
        checklist_commands.end_checklist(
            asset_id=self.asset_id,
            checklist_id=self.checklist_id,
            reason="Synthetic",
            user=self.admin,
            **admin_pages.context_ids(self.admin),
        )

    def remove_unconfirmed(self):
        with patch("cya.maintenance.tests.test_asset_problem_database.confirm", unconfirmed):
            self.new_version(self.power["asset_item_id"])

    def test_a_removed_item_is_missed_and_an_added_one_waits(self):
        """AC-75(10): owed from the next window that opens after the version."""
        with self.at(0, 7, 30):
            self.new_version(self.power["asset_item_id"])
        self.assertEqual(self.open_now(0, 7, 40, pin=self.leads), {7: "MISSED"})
        self.assertEqual(self.open_now(0, 7, 40), {7: "DUE"})

    def test_a_version_from_the_very_moment_that_the_window_opens_decides_its_items(self):
        with self.at(0, 6):
            self.new_version(self.leads["asset_item_id"])
        for moment in ((0, 6, 10), (0, 7, 30)):
            self.assertEqual(self.open_now(*moment), {})
        self.assertIn(7, self.open_now(0, 7, 30, pin=self.leads))


class ModuleBreakChangeTests(ChangeCase):
    def test_a_change_before_the_break_holds_after_it(self):
        self.change(0, 6, 30, due=time(12))
        with self.broken((0, 9), (0, 11, 30)):
            self.reconcile(0, 11, 30)
            self.assertEqual(self.open_now(0, 11, 40), {12: "CURRENT"})


class BackstopTests(ChangeCase):
    def test_nothing_is_rewritten_or_deleted(self):
        before = list(Obligation.all_subjects.order_by("pk").values())
        self.change(0, 6, 30, due=time(9))
        self.end(0, 7, revision=2)
        self.assertEqual(
            [row for row in Obligation.all_subjects.order_by("pk").values() if row in before],
            before,
        )
