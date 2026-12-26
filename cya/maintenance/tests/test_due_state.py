"""Boundary tests for the pure maintenance due-state calculator."""

import unittest
from datetime import date, datetime
from decimal import Decimal

from cya.maintenance.due_state import (
    CompletedWork,
    MaintenanceRule,
    MeterReading,
    StartingPoint,
    TimeInterval,
    UsageInterval,
    calculate_due_state,
    validate_rule_warning_margin,
)

D = Decimal


def reading(value: str, unit: str = "mi", on: date = date(2026, 3, 1)) -> MeterReading:
    return MeterReading(D(value), unit, on)


def rule(
    intervals,
    *,
    start=date(2026, 1, 10),
    start_readings=(),
    fixed=False,
    subject="vehicle",
):
    return MaintenanceRule(
        subject,
        StartingPoint(start, tuple(start_readings)),
        tuple(intervals),
        fixed,
    )


class DueStateTests(unittest.TestCase):
    def test_ac59_distance_margin_and_threshold_override_date(self):
        current = reading("44500")
        result = calculate_due_state(
            rule(
                (TimeInterval(6, "months"), UsageInterval(D("5000"), "mi")),
                start_readings=(reading("40000", on=date(2026, 1, 10)),),
            ),
            (),
            {"mi": current},
            date(2026, 3, 1),
        )
        self.assertEqual(result.state, "due_soon")
        self.assertEqual([part.state for part in result.parts], ["not_due", "due_soon"])
        self.assertEqual(result.parts[1].reading_on, date(2026, 3, 1))

        overdue = calculate_due_state(
            rule(
                (TimeInterval(6, "months"), UsageInterval(D("5000"), "mi")),
                start_readings=(reading("40000", on=date(2026, 1, 10)),),
            ),
            (),
            {"mi": reading("45000")},
            date(2026, 3, 1),
        )
        self.assertEqual(overdue.state, "overdue")
        self.assertEqual(overdue.parts[0].state, "not_due")
        self.assertEqual(overdue.parts[1].state, "overdue")

    def test_rolling_time_counts_from_actual_completion_date(self):
        result = calculate_due_state(
            rule((TimeInterval(6, "months"),)),
            [CompletedWork(date(2026, 8, 10), "work-1")],
            {},
            date(2026, 8, 10),
        )
        self.assertEqual(result.parts[0].due_on, date(2027, 2, 10))
        self.assertEqual(result.parts[0].state, "not_due")

    def test_first_fixed_calendar_date_is_one_interval_after_start(self):
        result = calculate_due_state(
            rule((TimeInterval(1, "months"),), fixed=True), (), {}, date(2026, 1, 10)
        )
        self.assertEqual(result.parts[0].due_on, date(2026, 2, 10))

    def test_fixed_calendar_early_work_consumes_earliest_open_occurrence(self):
        result = calculate_due_state(
            rule((TimeInterval(1, "months"),), fixed=True),
            [CompletedWork(date(2026, 1, 20), "work-1")],
            {},
            date(2026, 1, 20),
        )
        self.assertEqual(result.parts[0].due_on, date(2026, 3, 10))

    def test_fixed_calendar_work_on_start_date_does_not_consume_a_slot(self):
        result = calculate_due_state(
            rule((TimeInterval(1, "months"),), fixed=True),
            [CompletedWork(date(2026, 1, 10), "work-on-start")],
            {},
            date(2026, 1, 10),
        )
        self.assertEqual(result.parts[0].due_on, date(2026, 2, 10))

    def test_rolling_and_usage_parts_still_count_work_on_start_date(self):
        result = calculate_due_state(
            rule(
                (TimeInterval(1, "months"), UsageInterval(D("5000"), "mi")),
                start_readings=(reading("40000", on=date(2026, 1, 10)),),
            ),
            [CompletedWork(date(2026, 1, 10), "work-on-start", (reading("45000"),))],
            {"mi": reading("45000")},
            date(2026, 1, 10),
        )
        self.assertEqual(result.parts[0].due_on, date(2026, 2, 10))
        self.assertEqual(result.parts[1].counted_from_value, D("45000"))
        self.assertEqual(result.parts[1].state, "not_due")

    def test_fixed_calendar_late_work_consumes_each_occurrence_through_done_date(self):
        result = calculate_due_state(
            rule((TimeInterval(1, "months"),), fixed=True),
            [CompletedWork(date(2026, 5, 20), "work-1")],
            {},
            date(2026, 5, 20),
        )
        self.assertEqual(result.parts[0].due_on, date(2026, 6, 10))

    def test_fixed_month_end_uses_original_anchor_without_clamp_drift(self):
        result = calculate_due_state(
            rule((TimeInterval(1, "months"),), start=date(2025, 1, 31), fixed=True),
            [CompletedWork(date(2025, 2, 10), "work-1")],
            {},
            date(2025, 2, 10),
        )
        self.assertEqual(result.parts[0].due_on, date(2025, 3, 31))

    def test_fixed_month_end_february_clamps_to_last_day(self):
        non_leap = calculate_due_state(
            rule((TimeInterval(1, "months"),), start=date(2025, 1, 31), fixed=True),
            (),
            {},
            date(2025, 1, 31),
        )
        leap = calculate_due_state(
            rule((TimeInterval(1, "months"),), start=date(2024, 1, 31), fixed=True),
            (),
            {},
            date(2024, 1, 31),
        )
        self.assertEqual(non_leap.parts[0].due_on, date(2025, 2, 28))
        self.assertEqual(leap.parts[0].due_on, date(2024, 2, 29))

    def test_annual_february_29_clamps_in_non_leap_year(self):
        result = calculate_due_state(
            rule((TimeInterval(1, "years"),), start=date(2024, 2, 29)), (), {}, date(2024, 2, 29)
        )
        self.assertEqual(result.parts[0].due_on, date(2025, 2, 28))

    def test_fixed_calendar_uses_current_interval_from_original_anchor(self):
        # Passing the current version's two-month interval replays work against its schedule.
        result = calculate_due_state(
            rule((TimeInterval(2, "months"),), fixed=True),
            [CompletedWork(date(2026, 2, 10), "work-1")],
            {},
            date(2026, 2, 10),
        )
        self.assertEqual(result.parts[0].due_on, date(2026, 5, 10))

    def test_monthly_margin_fallback_uses_actual_cycle_length_rounded_down(self):
        result = calculate_due_state(
            rule((TimeInterval(1, "days"),), start=date(2026, 1, 1)),
            (),
            {},
            date(2026, 1, 1),
            agency_time_margin_days=30,
        )
        self.assertEqual(result.parts[0].warning_margin, D("0"))
        self.assertEqual(result.state, "not_due")
        due_day = calculate_due_state(
            rule((TimeInterval(1, "days"),), start=date(2026, 1, 1)),
            (),
            {},
            date(2026, 1, 2),
            agency_time_margin_days=30,
        )
        self.assertEqual(due_day.state, "due_soon")

    def test_rule_month_margin_uses_the_shortest_possible_calendar_span(self):
        valid = calculate_due_state(
            rule(
                (TimeInterval(1, "months", warning_margin_days=27),),
                start=date(2025, 1, 31),
            ),
            (),
            {},
            date(2025, 1, 31),
        )
        self.assertEqual(valid.parts[0].due_on, date(2025, 2, 28))
        self.assertEqual(valid.parts[0].warning_margin, D("27"))

        with self.assertRaisesRegex(ValueError, "rule time warning margin must be shorter"):
            calculate_due_state(
                rule(
                    (TimeInterval(1, "months", warning_margin_days=28),),
                    start=date(2025, 1, 31),
                ),
                (),
                {},
                date(2025, 1, 31),
            )

    def test_rule_year_margin_uses_the_shortest_possible_calendar_span(self):
        valid = calculate_due_state(
            rule(
                (TimeInterval(1, "years", warning_margin_days=364),),
                start=date(2025, 1, 1),
            ),
            (),
            {},
            date(2025, 1, 1),
        )
        self.assertEqual(valid.parts[0].warning_margin, D("364"))

        with self.assertRaisesRegex(ValueError, "rule time warning margin must be shorter"):
            calculate_due_state(
                rule(
                    (TimeInterval(1, "years", warning_margin_days=365),),
                    start=date(2025, 1, 1),
                ),
                (),
                {},
                date(2025, 1, 1),
            )

    def test_rule_usage_margin_must_be_shorter_than_its_interval(self):
        result = calculate_due_state(
            rule(
                (UsageInterval(D("500"), "mi", D("499")),),
                start_readings=(reading("40000"),),
            ),
            (),
            {"mi": reading("40250")},
            date(2026, 3, 1),
        )
        self.assertEqual(result.parts[0].warning_margin, D("499"))

        with self.assertRaisesRegex(ValueError, "rule usage warning margin must be shorter"):
            calculate_due_state(
                rule(
                    (UsageInterval(D("500"), "mi", D("500")),),
                    start_readings=(reading("40000"),),
                ),
                (),
                {"mi": reading("40250")},
                date(2026, 3, 1),
            )

    def test_public_rule_margin_validator_is_reusable_by_write_commands(self):
        validate_rule_warning_margin(TimeInterval(1, "months", warning_margin_days=27))
        validate_rule_warning_margin(UsageInterval(D("500"), "mi", D("499")))
        for interval in (
            TimeInterval(1, "days", warning_margin_days=1),
            TimeInterval(2, "weeks", warning_margin_days=14),
        ):
            with self.subTest(interval=interval):
                with self.assertRaisesRegex(ValueError, "rule time warning margin must be shorter"):
                    validate_rule_warning_margin(interval)
        with self.assertRaisesRegex(ValueError, "rule time warning margin must be shorter"):
            validate_rule_warning_margin(TimeInterval(1, "months", warning_margin_days=28))
        with self.assertRaisesRegex(ValueError, "rule usage warning margin must be shorter"):
            validate_rule_warning_margin(UsageInterval(D("500"), "mi", D("500")))

    def test_calendar_date_boundary_around_dst_is_caller_local_date(self):
        due_day = calculate_due_state(
            rule((TimeInterval(1, "days"),), start=date(2026, 3, 7)),
            (),
            {},
            date(2026, 3, 8),
            agency_time_margin_days=0,
        )
        following_local_day = calculate_due_state(
            rule((TimeInterval(1, "days"),), start=date(2026, 3, 7)),
            (),
            {},
            date(2026, 3, 9),
            agency_time_margin_days=0,
        )
        self.assertEqual(due_day.state, "due_soon")
        self.assertEqual(following_local_day.state, "overdue")

    def test_usage_exact_margin_is_due_soon_and_exact_threshold_is_overdue(self):
        maintenance_rule = rule(
            (UsageInterval(D("5000"), "mi"),),
            start_readings=(reading("40000", on=date(2026, 1, 10)),),
        )
        margin = calculate_due_state(
            maintenance_rule, (), {"mi": reading("44500")}, date(2026, 3, 1)
        )
        threshold = calculate_due_state(
            maintenance_rule, (), {"mi": reading("45000")}, date(2026, 3, 1)
        )
        self.assertEqual(margin.state, "due_soon")
        self.assertEqual(threshold.state, "overdue")

    def test_usage_decimal_boundaries_are_exact(self):
        result = calculate_due_state(
            rule(
                (UsageInterval(D("1.1"), "engine_hours", D("0.1")),),
                start_readings=(reading("10.0", unit="engine_hours"),),
            ),
            (),
            {"engine_hours": reading("11.0", unit="engine_hours")},
            date(2026, 3, 1),
        )
        self.assertEqual(result.state, "due_soon")
        self.assertEqual(result.parts[0].due_value, D("11.1"))

    def test_usage_margin_fallback_keeps_half_interval_exact(self):
        result = calculate_due_state(
            rule(
                (UsageInterval(D("10"), "engine_hours"),),
                start_readings=(reading("10", unit="engine_hours"),),
            ),
            (),
            {"engine_hours": reading("15", unit="engine_hours")},
            date(2026, 3, 1),
            agency_usage_margins={"engine_hours": D("25")},
        )
        self.assertEqual(result.parts[0].warning_margin, D("5"))
        self.assertEqual(result.state, "due_soon")

    def test_usage_equal_to_counted_from_is_known_with_zero_used(self):
        result = calculate_due_state(
            rule(
                (UsageInterval(D("5000"), "mi"),),
                start_readings=(reading("40000", on=date(2026, 1, 10)),),
            ),
            (),
            {"mi": reading("40000")},
            date(2026, 3, 1),
        )
        part = result.parts[0]
        self.assertEqual(part.state, "not_due")
        self.assertEqual(part.current_value - part.counted_from_value, D("0"))

    def test_missing_latest_reading_is_unknown(self):
        result = calculate_due_state(
            rule((UsageInterval(D("5000"), "mi"),)), (), {}, date(2026, 3, 1)
        )
        self.assertEqual(result.state, "unknown")
        self.assertEqual(result.parts[0].unknown_reason, "starting_reading_missing")
        self.assertTrue(result.parts[0].next_action)

    def test_missing_effective_reading_with_known_start_is_unknown(self):
        result = calculate_due_state(
            rule(
                (UsageInterval(D("5000"), "mi"),),
                start_readings=(reading("40000"),),
            ),
            (),
            {},
            date(2026, 3, 1),
        )
        self.assertEqual(result.parts[0].unknown_reason, "no_effective_reading")

    def test_completion_without_reading_makes_usage_unknown_even_if_start_had_one(self):
        result = calculate_due_state(
            rule(
                (UsageInterval(D("5000"), "mi"),),
                start_readings=(reading("40000"),),
            ),
            [CompletedWork(date(2026, 2, 10), "work-1")],
            {"mi": reading("42000")},
            date(2026, 3, 1),
        )
        self.assertEqual(result.parts[0].unknown_reason, "completion_reading_missing")

    def test_work_before_restart_point_does_not_change_counted_from_or_due_date(self):
        result = calculate_due_state(
            rule(
                (TimeInterval(6, "months"), UsageInterval(D("5000"), "mi")),
                start=date(2026, 3, 1),
                start_readings=(reading("40000", on=date(2026, 3, 1)),),
            ),
            [
                CompletedWork(
                    date(2026, 2, 1),
                    "posted-later",
                    (reading("41000", on=date(2026, 2, 1)),),
                )
            ],
            {"mi": reading("42000")},
            date(2026, 3, 1),
        )
        self.assertEqual(result.parts[0].due_on, date(2026, 9, 1))
        self.assertEqual(result.parts[1].counted_from_value, D("40000"))

    def test_same_day_work_uses_stable_key_for_latest_completion(self):
        result = calculate_due_state(
            rule((UsageInterval(D("1000"), "mi"),)),
            [
                CompletedWork(date(2026, 2, 1), "b", (reading("45000"),)),
                CompletedWork(date(2026, 2, 1), "a", (reading("43000"),)),
            ],
            {"mi": reading("45000")},
            date(2026, 3, 1),
            agency_usage_margins={"mi": D("100")},
        )
        self.assertEqual(result.parts[0].counted_from_value, D("45000"))
        self.assertEqual(result.parts[0].state, "not_due")

    def test_work_reading_is_selected_by_unit_and_mismatch_is_unknown(self):
        mismatched_start = rule(
            (UsageInterval(D("5000"), "mi"),),
            start_readings=(reading("64000", unit="km"),),
        )
        result = calculate_due_state(
            mismatched_start, (), {"mi": reading("65000")}, date(2026, 3, 1)
        )
        self.assertEqual(result.parts[0].unknown_reason, "unit_mismatch")

        no_start_reading = calculate_due_state(
            rule((UsageInterval(D("5000"), "mi"),)),
            (),
            {"km": reading("65000", unit="km")},
            date(2026, 3, 1),
        )
        self.assertEqual(no_start_reading.parts[0].unknown_reason, "unit_mismatch")

        mismatched_latest = calculate_due_state(
            rule(
                (UsageInterval(D("5000"), "mi"),),
                start_readings=(reading("40000"),),
            ),
            (),
            {"mi": reading("41000", unit="km")},
            date(2026, 3, 1),
        )
        self.assertEqual(mismatched_latest.parts[0].unknown_reason, "unit_mismatch")

    def test_lower_latest_reading_is_unknown_not_not_due(self):
        result = calculate_due_state(
            rule(
                (UsageInterval(D("5000"), "mi"),),
                start_readings=(reading("40000"),),
            ),
            (),
            {"mi": reading("39999")},
            date(2026, 3, 1),
        )
        self.assertEqual(result.parts[0].state, "unknown")
        self.assertEqual(result.parts[0].unknown_reason, "reading_below_anchor")
        self.assertEqual(result.parts[0].reading_on, date(2026, 3, 1))

    def test_correction_and_void_recompute_from_effective_history(self):
        maintenance_rule = rule(
            (TimeInterval(6, "months"),),
            start=date(2026, 1, 10),
        )
        original = CompletedWork(date(2026, 8, 10), "work-1")
        corrected = CompletedWork(date(2026, 5, 10), "work-1-correction")
        original_state = calculate_due_state(maintenance_rule, [original], {}, date(2026, 8, 10))
        corrected_state = calculate_due_state(maintenance_rule, [corrected], {}, date(2026, 8, 10))
        voided_state = calculate_due_state(maintenance_rule, [], {}, date(2026, 8, 10))
        self.assertEqual(original_state.parts[0].due_on, date(2027, 2, 10))
        self.assertEqual(corrected_state.parts[0].due_on, date(2026, 11, 10))
        self.assertEqual(voided_state.parts[0].due_on, date(2026, 7, 10))

    def test_aggregate_preserves_unknown_when_another_part_decides(self):
        result = calculate_due_state(
            rule(
                (TimeInterval(1, "days"), UsageInterval(D("5000"), "mi")),
                start=date(2026, 1, 1),
            ),
            (),
            {},
            date(2026, 1, 2),
            agency_time_margin_days=0,
        )
        self.assertEqual(result.state, "due_soon")
        self.assertEqual([part.state for part in result.parts], ["due_soon", "unknown"])

    def test_overdue_precedes_unknown_and_due_soon(self):
        result = calculate_due_state(
            rule(
                (TimeInterval(1, "days"), UsageInterval(D("5000"), "mi")),
                start=date(2026, 1, 1),
            ),
            (),
            {},
            date(2026, 1, 3),
            agency_time_margin_days=0,
        )
        self.assertEqual(result.state, "overdue")
        self.assertEqual(result.parts[1].state, "unknown")

    def test_equipment_rejects_usage_intervals(self):
        with self.assertRaisesRegex(ValueError, "time intervals only"):
            calculate_due_state(
                rule((UsageInterval(D("100"), "mi"),), subject="equipment"),
                (),
                {},
                date(2026, 3, 1),
            )

    def test_future_work_does_not_change_due_state_as_of_today(self):
        result = calculate_due_state(
            rule((TimeInterval(6, "months"),)),
            [CompletedWork(date(2026, 5, 10), "future")],
            {},
            date(2026, 3, 1),
        )
        self.assertEqual(result.parts[0].due_on, date(2026, 7, 10))

    def test_same_day_work_requires_unique_stable_keys(self):
        work = [
            CompletedWork(date(2026, 2, 1), "same"),
            CompletedWork(date(2026, 2, 1), "same"),
        ]
        with self.assertRaisesRegex(ValueError, "unique stable order keys"):
            calculate_due_state(rule((TimeInterval(6, "months"),)), work, {}, date(2026, 3, 1))

    def test_calculator_rejects_instants_instead_of_local_dates(self):
        with self.assertRaisesRegex(ValueError, "local calendar date"):
            calculate_due_state(
                rule((TimeInterval(6, "months"),)), (), {}, datetime(2026, 3, 1, 12)
            )


if __name__ == "__main__":
    unittest.main()
