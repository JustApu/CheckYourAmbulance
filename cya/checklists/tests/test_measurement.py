"""Limits, steps and choices of a measurement (SPEC 4.4 MSL-1 to MSL-3, issue #880)."""

from decimal import Decimal

from django.db import DatabaseError, connection, transaction
from django.test import SimpleTestCase

from cya.checklists import measurement
from cya.checklists.models import ChecklistItemDef
from cya.checklists.tests.support import ALL_OUTCOMES, ChecklistCase
from cya.checklists.validation import ChecklistValidationError


def bound(value, inclusive=True):
    return {"value": value, "inclusive": inclusive}


GAUGE = {"lowest": bound("500"), "highest": bound("2200", False), "step": "50"}
FUEL = {
    "lowest": bound("0.5"),
    "choices": [
        {"label": "Empty", "value": "0"},
        {"label": "1/2", "value": "0.5"},
        {"label": "Full", "value": "1"},
    ],
}


class RuleTests(SimpleTestCase):
    def clean(self, value, kind="MEASUREMENT", allowed=ALL_OUTCOMES):
        return measurement.clean(value, kind=kind, allowed_outcomes=allowed)

    def refused(self, value, **kwargs):
        with self.assertRaises(measurement.MeasurementRuleError):
            self.clean(value, **kwargs)

    def test_absent_parts_mean_a_manual_item(self):
        self.assertIsNone(self.clean(None))
        self.assertIsNone(self.clean({}))
        self.assertIsNone(self.clean({"lowest": None, "step": None, "choices": []}))

    def test_numbers_are_kept_as_plain_decimal_text(self):
        stored = self.clean({"lowest": bound("0.50"), "highest": bound("5E+2"), "step": 5})
        self.assertEqual(stored, {"lowest": bound("0.5"), "highest": bound("500"), "step": "5"})
        self.assertEqual(self.clean(stored), stored)

    def test_malformed_parts_are_refused(self):
        for value in (
            [],
            "500",
            {"other": 1},
            {"lowest": "500"},
            {"lowest": {"value": "500"}},
            {"lowest": {"value": "500", "inclusive": 1}},
            {"lowest": bound(1.5)},
            {"lowest": bound("NaN")},
            {"lowest": bound("Infinity")},
            {"lowest": bound(True)},
            {"lowest": bound("1e30")},
            {"lowest": bound("0.00000000001")},
            {"step": "0"},
            {"step": "-5"},
            {"choices": [{"label": "Only", "value": "1"}]},
            {"choices": [{"label": "A", "value": "1"}, {"label": " a ", "value": "2"}]},
            {"choices": [{"label": "A", "value": "1"}, {"label": "B", "value": "1.0"}]},
            {"choices": [{"label": "", "value": "1"}, {"label": "B", "value": "2"}]},
            {"choices": [{"label": str(n), "value": str(n)} for n in range(51)]},
        ):
            with self.subTest(value=value):
                self.refused(value)

    def test_a_step_and_choices_exclude_each_other(self):
        self.refused({"step": "5", "choices": FUEL["choices"]})

    def test_limits_need_a_measurement_that_may_fail(self):
        self.refused(GAUGE, kind="QUANTITY")
        self.refused(GAUGE, allowed=["PASSED"])
        # Without limits nothing is Failed by its value, so Failed may be left out.
        self.assertEqual(self.clean({"step": "5"}, allowed=["PASSED"]), {"step": "5"})

    def test_limits_that_nothing_can_meet_are_refused(self):
        self.refused({"lowest": bound("10"), "highest": bound("5")})
        self.refused({"lowest": bound("5"), "highest": bound("5", False)})
        self.refused({"lowest": bound("51"), "highest": bound("99"), "step": "50"})
        self.refused({"lowest": bound("50", False), "highest": bound("100", False), "step": "50"})
        self.refused({"lowest": bound("2"), "choices": FUEL["choices"]})
        self.assertIsNotNone(self.clean({"lowest": bound("5"), "highest": bound("5")}))

    def test_each_limit_is_inclusive_or_exclusive(self):
        for number, inside in (("499", False), ("500", True), ("2199", True), ("2200", False)):
            self.assertIs(measurement.within(GAUGE, Decimal(number)), inside, number)
        self.assertTrue(measurement.within(None, Decimal(-1)))

    def test_the_step_is_counted_from_zero_and_never_rounded(self):
        rules = {"lowest": bound("25"), "step": "50"}
        self.assertFalse(measurement.accepts(rules, Decimal("75")))
        self.assertTrue(measurement.accepts(rules, Decimal("100")))
        self.assertTrue(measurement.accepts(rules, Decimal("-50")))
        self.assertFalse(measurement.accepts({"step": "0.1"}, Decimal("0.30000001")))
        self.assertTrue(measurement.accepts({"step": "0.1"}, Decimal("0.3")))

    def test_only_a_listed_choice_can_be_entered(self):
        self.assertTrue(measurement.accepts(FUEL, Decimal("0.50")))
        self.assertFalse(measurement.accepts(FUEL, Decimal("0.75")))

    def test_words_for_people(self):
        self.assertEqual(
            measurement.limits_text(GAUGE, "psi"), "At least 500 and less than 2200 psi"
        )
        self.assertEqual(
            measurement.rules_text(GAUGE, "psi"),
            "At least 500 and less than 2200 psi. Steps of 50 psi",
        )
        self.assertEqual(
            measurement.value_text(FUEL, Decimal("0.5000"), "tanks"), "1/2 (0.5 tanks)"
        )
        self.assertEqual(measurement.value_text(None, Decimal("450"), "psi"), "450 psi")
        self.assertEqual(measurement.rules_text(None, "psi"), "")


class StoredRuleTests(ChecklistCase):
    def test_a_published_item_keeps_its_rules(self):
        self.published_version(
            [self.spec(self.suction, kind="MEASUREMENT", unit="psi", measurement_rules=GAUGE)]
        )
        self.assertEqual(self.resolve().items[0].requirement.measurement_rules, GAUGE)

    def test_a_draft_with_unusable_rules_is_refused(self):
        for fields in (
            {"kind": "MEASUREMENT", "unit": "psi", "measurement_rules": {"step": "0"}},
            {"kind": "PRESENCE_CONDITION", "measurement_rules": GAUGE},
        ):
            with self.assertRaises(ChecklistValidationError):
                self.draft([self.spec(self.suction, **fields)])
        self.assertFalse(ChecklistItemDef.objects.exists())

    def test_the_database_keeps_rules_to_measurements(self):
        self.draft([self.spec(self.suction)])
        row = ChecklistItemDef.objects.get()
        with (
            self.assertRaises(DatabaseError),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                'UPDATE checklist_item_def SET measurement_rules=\'{"step":"5"}\' WHERE id=%s',
                [row.pk],
            )
