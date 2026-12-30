"""AC-75, when equipment is due, as a scenario (issue #845)."""

from django.test import override_settings

from cya.accounts.fields import new_id
from cya.checks.models import CheckRecord
from cya.equipment_maintenance import checklist_commands, schedules
from cya.equipment_maintenance.models import EquipmentChecklistDraft
from cya.maintenance.tests.equipment_scenarios.base import (
    EquipmentScenario,
    condition,
    measurement,
)
from cya.obligations import asset_due
from cya.routing import schema

DAY = 86_400
CHICAGO = "America/Chicago"
FIVE = [condition(name) for name in ("Case", "Screen", "Cable", "Battery", "Strap")]
MONTHLY = {"repeat": "months", "every": 1, "window_seconds": 3 * DAY, "grace_seconds": 3 * DAY}


class ScheduleScenario(EquipmentScenario):
    def one_item(self, tag, clock=None, **plan):
        """The pin of an asset with one item, and with a schedule set at ``clock``."""
        asset_id = self.new_asset(tag, tag.title())
        pin = self.publish_items(asset_id, [condition("Case")])["Case"]
        if clock:
            self.plan(asset_id, clock, **plan)
        return pin

    def boat(self, name):
        return self.one_item(
            f"BOAT-{name}", "2030-03-01 00:00", first="2030-04-01", due="08:00", **MONTHLY
        )

    # Setup ----------------------------------------------------------------------------------------

    def daily_monitor_schedule(self):
        self.monitor_item = self.one_item("MONITOR-3", "2030-02-01 00:00")
        self.check_at("2030-02-01 07:00", self.monitor_item)

    def monthly_asset_schedules(self):
        self.boats = {name: self.boat(name) for name in ("early", "late", "never")}
        self.month_end = self.one_item(
            "PUMP-31", "2030-01-15 00:00", first="2030-01-31", repeat="months", every=1
        )

    def asset_without_schedule(self):
        self.unscheduled = self.one_item("LIFT-1")

    # Actions --------------------------------------------------------------------------------------

    def check_monitor_around_window(self):
        pin = self.monitor_item
        due = "2030-02-0{} 07:00".format
        self.too_early = self.check_at("2030-02-02 05:59", pin)
        self.around = [self.words("2030-02-02 06:00", pin, due(2))]
        self.on_time = self.check_at("2030-02-02 06:30", pin)
        self.around += [
            self.words("2030-02-02 06:31", pin, due(2)),
            self.words("2030-02-03 08:01", pin, due(3)),
        ]
        self.late = self.check_at("2030-02-03 14:00", pin)
        self.late_state = self.owed_at("2030-02-03 14:01", pin, due(3))
        self.around += [
            self.words("2030-02-05 05:59", pin, due(4)),
            self.words("2030-02-05 06:00", pin, due(4)),
        ]

    def check_boat_around_monthly_due_date(self):
        due = "2030-04-01 08:00"
        early, late, never = self.boats.values()
        for pin in (early, late, never):  # as the hourly job creates it
            self.owed_at("2030-03-29 08:00", pin, due)
        self.check_at("2030-03-29 09:00", early)
        self.check_at("2030-04-20 12:00", late)
        self.boat_states = {
            "early": self.owed_at("2030-04-01 09:00", early, due),
            "late": self.owed_at("2030-04-20 12:01", late, due),
            "before": self.owed_at("2030-04-28 07:59", never, due),
            "after": self.owed_at("2030-04-28 08:00", never, due),
        }

    def list_month_end_due_dates(self):
        opened = self.end_plan(self.month_end["asset_id"])["checklist_id"]
        rows = schedules.revisions(self.org.pk, opened)
        found = schedules.next_due_times(rows, self.moment("2030-02-01 00:00"), 2)
        self.month_ends = [due.due_at for due in found]

    def check_unscheduled_asset(self):
        made = [
            self.check_at(clock, self.unscheduled)
            for clock in ("2030-02-04 03:00", "2030-02-07 22:00")
        ]
        self.unscheduled_checks = {row["check_id"] for row in made}
        self.unscheduled_links = {row["obligation_id"] for row in made}

    def session(self, clock, actor, asset_id):
        with self.clock(clock):
            return self.open(actor, asset_id)["session_id"]

    def done_in(self, clock, session_id, pins):
        """The names of the items that the session shows as done."""
        found = asset_due.session_items(self.org.pk, session_id, self.moment(clock))
        return {name for name, pin in pins.items() if found[pin["asset_item_id"]].done}

    def end_session_with_item_unchecked(self):
        asset_id = self.new_asset("BAG-1", "Oxygen bag")
        self.bag = self.publish_items(asset_id, FIVE)
        self.plan(asset_id, "2030-02-01 00:00")
        session_id = self.session("2030-02-01 07:00", self.crew, asset_id)
        for name in ("Case", "Screen", "Cable", "Battery"):
            self.check_at("2030-02-01 07:05", self.bag[name], session_id=session_id)
        with self.clock("2030-02-01 07:10"):
            self.close(session_id)

    def save_overlapping_schedule(self):
        pin = self.unscheduled
        self.overlapping = self.refusal(
            lambda: self.plan(
                pin["asset_id"],
                "2030-02-10 00:00",
                window_seconds=13 * 3600,
                grace_seconds=13 * 3600,
            )
        )

    def previewed(self, command, **values):
        """What the page shows that the change does to what is open; then the change itself."""
        context = self.context(self.admin)
        effect = command(**values, preview=True, user=self.admin, **context)
        command(**values, effect=effect.digest, user=self.admin, **context)
        return {outcome.kind for outcome in effect.outcomes if outcome.changed}

    def end_schedule_and_remove_item(self):
        self.ended = {}
        for change in ("schedule", "item"):
            for state, clock in (("overdue", "2030-02-02 12:00"), ("open", "2030-02-02 06:30")):
                asset_id = self.new_asset(f"{change}-{state}", "Synthetic")
                pin = self.publish_items(asset_id, FIVE)["Strap"]
                self.plan(asset_id, "2030-02-02 00:00")
                was = self.words(clock, pin, "2030-02-02 07:00")
                with self.clock(clock):
                    if change == "schedule":
                        said = self.previewed(
                            schedules.end_check_schedule, **self.end_plan(asset_id)
                        )
                    else:
                        self.save_items(asset_id, FIVE[:4])
                        draft = EquipmentChecklistDraft.objects.get(asset_id=asset_id)
                        said = self.previewed(
                            checklist_commands.publish_checklist_draft,
                            asset_id=asset_id,
                            expected_draft_id=str(draft.pk),
                            expected_revision=draft.revision,
                        )
                self.ended[change, state] = (
                    was,
                    said,
                    self.words("2030-02-02 13:00", pin, "2030-02-02 07:00"),
                    self.words("2030-02-04 07:00", pin, "2030-02-04 07:00"),
                )

    def start_schedule_and_change_time_zone(self):
        self.zoned = self.one_item("PUMP-7", "2030-02-10 12:00", first="2030-02-01")
        self.before_start = [
            self.words("2030-02-10 12:01", self.zoned, f"2030-02-{day:02} 07:00")
            for day in (1, 9, 10)
        ]
        changed_at = self.moment("2030-07-01 12:00")
        with override_settings(CYA_DATABASE_ROLE="schema_owner"), self.clock("2030-07-01 12:00"):
            spec = schema.zone_change_hook("ZoneChange")(
                new_id(), self.zone, CHICAGO, changed_at, "The station moved."
            )
            schema.zone_change_hook("apply_zone_change")(str(self.org.pk), spec)
        self.zone = CHICAGO  # Of every moment from here, also of the next steps.

    def move_due_time_after_early_check(self):
        self.moved = pin = self.boat("moved")
        self.check_at("2030-03-29 09:00", pin)
        self.plan(
            pin["asset_id"],
            "2030-03-30 12:00",
            revision=1,
            first="2030-04-01",
            due="10:00",
            **MONTHLY,
        )

    def continue_and_repeat_in_new_sessions(self):
        asset_id = self.new_asset("BAG-2", "Second oxygen bag")
        self.second = self.publish_items(asset_id, FIVE)
        self.plan(asset_id, "2030-03-04 00:00")
        names = list(self.second)

        def check(clock, actor, session_id, names):
            return [
                self.check_at(clock, self.second[name], actor=actor, session_id=session_id)
                for name in names
            ]

        first = self.session("2030-03-04 06:10", self.crew, asset_id)
        check("2030-03-04 06:12", self.crew, first, names[:3])
        with self.clock("2030-03-04 06:15"):
            self.close(first)
        second = self.session("2030-03-04 06:40", self.partner, asset_id)
        self.shown = [self.done_in("2030-03-04 06:40", second, self.second)]
        check("2030-03-04 06:45", self.partner, second, names[3:])
        self.shown.append(self.done_in("2030-03-04 06:45", second, self.second))
        with self.clock("2030-03-04 06:50"):
            self.close(second, self.partner)
        third = self.session("2030-03-04 12:00", self.crew, asset_id)
        self.shown.append(self.done_in("2030-03-04 12:00", third, self.second))
        self.extra = check("2030-03-04 12:05", self.crew, third, names)

    def publish_version_inside_window(self):
        asset_id = self.new_asset("PUMP-9", "Suction pump")
        self.old_pins = self.publish_items(
            asset_id, [measurement("Vacuum", "mmHg", minimum="300"), condition("Hose")]
        )
        self.plan(asset_id, "2030-03-04 00:00")
        before = self.session("2030-03-04 06:10", self.crew, asset_id)
        with self.clock("2030-03-04 06:30"):
            self.newer_pins = self.publish_items(
                asset_id, [measurement("Vacuum", "mmHg", minimum="350"), condition("Strap")]
            )
        read = {"outcome": None, "measurement": {"value": "320", "unit": "mmHg"}}
        old = self.check_at("2030-03-04 06:40", self.old_pins["Vacuum"], session_id=before, **read)
        with self.clock("2030-03-04 06:41"):
            self.close(before)
        new = self.check_at(
            "2030-03-04 06:45",
            self.newer_pins["Vacuum"],
            actor=self.partner,
            session_id=self.session("2030-03-04 06:42", self.partner, asset_id),
            deficiency=self.new_problem(),
            **read,
        )
        self.judged = [self.outcome_of(row) for row in (old, new)]

    # Asserts --------------------------------------------------------------------------------------

    @staticmethod
    def outcome_of(row):
        return CheckRecord.all_subjects.get(pk=row["check_id"]).outcome

    def check_before_window_satisfies_nothing(self):
        self.assertEqual(self.outcome_of(self.too_early), "PASSED")
        self.assertIsNone(self.too_early["obligation_id"])
        self.assertEqual(self.around[:2], ["CURRENT", "SATISFIED"])
        self.assertIsNotNone(self.on_time["obligation_id"])

    def late_until_next_window_then_missed(self):
        self.assertEqual(self.around[2:], ["OVERDUE", "OVERDUE", "MISSED"])
        self.assertIsNotNone(self.late["obligation_id"])
        self.assertEqual(str(self.late_state.state), "SATISFIED")
        self.assertEqual(self.late_state.late_seconds, 6 * 3600)  # After the grace, at 08:00.
        found = self.boat_states
        self.assertEqual(
            {name: str(each.state) for name, each in found.items()},
            {"early": "SATISFIED", "late": "SATISFIED", "before": "OVERDUE", "after": "MISSED"},
        )
        self.assertEqual(found["early"].late_seconds, 0)
        self.assertGreater(found["late"].late_seconds, 0)

    def month_ends_follow_first_date(self):
        self.assertEqual(
            [due.strftime("%m-%d %H:%M") for due in self.month_ends],
            ["02-28 07:00", "03-31 07:00"],
        )

    def unscheduled_asset_never_overdue(self):
        self.assertEqual(self.unscheduled_links, {None})
        kept = CheckRecord.all_subjects.filter(asset_id=self.unscheduled["asset_id"])
        self.assertEqual({str(row.pk) for row in kept}, self.unscheduled_checks)
        state = self.asset_state("2030-06-01 12:00", self.unscheduled["asset_id"])
        self.assertEqual((state.due, state.next_due_at, state.has_schedule), ((), None, False))

    def item_checks_not_session_satisfy(self):
        self.zone = "UTC"  # This happened before the station moved.
        state = self.asset_state("2030-02-01 09:00", self.bag["Case"]["asset_id"])
        self.assertIsNone(state.last_checked_at)
        self.assertEqual([(due.left, due.state) for due in state.due], [(1, "overdue")])
        owed = [
            self.words("2030-02-01 09:00", pin, "2030-02-01 07:00") for pin in self.bag.values()
        ]
        self.assertEqual(owed, ["SATISFIED"] * 4 + ["OVERDUE"])
        self.zone = CHICAGO

    def overlapping_windows_refused(self):
        self.assertEqual(self.overlapping, "SCHEDULE_OVERLAP")

    def ended_schedule_leaves_missed_or_superseded(self):
        for change in ("schedule", "item"):
            with self.subTest(change=change):
                self.assertEqual(
                    self.ended[change, "overdue"], ("OVERDUE", {"MISSED"}, "MISSED", None)
                )
                self.assertEqual(self.ended[change, "open"], ("CURRENT", {"DROPPED"}, None, None))

    def nothing_owed_for_earlier_times(self):
        self.assertEqual(self.before_start, [None, None, None])

    def local_due_time_kept(self):
        for zone, day in (("UTC", "2030-06-13"), (CHICAGO, "2030-07-13"), (CHICAGO, "2030-12-13")):
            with self.subTest(zone=zone, day=day):
                self.zone = zone
                self.assertEqual(self.words(f"{day} 07:30", self.zoned, f"{day} 07:00"), "DUE")

    def early_check_counts_after_schedule_change(self):
        asset_id = self.moved["asset_id"]
        for clock in ("2030-03-30 12:01", "2030-04-01 12:00", "2030-04-28 09:59"):
            with self.subTest(clock=clock):
                self.assertEqual(self.asset_state(clock, asset_id).due, ())
        [due] = self.asset_state("2030-04-28 10:00", asset_id).due
        self.assertEqual(due.due_at, self.moment("2030-05-01 10:00"))

    def satisfied_items_done_in_next_session(self):
        names = list(self.second)
        self.assertEqual(self.shown, [set(names[:3]), set(names), set()])
        self.assertEqual({row["obligation_id"] for row in self.extra}, {None})

    def open_window_keeps_its_items(self):
        """The added item is owed from the next day; the one that stayed kept its due time."""
        added, kept = self.newer_pins["Strap"], self.newer_pins["Vacuum"]
        self.assertIsNone(self.words("2030-03-04 07:30", added, "2030-03-04 07:00"))
        self.assertEqual(self.words("2030-03-05 07:30", added, "2030-03-05 07:00"), "DUE")
        self.assertEqual(self.words("2030-03-04 07:30", kept, "2030-03-04 07:00"), "SATISFIED")

    def removed_item_not_owed(self):
        gone = self.old_pins["Hose"]
        for clock, due in (
            ("2030-03-04 06:31", "2030-03-04 07:00"),
            ("2030-03-05 07:30", "2030-03-05 07:00"),
        ):
            with self.subTest(clock=clock):
                self.assertIsNone(self.words(clock, gone, due))

    def result_judged_by_session_version(self):
        self.assertEqual(self.judged, ["PASSED", "FAILED"])
