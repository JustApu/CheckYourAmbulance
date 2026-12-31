"""Limits, steps and choices as typed in forms and files (SPEC MSL-1, MSL-2, IMP-8; issue #880)."""

from types import SimpleNamespace

from django.test import SimpleTestCase

from cya.checklists import measurement_text as text
from cya.checklists.measurement import MeasurementRuleError, clean

RULES = {
    "lowest": {"value": "0.5", "inclusive": False},
    "highest": {"value": "1", "inclusive": True},
    "choices": [
        {"label": "Empty", "value": "0"},
        {"label": "5/8", "value": "0.625"},
        {"label": "a=b", "value": "1"},
    ],
}


class MeasurementTextTests(SimpleTestCase):
    def test_rules_round_trip_through_both_text_forms(self):
        for separator in ("|", "\n"):
            with self.subTest(separator=separator):
                typed = text.to_text(RULES, separator)
                self.assertEqual((typed["lowest"], typed["highest"]), (">0.5", "1"))
                self.assertEqual(text.from_text(typed, separator), RULES)

    def test_signs_say_whether_the_limit_itself_passes(self):
        for typed, inclusive in (("500", True), (">=500", True), (">500", False), ("> 500", False)):
            with self.subTest(typed=typed):
                self.assertEqual(
                    text.from_text({"lowest": typed}),
                    {"lowest": {"value": "500", "inclusive": inclusive}},
                )
        for fields in ({"lowest": "<500"}, {"highest": ">500"}, {"choices": "Empty"}):
            with self.subTest(fields=fields), self.assertRaises(MeasurementRuleError):
                text.from_text(fields)

    def test_empty_fields_mean_no_rules(self):
        self.assertIsNone(text.from_text({"lowest": " ", "choices": "\n"}, "\n"))
        self.assertEqual(set(text.to_text(None).values()), {""})

    def test_an_item_keeps_rules_its_file_does_not_mention(self):
        fields = {"kind": "MEASUREMENT", "unit": "tanks", "allowed_outcomes": ["PASSED", "FAILED"]}
        current = SimpleNamespace(measurement_rules=RULES, unit="tanks")
        self.assertEqual(
            text.kept_rules(fields, current),
            clean(RULES, kind="MEASUREMENT", allowed_outcomes=["PASSED", "FAILED"]),
        )
        self.assertIsNone(text.kept_rules(fields, None))
        self.assertIsNone(text.kept_rules({**fields, "kind": "QUANTITY"}, current))
        with self.assertRaisesRegex(MeasurementRuleError, "tanks"):
            text.kept_rules({**fields, "unit": "litres"}, current)
