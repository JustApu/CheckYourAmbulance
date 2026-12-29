"""When windows open over the revisions of a schedule (SPEC EQC-8, EQC-9, issue #838)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace

from django.test import SimpleTestCase

from cya.equipment_maintenance.check_windows import late_limit, windows

HOUR = timedelta(hours=1)
TICK = timedelta(microseconds=1)


def at(day, hour=0, minute=0):
    return datetime(2026, 6, day, hour, minute, tzinfo=UTC)


def revision(number, effective_at, **values):
    """Due at 07:00 UTC every day, with an hour each side."""
    return SimpleNamespace(
        pk=f"revision-{number}",
        event="SET",
        actor_user_id="someone",
        effective_at=effective_at,
        zone="UTC",
        **{
            "repeat": "daily",
            "weekdays": None,
            "every": None,
            "first_date": date(2026, 6, 1),
            "due_time": time(7),
            "window_seconds": 3600,
            "grace_seconds": 3600,
            **values,
        },
    )


def ended(number, effective_at):
    return SimpleNamespace(pk=f"revision-{number}", event="ENDED", effective_at=effective_at)


MONTHLY = {"repeat": "months", "every": 1, "first_date": date(2026, 6, 20)}


class WindowTests(SimpleTestCase):
    def opened(self, rows, start, end):
        return [
            (w.schedule_id[-1], w.due.due_at, w.opens_at, w.until)
            for w in windows(rows, start, end)
        ]

    def test_a_window_is_taken_by_when_it_opens(self):
        rows = [revision(1, at(1))]
        self.assertEqual(
            self.opened(rows, at(2, 7), at(3, 6) - TICK), [("1", at(2, 7), at(2, 6), None)]
        )
        self.assertEqual(len(self.opened(rows, at(2, 7), at(3, 6))), 2)
        # A window of three days is no special case.
        rows = [revision(1, at(1), **MONTHLY, window_seconds=3 * 86400)]
        self.assertEqual(self.opened(rows, at(1), at(17, 7) - TICK), [])
        self.assertEqual(self.opened(rows, at(1), at(17, 7)), [("1", at(20, 7), at(17, 7), None)])

    def test_the_first_window_opens_no_earlier_than_its_schedule(self):
        rows = [revision(1, at(2, 6, 30))]
        self.assertEqual(self.opened(rows, at(1), at(2, 12)), [("1", at(2, 7), at(2, 6, 30), None)])

    def test_a_due_time_belongs_to_the_revision_in_force_then(self):
        rows = [revision(1, at(1)), revision(2, at(2, 6, 30), due_time=time(9))]
        self.assertEqual(
            self.opened(rows, at(2), at(2, 12)),
            [("1", at(2, 7), at(2, 6), at(2, 6, 30)), ("2", at(2, 9), at(2, 8), None)],
        )
        self.assertEqual(self.opened([revision(1, at(1)), ended(2, at(2, 5))], at(2), at(9)), [])


class LateLimitTests(SimpleTestCase):
    def limit(self, *later, due=2):
        found = late_limit([revision(1, at(1)), *later], "revision-1", at(due, 7), at(due, 6))
        return found and (found.at, found.ended)

    def test_the_next_window_is_the_limit(self):
        self.assertEqual(self.limit(), (at(3, 6), False))

    def test_a_change_moves_it_to_the_first_window_of_the_new_schedule(self):
        """Due daily and not done; the schedule becomes monthly: owed until the 20th at 06:00."""
        self.assertEqual(self.limit(revision(2, at(2, 8, 30), **MONTHLY)), (at(20, 6), False))

    def test_a_change_after_the_next_window_opened_does_not_move_it(self):
        self.assertEqual(self.limit(revision(2, at(3, 6), **MONTHLY)), (at(20, 6), False))
        self.assertEqual(self.limit(revision(2, at(3, 6) + TICK, **MONTHLY)), (at(3, 6), False))

    def test_a_first_window_that_should_be_open_already_opens_with_the_change(self):
        change = revision(2, at(2, 8, 30), due_time=time(9))
        self.assertEqual(self.limit(change), (at(2, 8, 30), False))

    def test_a_schedule_replaced_before_it_opened_a_window_is_passed_over(self):
        self.assertEqual(
            self.limit(revision(2, at(2, 9), **MONTHLY), revision(3, at(2, 10), due_time=time(12))),
            (at(2, 11), False),
        )

    def test_the_end_of_the_schedule_is_a_limit_of_its_own(self):
        self.assertEqual(self.limit(ended(2, at(2, 9))), (at(2, 9), True))
        self.assertEqual(self.limit(ended(2, at(3, 6) + TICK)), (at(3, 6), False))
        # Set again later, it owes nothing for the time between.
        self.assertEqual(self.limit(ended(2, at(2, 9)), revision(3, at(2, 10))), (at(2, 9), True))
