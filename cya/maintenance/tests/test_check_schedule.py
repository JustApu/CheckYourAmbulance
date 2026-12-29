"""Due times of an asset's checklist schedule (SPEC 22.0.0, EQC-8, AC-75(2) and AC-75(5))."""

import unittest
from datetime import UTC, date, datetime, time, timedelta
from itertools import islice, pairwise
from zoneinfo import ZoneInfo

from cya.maintenance.check_schedule import (
    DAY,
    HOUR,
    CheckSchedule,
    Repetition,
    ScheduleRefused,
    due_times,
    fewest_days,
    first_due_time,
    starting_window,
)

NEW_YORK = "America/New_York"
LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)
TICK = timedelta(microseconds=1)


def daily(first=date(2026, 1, 1)):
    return Repetition(first, "daily")


def on_days(*weekdays, first=date(2026, 1, 1)):
    return Repetition(first, "days_of_week", weekdays=weekdays)


def every_days(number, first=date(2026, 1, 1)):
    return Repetition(first, "days", every=number)


def every_months(number, first=date(2026, 1, 1)):
    return Repetition(first, "months", every=number)


def schedule(repetition, at=time(7), window=None, grace=None):
    usual = starting_window(repetition)
    return CheckSchedule(
        repetition, at, usual if window is None else window, usual if grace is None else grace
    )


def local(*parts, zone=NEW_YORK, fold=0):
    return datetime(*parts, tzinfo=ZoneInfo(zone), fold=fold).astimezone(UTC)


def dates(repetition, start, end):
    found = due_times(
        schedule(repetition),
        "UTC",
        LONG_AGO,
        datetime.combine(start, time(), UTC),
        datetime.combine(end, time(23), UTC),
    )
    return [due.due_date for due in found]


class DateTests(unittest.TestCase):
    def test_every_day_starts_on_the_first_date(self):
        self.assertEqual(
            dates(daily(date(2028, 2, 28)), date(2028, 2, 1), date(2028, 3, 1)),
            [date(2028, 2, 28), date(2028, 2, 29), date(2028, 3, 1)],
        )

    def test_chosen_days_of_the_week(self):
        # 1 January 2026 is a Thursday, so the Monday of that week is before the first date.
        self.assertEqual(
            dates(on_days(3, 0), date(2025, 12, 1), date(2026, 1, 12)),
            [date(2026, 1, 1), date(2026, 1, 5), date(2026, 1, 8), date(2026, 1, 12)],
        )

    def test_a_number_of_days_counts_from_the_first_date(self):
        self.assertEqual(
            dates(every_days(10), date(2026, 1, 12), date(2026, 2, 10)),
            [date(2026, 1, 21), date(2026, 1, 31), date(2026, 2, 10)],
        )

    def test_months_count_from_the_first_date_at_month_ends(self):
        self.assertEqual(
            dates(every_months(1, date(2026, 1, 31)), date(2026, 1, 1), date(2026, 5, 31)),
            [
                date(2026, 1, 31),
                date(2026, 2, 28),
                date(2026, 3, 31),
                date(2026, 4, 30),
                date(2026, 5, 31),
            ],
        )

    def test_month_ends_in_a_leap_year(self):
        self.assertEqual(
            dates(every_months(12, date(2027, 2, 28)), date(2028, 1, 1), date(2029, 12, 31)),
            [date(2028, 2, 28), date(2029, 2, 28)],
        )
        self.assertEqual(
            dates(every_months(12, date(2024, 2, 29)), date(2027, 1, 1), date(2028, 12, 31)),
            [date(2027, 2, 28), date(2028, 2, 29)],
        )

    def test_starting_late_gives_the_same_dates_as_starting_at_the_first(self):
        end = date(2029, 1, 1)
        for repetition in (
            daily(),
            on_days(1, 4, 6),
            every_days(9),
            every_months(5, date(2026, 1, 31)),
        ):
            whole = dates(repetition, date(2025, 1, 1), end)
            for start in (date(2026, 2, 27), date(2026, 2, 28), date(2026, 6, 30), whole[3]):
                with self.subTest(repetition=repetition, start=start):
                    self.assertEqual(
                        dates(repetition, start, end), [day for day in whole if day >= start]
                    )


class FewestDaysTests(unittest.TestCase):
    def test_fewest_days_between_two_due_dates(self):
        for repetition, days in (
            (daily(), 1),
            (on_days(2), 7),
            (on_days(0, 6), 1),
            (on_days(4, 1), 3),
            (on_days(0, 2, 4), 2),
            (every_days(45), 45),
            (every_months(1, date(2026, 1, 1)), 28),
            (every_months(1, date(2026, 1, 29)), 29),
            (every_months(1, date(2026, 1, 30)), 29),
            (every_months(1, date(2026, 1, 31)), 28),
            (every_months(2, date(2026, 1, 31)), 59),
            (every_months(12, date(2024, 2, 29)), 365),
            (every_months(4_800), 146_097),
            (every_months(4_801), 146_097 + 28),
        ):
            with self.subTest(repetition=repetition):
                self.assertEqual(fewest_days(repetition), days)

    def test_months_match_a_count_of_the_dates(self):
        for day in (1, 28, 29, 30, 31):
            for every in (1, 2, 3, 5, 6, 12):
                repetition = every_months(every, date(2026, 1, day))
                listed = dates(repetition, date(2026, 1, 1), date(2430, 1, 1))
                with self.subTest(day=day, every=every):
                    self.assertEqual(
                        fewest_days(repetition), min((b - a).days for a, b in pairwise(listed))
                    )

    def test_the_starting_window_follows_the_fewest_days(self):
        for repetition, seconds in (
            (daily(), HOUR),
            (every_days(2), HOUR),
            (on_days(0, 2, 4), HOUR),
            (every_days(3), DAY),
            (on_days(5), DAY),
            (every_days(13), DAY),
            (every_days(14), 3 * DAY),
            (every_months(1), 3 * DAY),
        ):
            with self.subTest(repetition=repetition):
                self.assertEqual(starting_window(repetition), seconds)
                schedule(repetition)


class WindowTests(unittest.TestCase):
    def test_the_daily_monitor(self):
        """AC-75(1): due at 07:00 with an hour on each side."""
        due = first_due_time(schedule(daily()), NEW_YORK, local(2026, 6, 10, 0))
        self.assertEqual(due.due_date, date(2026, 6, 10))
        self.assertEqual(due.due_at, local(2026, 6, 10, 7))
        self.assertEqual(due.opens_at, local(2026, 6, 10, 6))
        self.assertEqual(due.grace_until, local(2026, 6, 10, 8))
        self.assertEqual(due.next_opens_at, local(2026, 6, 11, 6))

    def test_the_monthly_boat(self):
        """AC-75(2): due on the first of each month at 08:00 with three days on each side."""
        boat = schedule(every_months(1), at=time(8))
        due = first_due_time(boat, NEW_YORK, local(2026, 3, 2, 0))
        self.assertEqual(due.due_at, local(2026, 4, 1, 8))
        self.assertEqual(due.opens_at, local(2026, 3, 29, 8))
        self.assertEqual(due.grace_until, local(2026, 4, 4, 8))
        self.assertEqual(due.next_opens_at, local(2026, 4, 28, 8))

    def test_nothing_is_due_before_the_schedule_takes_effect(self):
        effective = local(2026, 6, 10, 7) + TICK
        found = list(
            due_times(schedule(daily()), NEW_YORK, effective, local(2026, 6, 1), local(2026, 6, 12))
        )
        self.assertEqual([due.due_date.day for due in found], [11])
        exact = due_times(
            schedule(daily()), NEW_YORK, effective - TICK, local(2026, 6, 1), local(2026, 6, 12)
        )
        self.assertEqual([due.due_date.day for due in exact], [10, 11])

    def test_the_range_includes_both_ends(self):
        found = due_times(
            schedule(daily()), NEW_YORK, LONG_AGO, local(2026, 6, 10, 7), local(2026, 6, 11, 7)
        )
        self.assertEqual([due.due_date.day for due in found], [10, 11])
        empty = due_times(
            schedule(daily()), NEW_YORK, LONG_AGO, local(2026, 6, 11, 7), local(2026, 6, 10, 7)
        )
        self.assertEqual(list(empty), [])

    def test_another_zone_keeps_the_local_time(self):
        for zone in (NEW_YORK, "America/Chicago", "Pacific/Kiritimati", "Pacific/Pago_Pago"):
            with self.subTest(zone=zone):
                due = first_due_time(schedule(daily()), zone, local(2026, 6, 10, 0, zone=zone))
                self.assertEqual(due.due_at, local(2026, 6, 10, 7, zone=zone))

    def test_the_end_of_the_calendar(self):
        boat = schedule(every_months(1))
        due = first_due_time(boat, "UTC", datetime(9999, 11, 30, tzinfo=UTC))
        self.assertEqual(due.due_date, date(9999, 12, 1))
        self.assertIsNone(due.next_opens_at)
        self.assertEqual(due.grace_until, due.due_at + timedelta(days=3))
        self.assertIsNone(first_due_time(boat, "UTC", datetime(9999, 12, 2, tzinfo=UTC)))

    def test_the_last_dates_of_the_calendar_are_due(self):
        """Up to 31 December 9999, wherever the local time still has an instant."""
        december = datetime(9999, 12, 29, 12, tzinfo=UTC)
        for repetition in (
            daily(date(9999, 12, 30)),
            on_days(3, 4, first=date(9999, 12, 30)),
            every_days(1, date(9999, 12, 30)),
        ):
            with self.subTest(repetition=repetition):
                found = list(
                    due_times(
                        schedule(repetition),
                        "UTC",
                        LONG_AGO,
                        december,
                        datetime.max.replace(tzinfo=UTC),
                    )
                )
                self.assertEqual([due.due_date.day for due in found], [30, 31])
                self.assertEqual(found[0].next_opens_at, found[1].opens_at)
                self.assertIsNone(found[1].next_opens_at)
        last = first_due_time(schedule(every_months(1, date(9999, 10, 31))), "UTC", december)
        self.assertEqual(last.due_date, date(9999, 12, 31))
        # Three days of grace would pass the last instant that a datetime can hold.
        self.assertEqual(last.grace_until, datetime.max.replace(tzinfo=UTC))

    def test_the_first_dates_of_the_calendar(self):
        """A morning east of UTC has no instant on the first date, and a window starts no earlier."""
        early = schedule(daily(date.min), at=time(0, 30))
        begin = datetime.min.replace(tzinfo=UTC)
        for zone, day in (("UTC", 1), ("Asia/Tokyo", 2), (NEW_YORK, 1)):
            with self.subTest(zone=zone):
                self.assertEqual(first_due_time(early, zone, begin).due_date, date(1, 1, day))
        self.assertEqual(first_due_time(early, "UTC", begin).opens_at, begin)

    def test_the_last_evening_west_of_utc_has_no_instant(self):
        late = schedule(daily(date(9999, 12, 30)), at=time(20))
        end = datetime.max.replace(tzinfo=UTC)
        for zone, days in ((NEW_YORK, [30]), ("UTC", [30, 31]), ("Asia/Tokyo", [30, 31])):
            with self.subTest(zone=zone):
                start = datetime(9999, 12, 30, tzinfo=UTC)
                found = list(due_times(late, zone, LONG_AGO, start, end))
                self.assertEqual([due.due_date.day for due in found], days)
                self.assertIsNone(found[-1].next_opens_at)
        self.assertIsNone(first_due_time(late, "Asia/Tokyo", end))


class ClockChangeTests(unittest.TestCase):
    def test_a_skipped_time_is_the_first_instant_after_the_gap(self):
        due = first_due_time(schedule(daily(), at=time(2, 30)), NEW_YORK, local(2026, 3, 8, 0))
        self.assertEqual(due.due_at, datetime(2026, 3, 8, 7, tzinfo=UTC))
        self.assertEqual(due.opens_at, datetime(2026, 3, 8, 6, tzinfo=UTC))
        # The gap of this zone is 30 minutes.
        due = first_due_time(
            schedule(daily(), at=time(2, 10)),
            "Australia/Lord_Howe",
            local(2026, 10, 4, 0, zone="Australia/Lord_Howe"),
        )
        self.assertEqual(due.due_at, datetime(2026, 10, 3, 15, 30, tzinfo=UTC))

    def test_a_repeated_time_is_its_first_occurrence(self):
        due = first_due_time(schedule(daily(), at=time(1, 30)), NEW_YORK, local(2026, 11, 1, 0))
        self.assertEqual(due.due_at, datetime(2026, 11, 1, 5, 30, tzinfo=UTC))
        self.assertEqual(due.grace_until, datetime(2026, 11, 1, 6, 30, tzinfo=UTC))

    def test_the_window_is_elapsed_time(self):
        due = first_due_time(
            schedule(every_days(7, date(2026, 3, 8))), NEW_YORK, local(2026, 3, 8, 0)
        )
        self.assertEqual(due.opens_at, local(2026, 3, 7, 6))
        self.assertEqual(due.grace_until, local(2026, 3, 9, 7))

    def test_a_clock_change_cuts_the_earlier_grace_short(self):
        """A day of 23 hours: the windows of 11:59 and 12:00 hours overlap on that day only."""
        long = schedule(daily(), window=12 * HOUR - 60, grace=12 * HOUR)
        before, change, after = islice(
            due_times(long, NEW_YORK, LONG_AGO, local(2026, 3, 6, 7), local(2026, 3, 8, 7)), 3
        )
        self.assertEqual(before.grace_until - before.due_at, timedelta(hours=12))
        self.assertEqual(change.due_at, local(2026, 3, 7, 7))
        self.assertEqual(after.opens_at - change.due_at, timedelta(hours=11, minutes=1))
        self.assertEqual(change.next_opens_at, after.opens_at)
        self.assertEqual(change.grace_until, after.opens_at - TICK)
        self.assertEqual(after.grace_until - after.due_at, timedelta(hours=12))

    def test_windows_that_only_touch_are_cut_too(self):
        """Both ends of a window are on time, so an instant never belongs to two due times."""
        touching = schedule(daily(), window=11 * HOUR, grace=12 * HOUR)
        change = first_due_time(touching, NEW_YORK, local(2026, 3, 7, 7))
        self.assertEqual(change.grace_until, change.next_opens_at - TICK)
        self.assertEqual(change.next_opens_at - change.due_at, timedelta(hours=12))

    def test_a_window_may_open_before_the_earlier_due_time(self):
        """The grace then ends before the due time: a check counts for the next one (EQC-9)."""
        widest = schedule(daily(), window=DAY - 60, grace=0)
        change = first_due_time(widest, NEW_YORK, local(2026, 3, 7, 7))
        self.assertEqual(change.next_opens_at, change.due_at - timedelta(minutes=59))
        self.assertEqual(change.grace_until, change.next_opens_at - TICK)
        self.assertGreater(change.grace_until, change.opens_at)

    def test_a_date_that_the_zone_skipped_is_not_due_twice(self):
        """Samoa went from 29 to 31 December 2011."""
        zone = "Pacific/Apia"
        found = list(
            due_times(
                schedule(daily(date(2011, 12, 1)), at=time(0)),
                zone,
                LONG_AGO,
                local(2011, 12, 29, 0, zone=zone),
                local(2012, 1, 1, 0, zone=zone),
            )
        )
        self.assertEqual([due.due_date.day for due in found], [29, 30, 1])
        self.assertEqual(found[1].due_at, local(2011, 12, 31, 0, zone=zone))
        self.assertEqual(found[0].next_opens_at, found[1].opens_at)

    def test_windows_of_a_year_never_overlap(self):
        for zone in (NEW_YORK, "Europe/London", "Australia/Lord_Howe", "UTC"):
            for minute in range(0, 24 * 60, 30):
                at = time(minute // 60, minute % 60)
                tight = schedule(daily(), at=at, window=DAY - HOUR, grace=HOUR - 1)
                year = list(due_times(tight, zone, LONG_AGO, local(2026, 1, 1), local(2027, 1, 1)))
                for earlier, later in pairwise(year):
                    self.assertLess(earlier.due_at, later.due_at)
                    self.assertLess(earlier.opens_at, later.opens_at)
                    self.assertLess(earlier.grace_until, later.opens_at)
                    self.assertEqual(earlier.next_opens_at, later.opens_at)


class RefusalTests(unittest.TestCase):
    def assertRefused(self, code, build, *args, **kwargs):
        with self.assertRaises(ScheduleRefused) as refused:
            build(*args, **kwargs)
        self.assertEqual(refused.exception.code, code)

    def test_a_grace_that_reaches_the_next_window(self):
        """AC-75(5)"""
        for repetition, gap in (
            (daily(), DAY),
            (on_days(0, 2), 2 * DAY),
            (every_months(1), 28 * DAY),
        ):
            with self.subTest(repetition=repetition):
                schedule(repetition, window=HOUR, grace=gap - HOUR - 1)
                self.assertRefused("overlap", schedule, repetition, window=HOUR, grace=gap - HOUR)

    def test_malformed_repetitions(self):
        first = date(2026, 1, 1)
        for code, fields in (
            ("first_date", {"first_date": None, "repeat": "daily"}),
            ("first_date", {"first_date": datetime(2026, 1, 1), "repeat": "daily"}),
            ("repeat", {"first_date": first, "repeat": "hourly"}),
            ("repeat", {"first_date": first, "repeat": None}),
            ("repeat", {"first_date": first, "repeat": ["daily"]}),
            ("repeat", {"first_date": first, "repeat": {"daily": 1}}),
            ("weekdays", {"first_date": first, "repeat": "days_of_week", "weekdays": ([1],)}),
            ("weekdays", {"first_date": first, "repeat": "days_of_week", "weekdays": None}),
            ("every", {"first_date": first, "repeat": "days", "every": [3]}),
            ("weekdays", {"first_date": first, "repeat": "days_of_week"}),
            ("weekdays", {"first_date": first, "repeat": "days_of_week", "weekdays": (7,)}),
            ("weekdays", {"first_date": first, "repeat": "days_of_week", "weekdays": (True,)}),
            ("weekdays", {"first_date": first, "repeat": "days_of_week", "weekdays": (1, 1)}),
            ("weekdays", {"first_date": first, "repeat": "days_of_week", "weekdays": [1]}),
            ("weekdays", {"first_date": first, "repeat": "daily", "weekdays": (1,)}),
            ("every", {"first_date": first, "repeat": "daily", "every": 1}),
            ("every", {"first_date": first, "repeat": "days"}),
            ("every", {"first_date": first, "repeat": "days", "every": 0}),
            ("every", {"first_date": first, "repeat": "months", "every": True}),
            ("every", {"first_date": first, "repeat": "months", "every": 1.5}),
        ):
            with self.subTest(fields=fields):
                self.assertRefused(code, Repetition, **fields)

    def test_malformed_schedules(self):
        for repetition in (None, [], {"repeat": "daily"}, date(2026, 1, 1)):
            with self.subTest(repetition=repetition):
                self.assertRefused("repetition", CheckSchedule, repetition, time(7), HOUR, HOUR)

    def test_malformed_times(self):
        self.assertRefused("due_time", schedule, daily(), at="07:00")
        self.assertRefused("due_time", schedule, daily(), at=time(7, tzinfo=UTC))
        for code, field in (("window_seconds", "window"), ("grace_seconds", "grace")):
            for seconds in (-1, 1.5, True, 2**31, "3600", [HOUR]):
                with self.subTest(field=field, seconds=seconds):
                    self.assertRefused(code, schedule, daily(), **{field: seconds})

    def test_naive_instants_and_unknown_zones(self):
        with self.assertRaises(ValueError):
            first_due_time(schedule(daily()), NEW_YORK, datetime(2026, 1, 1))
        with self.assertRaises(KeyError):
            first_due_time(schedule(daily()), "America/Nowhere", LONG_AGO)
