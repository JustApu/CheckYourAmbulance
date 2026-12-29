"""States of a contract and what stays withheld (SPEC MCO-2, MCO-3, MCO-5, MCO-6; issue #813)."""

from datetime import UTC, date, datetime

from django.test import SimpleTestCase

from cya.maintenance.contract_state import (
    SubjectEvent,
    Term,
    contract_state,
    in_force,
    needs_both_modules,
    overlap,
    shared_periods,
)

YEAR = Term(1, date(2026, 1, 1), date(2026, 12, 31))
NEXT = Term(2, date(2027, 1, 1), date(2027, 12, 31))
LATER = Term(2, date(2027, 2, 1), date(2027, 12, 31))
DAYS = [90, 30, 7]


def at(day):
    return datetime(2026, 1, day, tzinfo=UTC)


class ContractStateTests(SimpleTestCase):
    def names(self, terms, *days, **options):
        return [contract_state(terms, day, DAYS, **options).name for day in days]

    def test_a_term_is_in_force_through_its_end_date(self):
        self.assertEqual(
            self.names(
                [YEAR],
                date(2025, 12, 31),
                date(2026, 1, 1),
                date(2026, 10, 1),
                date(2026, 10, 2),
                date(2026, 12, 31),
                date(2027, 1, 1),
            ),
            ["not_started", "active", "active", "expiring", "expiring", "expired"],
        )

    def test_the_smallest_interval_is_named(self):
        found = [
            contract_state([YEAR], day, DAYS).interval
            for day in (date(2026, 10, 2), date(2026, 12, 1), date(2026, 12, 24))
        ]
        self.assertEqual(found, [90, 30, 7])
        self.assertEqual(contract_state([YEAR], date(2026, 12, 31), []).name, "active")

    def test_a_term_without_an_end_never_expires(self):
        self.assertEqual(self.names([Term(1, date(2020, 1, 1))], date(2099, 1, 1)), ["active"])

    def test_a_renewal_without_a_gap_prevents_the_warning(self):
        self.assertEqual(self.names([NEXT, YEAR], date(2026, 12, 31)), ["active"])
        self.assertEqual(
            contract_state([YEAR, NEXT], date(2026, 12, 31), DAYS).until, date(2027, 12, 31)
        )
        self.assertEqual(
            self.names([YEAR, LATER], date(2026, 12, 31), date(2027, 1, 15), date(2027, 2, 1)),
            ["expiring", "not_started", "active"],
        )

    def test_an_ended_contract_is_ended_and_its_last_day_counts_for_work(self):
        end = date(2026, 6, 10)
        self.assertEqual(self.names([YEAR], end, date(2030, 1, 1), ended_on=end), ["ended"] * 2)
        self.assertTrue(in_force([YEAR], end, ended_on=end))
        self.assertFalse(in_force([YEAR], date(2026, 6, 11), ended_on=end))
        self.assertFalse(in_force([YEAR, LATER], date(2027, 1, 15)))

    def test_terms_may_not_share_a_day(self):
        self.assertIsNone(overlap([NEXT, YEAR]))
        self.assertEqual(overlap([Term(2, date(2026, 12, 31)), YEAR]), (1, 2))
        self.assertEqual(overlap([Term(1, date(2026, 1, 1)), NEXT]), (1, 2))


class WithheldTests(SimpleTestCase):
    def periods(self, *events):
        return shared_periods(
            SubjectEvent(at(day), kind, subject, added) for day, kind, subject, added in events
        )

    def test_only_the_time_with_both_kinds_is_shared(self):
        self.assertEqual(self.periods((1, "vehicle", "v", True)), [])
        self.assertEqual(
            self.periods(
                (1, "vehicle", "v", True),
                (5, "asset", "a", True),
                (6, "asset", "b", True),
                (7, "asset", "a", False),
                (9, "asset", "b", False),
                (12, "asset", "a", True),
            ),
            [(at(5), at(9)), (at(12), None)],
        )

    def test_an_exchange_in_one_command_is_not_shared(self):
        for order in ((True, False), (False, True)):
            events = [(5, "asset", "a", True), (5, "vehicle", "v", False)]
            events = events if order[0] else events[::-1]
            with self.subTest(order=order):
                self.assertEqual(self.periods((1, "vehicle", "v", True), *events), [])

    def test_before_during_and_after_a_shared_period(self):
        past = [(at(5), at(9))]
        for name, recorded, replaced, withheld in (
            ("replaced before it", 1, 4, False),
            ("replaced as it began", 1, 5, False),
            ("replaced during it", 1, 6, True),
            ("in effect across it", 1, None, True),
            ("recorded as it began", 5, 6, True),
            ("recorded during it", 7, None, True),
            ("recorded as it ended", 9, None, False),
            ("recorded after it", 10, None, False),
        ):
            with self.subTest(name):
                self.assertIs(
                    needs_both_modules(past, at(recorded), replaced and at(replaced)), withheld
                )

    def test_everything_is_withheld_while_both_are_covered(self):
        now = [(at(5), None)]
        self.assertTrue(needs_both_modules(now, at(1), at(2)))
        self.assertTrue(needs_both_modules(now, at(8)))
        self.assertFalse(needs_both_modules([], at(1)))
