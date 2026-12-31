"""How a check's date and value decide its outcome (SPEC EXD-1 to EXD-4, MSL-1, MSL-2; #880)."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase

from cya.checklists.tests.support import ALL_OUTCOMES
from cya.checks.judging import CheckError, date_reading, parse_date, settle

DAY = date(2026, 6, 10)
GOOD, OVER = date(2026, 6, 10), date(2026, 6, 9)  # usable on its date, over the day after
LIMITS = {
    "lowest": {"value": "500", "inclusive": True},
    "highest": {"value": "2200", "inclusive": True},
    "step": "50",
}


def item(kind="PRESENCE_CONDITION", tracked=True, allowed=ALL_OUTCOMES, rules=None):
    return SimpleNamespace(
        effective_quantity=6,
        requirement=SimpleNamespace(
            kind=kind,
            unit="psi",
            expiration_tracked=tracked,
            allowed_outcomes=allowed,
            measurement_rules=rules,
        ),
    )


def judged(subject, outcome=None, **values):
    """(outcome, date reading) after settling, as the check would store them."""
    shape = {
        "outcome": outcome,
        "quantity": None,
        "measurement": None,
        "explanation": None,
        "expiration_date": None,
        "no_date_reason": None,
        **values,
    }
    settle(subject, shape, DAY)
    return shape["outcome"], date_reading(shape)


class JudgingCase(SimpleTestCase):
    def refused(self, code, *args, **kwargs):
        with self.assertRaises(CheckError) as caught:
            judged(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, str(caught.exception))


class DateTests(JudgingCase):
    def test_a_usable_date_passes_and_an_expired_one_fails(self):
        self.assertEqual(judged(item(), "PASSED", expiration_date=GOOD), ("PASSED", "DATED"))
        self.assertEqual(judged(item(), expiration_date=OVER), ("FAILED", "DATED"))
        self.assertEqual(judged(item(), "FAILED", expiration_date=OVER), ("FAILED", "DATED"))
        self.assertEqual(judged(item(), "FAILED", expiration_date=GOOD), ("FAILED", "DATED"))
        self.refused("INVALID_OUTCOME", item(), "PASSED", expiration_date=OVER)

    def test_an_expired_date_fails_where_failed_is_not_allowed(self):
        strict = item(allowed=["PASSED", "UNABLE_TO_INSPECT"])
        self.assertEqual(judged(strict, expiration_date=OVER)[0], "FAILED")
        self.assertEqual(judged(strict, "FAILED", expiration_date=OVER)[0], "FAILED")
        self.refused("INVALID_OUTCOME", strict, "FAILED", expiration_date=GOOD)

    def test_a_date_or_the_reason_for_none_is_needed(self):
        for outcome in ("PASSED", "FAILED"):
            self.refused("EXPIRATION_DATE_REQUIRED", item(), outcome)
        self.assertEqual(
            judged(item(), "FAILED", no_date_reason="UNREADABLE"), ("FAILED", "UNREADABLE")
        )
        self.assertEqual(judged(item(), no_date_reason="UNREADABLE")[0], "FAILED")
        self.refused("INVALID_OUTCOME", item(), "PASSED", no_date_reason="UNREADABLE")
        self.refused(
            "INVALID_OBSERVATION",
            item(),
            "FAILED",
            expiration_date=GOOD,
            no_date_reason="UNREADABLE",
        )

    def test_nothing_there_has_no_date(self):
        self.assertEqual(
            judged(item(), "FAILED", no_date_reason="NO_UNITS"), ("FAILED", "NO_UNITS")
        )
        self.refused("INVALID_OUTCOME", item(), "PASSED", no_date_reason="NO_UNITS")

    def test_a_count_of_zero_says_that_nothing_is_there(self):
        counted = item("QUANTITY")
        self.assertEqual(judged(counted, quantity=0), ("FAILED", "NO_UNITS"))
        self.refused("INVALID_OBSERVATION", counted, quantity=0, expiration_date=GOOD)
        self.refused("INVALID_OBSERVATION", counted, quantity=2, no_date_reason="NO_UNITS")

    def test_a_count_and_a_date_each_can_fail_the_item(self):
        counted = item("QUANTITY")
        self.assertEqual(judged(counted, quantity=6, expiration_date=GOOD)[0], "PASSED")
        self.assertEqual(judged(counted, quantity=5, expiration_date=GOOD)[0], "FAILED")
        self.assertEqual(judged(counted, quantity=6, expiration_date=OVER)[0], "FAILED")

    def test_unable_to_inspect_has_a_reason_and_no_date(self):
        self.refused("EXPLANATION_REQUIRED", item(), "UNABLE_TO_INSPECT")
        self.refused(
            "INVALID_OBSERVATION",
            item(),
            "UNABLE_TO_INSPECT",
            explanation="Synthetic.",
            expiration_date=GOOD,
        )
        self.assertEqual(
            judged(item(), "UNABLE_TO_INSPECT", explanation="Synthetic."),
            ("UNABLE_TO_INSPECT", None),
        )

    def test_an_item_without_a_date_takes_none(self):
        plain = item(tracked=False)
        self.assertEqual(judged(plain, "PASSED"), ("PASSED", None))
        self.refused("INVALID_OBSERVATION", plain, "PASSED", expiration_date=GOOD)
        self.refused("INVALID_OBSERVATION", plain, "FAILED", no_date_reason="NO_UNITS")

    def test_only_a_whole_iso_date_is_read(self):
        self.assertEqual(parse_date("2026-06-09", "expiration_date"), OVER)
        for text in ("2026-6-9", "20260609", "2026-02-30", "2026-06", "", 20260609):
            with self.subTest(text=text), self.assertRaises(CheckError):
                parse_date(text, "expiration_date")


class MeasurementTests(JudgingCase):
    def measured(self, value, outcome=None, rules=LIMITS, tracked=False, **extra):
        subject = item("MEASUREMENT", tracked=tracked, rules=rules)
        return judged(subject, outcome, measurement=(Decimal(value), "psi"), **extra)[0]

    def test_the_limits_decide(self):
        for value, outcome in (
            ("450", "FAILED"),
            ("500", "PASSED"),
            ("2200", "PASSED"),
            ("2250", "FAILED"),
        ):
            self.assertEqual(self.measured(value), outcome, value)

    def test_the_crew_can_only_make_it_worse(self):
        self.assertEqual(self.measured("1000", "FAILED"), "FAILED")
        with self.assertRaises(CheckError) as caught:
            self.measured("450", "PASSED")
        self.assertEqual(caught.exception.code, "INVALID_OBSERVATION")

    def test_a_value_off_the_step_is_refused_whatever_the_outcome(self):
        for outcome in (None, "PASSED", "FAILED"):
            with self.assertRaises(CheckError) as caught:
                self.measured("1025", outcome)
            self.assertEqual(caught.exception.code, "INVALID_OBSERVATION")

    def test_without_limits_the_person_decides(self):
        self.assertEqual(self.measured("1", "PASSED", rules=None), "PASSED")
        with self.assertRaises(CheckError) as caught:
            self.measured("1", rules=None)
        self.assertEqual(caught.exception.code, "INVALID_OUTCOME")

    def test_a_dated_measurement_that_is_not_there_has_no_value(self):
        subject = item("MEASUREMENT", rules=LIMITS)
        self.assertEqual(
            judged(subject, "FAILED", no_date_reason="NO_UNITS"), ("FAILED", "NO_UNITS")
        )
        self.assertEqual(self.measured("1000", tracked=True, expiration_date=OVER), "FAILED")
