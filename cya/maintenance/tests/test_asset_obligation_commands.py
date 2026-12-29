"""What an asset's schedule owes, as the job and the commands create it (SPEC EQC-9, issue #838)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from datetime import UTC, datetime, time, timedelta
from functools import partial
from io import StringIO
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.management import call_command
from django.test import override_settings

from cya.accounts.fields import new_id
from cya.checks import asset_links
from cya.checks.conflicts import CheckConflict
from cya.checks.models import CheckObligationLink, CheckRecord
from cya.conditions import asset_uti, uti
from cya.conditions.models import ObligationDetermination
from cya.conditions.uti import UnableCompletionError
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.deficiencies import suspension
from cya.deficiencies.models import Deficiency
from cya.equipment_maintenance import check_templates, checklist_commands, schedules
from cya.equipment_maintenance.models import EquipmentCheckSchedule
from cya.maintenance import assets
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.models import MaintenanceRule
from cya.maintenance.tests.test_asset_check_commands import AssetCheckCommandCase
from cya.maintenance.tests.test_asset_problem_database import MODULES
from cya.obligations import asset_due, asset_obligations, module_breaks
from cya.obligations.models import Obligation, ObligationSelection
from cya.routing import schema
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_CHECKS, test_agency_modules
from cya.testing.agency_case import other_agency
from cya.testing.equipment_checks import confirm, open_equipment_checks

ZONE, CHICAGO = "UTC", "America/Chicago"


class AssetOwedCase(AssetCheckCommandCase):
    """The monitor is checked every day at 07:00 UTC, an hour each side. Day 0 is tomorrow."""

    def setUp(self):
        super().setUp()
        type(self.org).objects.filter(pk=self.org.pk).update(station_zone=ZONE)
        self.first_day = (datetime.now(UTC) + timedelta(days=1)).date()
        self.checklist_id = str(self.subject(self.monitor)["equipment_checklist_id"])

    def when(self, day, hour=0, minute=0):
        return datetime.combine(self.first_day, time(hour, minute), UTC) + timedelta(days=day)

    def at(self, day, hour=0, minute=0):
        return patch("django.utils.timezone.now", return_value=self.when(day, hour, minute))

    def set_schedule(self, *when, revision=0, **values):
        with self.at(*when):
            confirm(
                schedules.set_check_schedule,
                user=self.admin,
                **{
                    "asset_id": self.asset_id,
                    "checklist_id": self.checklist_id,
                    "expected_revision": revision,
                    "repeat": "daily",
                    "first_date": self.first_day,
                    "due_time": time(7),
                    "window_seconds": 3600,
                    "grace_seconds": 3600,
                    **values,
                },
                **admin_pages.context_ids(self.admin),
            )

    def reconcile(self, *when, **options):
        with self.at(*when):
            return asset_obligations.reconcile_asset(self.org.pk, self.asset_id, **options)

    def broken(self, *moments):
        """The agency did not have the module from the 1st moment to the 2nd, 3rd to 4th, ..."""
        found = [self.when(*moment) for moment in moments]
        return patch.object(
            module_breaks,
            "current_breaks",
            return_value=tuple(zip(found[::2], found[1::2], strict=True)),
        )

    def effective(self, pin=None):
        """[(day, hour, minute) due] of what the item owes now, in order."""
        pin = pin or self.power
        tails = {}
        for row in ObligationSelection.all_subjects.filter(
            asset_item_id=pin["asset_item_id"]
        ).order_by("sequence"):
            tails[row.due_at] = row.selected_obligation_id
        return [
            ((due - self.when(0)).days, due.hour, due.minute)
            for due, chosen in sorted(tails.items())
            if chosen
        ]

    def row(self, *due, pin=None):
        tail = (
            ObligationSelection.all_subjects.filter(
                asset_item_id=(pin or self.power)["asset_item_id"], due_at=self.when(*due)
            )
            .order_by("-sequence")
            .first()
        )
        return tail and tail.selected_obligation


class ReconcileTests(AssetOwedCase):
    def test_setting_a_schedule_creates_what_opens_within_two_days(self):
        self.set_schedule(0)
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 7, 0)])
        self.assertEqual(self.effective(self.leads), [(0, 7, 0), (1, 7, 0)])
        row = self.row(1, 7)
        self.assertEqual(
            (row.early_at, row.grace_at, row.next_opens_at),
            (self.when(1, 6), self.when(1, 8), self.when(2, 6)),
        )
        self.assertEqual(str(row.asset_item_version_id), self.power["asset_item_version_id"])

    def test_a_template_creates_for_every_asset_what_opens_before_the_next_run(self):
        ids = partial(admin_pages.context_ids, self.admin)
        pumps = [
            assets.create_equipment_asset(
                values={"asset_tag": tag, "name": "Suction pump"}, **ids()
            ).body["asset_id"]
            for tag in ("PUMP-8", "PUMP-9")
        ]
        with self.at(0, 5):
            template = check_templates.save_template(
                user=self.admin,
                name="Pump",
                items=[{"name": "Case", "kind": "condition"}],
                schedule={
                    "repeat": "daily",
                    "every": None,
                    "weekdays": [],
                    "due_time": time(7),
                    "window_seconds": 3600,
                    "grace_seconds": 3600,
                },
                **ids(),
            ).body
            check_templates.apply_template(
                user=self.admin,
                template_id=template["template_id"],
                expected_revision=1,
                asset_ids=pumps,
                skipped={},
                first_date=self.first_day,
                **ids(),
            )

        def due(pump):
            rows = Obligation.all_subjects.filter(asset_id=pump).order_by("due_at")
            return [row.due_at for row in rows]

        for pump in pumps:
            self.assertEqual(due(pump), [self.when(0, 7)])
        # The hourly job adds what opens later, up to 48 hours ahead.
        with self.at(0, 6):
            asset_obligations.run_asset_generation(self.org.pk)
        for pump in pumps:
            self.assertEqual(due(pump), [self.when(day, 7) for day in range(3)])

    def test_a_run_with_nothing_to_do_writes_nothing(self):
        self.set_schedule(0)
        before = CommandReceipt.objects.count()
        self.assertEqual(self.reconcile(0, 1).status, "UNCHANGED")
        self.assertEqual(CommandReceipt.objects.count(), before)
        self.assertEqual(self.reconcile(0, 6, dry_run=True).status, "WOULD_APPLY")
        self.assertEqual(CommandReceipt.objects.count(), before)
        self.assertEqual(self.reconcile(0, 6).status, "APPLIED")
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 7, 0), (2, 7, 0)])

    def test_a_long_window_is_created_before_it_opens(self):
        """The horizon counts to the opening, so a window of days is no special case."""
        day = 86_400
        self.set_schedule(
            0,
            repeat="days",
            every=20,
            first_date=self.first_day + timedelta(days=10),
            window_seconds=7 * day,
        )
        self.assertEqual(self.effective(), [])
        self.reconcile(1, 6)
        self.assertEqual(self.effective(), [])
        self.reconcile(1, 7)
        self.assertEqual(self.effective(), [(10, 7, 0)])

    def test_a_late_job_repairs_what_it_missed(self):
        self.set_schedule(0)
        self.reconcile(4, 12)
        self.assertEqual(self.effective(), [(day, 7, 0) for day in range(7)])

    def test_a_new_version_replaces_only_what_has_not_opened(self):
        self.set_schedule(0)
        opened = self.row(0, 7).pk
        with self.at(0, 6, 30):
            newer = self.edited(*self.monitor)
        self.assertEqual(self.row(0, 7).pk, opened)
        self.assertEqual(
            str(self.row(1, 7).asset_item_version_id), newer[0]["asset_item_version_id"]
        )
        self.assertEqual(Obligation.all_subjects.filter(due_at=self.when(1, 7)).count(), 4)

    def test_another_schedule_retires_what_has_not_opened(self):
        self.set_schedule(0)
        self.set_schedule(0, 6, 30, revision=1, due_time=time(9))
        self.assertEqual(self.effective(), [(0, 7, 0), (0, 9, 0), (1, 9, 0)])
        self.assertIsNone(self.row(1, 7))

    def test_a_schedule_that_returns_uses_the_row_it_had(self):
        """A due time that is owed again under the same version and revision has one row."""
        self.set_schedule(0)
        first = self.row(1, 7).pk
        hook = asset_obligations.registered_hooks("ASSET_PROBLEMS")
        with patch.object(
            asset_obligations,
            "registered_hooks",
            return_value={**hook, "owed": lambda *_args, **_options: []},
        ):
            self.reconcile(0, 1)
        self.assertEqual(self.effective(), [])
        self.reconcile(0, 2)
        self.assertEqual(self.row(1, 7).pk, first)
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 7, 0)])

    def test_the_end_of_the_checklist_retires_what_has_not_opened(self):
        self.set_schedule(0)
        with self.at(0, 6, 30):
            self.end_checklist()
        self.assertEqual(self.effective(), [(0, 7, 0)])

    def test_the_first_window_opens_with_the_schedule(self):
        self.set_schedule(0, 6, 30)
        self.assertEqual(self.row(0, 7).early_at, self.when(0, 6, 30))

    def test_a_check_first_creates_what_it_is_made_for(self):
        self.set_schedule(0)
        with self.at(3, 7):
            self.passes()
        self.assertIn((3, 7, 0), self.effective())

    def test_nothing_is_created_while_equipment_checks_are_closed(self):
        with patch("cya.maintenance.check_gate._OPEN", False):
            asset_obligations.keep_up_to_date(str(self.org.pk), self.asset_id)
            call_command(
                "generate_obligations", "--organization", str(self.org.pk), stdout=StringIO()
            )
        self.assertFalse(Obligation.all_subjects.exists())


class ZoneChangeTests(AssetOwedCase):
    """EQC-8, TIME-5: the schedule keeps its local time, so its due times move (issue #839)."""

    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(CYA_DATABASE_ROLE="schema_owner"))
        self.set_schedule(0)

    def move(self, *when):
        with self.at(*when):
            spec = schema.zone_change_hook("ZoneChange")(
                new_id(), ZONE, CHICAGO, self.when(*when), "The station moved."
            )
            schema.zone_change_hook("apply_zone_change")(str(self.org.pk), spec)

    def in_chicago(self, day):
        """07:00 of that day in Chicago, as effective() names it."""
        local = datetime.combine(
            self.first_day + timedelta(days=day), time(7), ZoneInfo(CHICAGO)
        ).astimezone(UTC)
        return (day, local.hour, local.minute)

    def test_what_has_not_opened_moves_to_the_new_local_time(self):
        self.move(0, 15)
        self.reconcile(0, 15)
        self.assertEqual(self.effective(), [(0, 7, 0), self.in_chicago(1), self.in_chicago(2)])
        schedule_id = self.row(*self.in_chicago(1)).check_schedule_id
        self.assertEqual(EquipmentCheckSchedule.objects.get(pk=schedule_id).zone, CHICAGO)
        self.assertEqual(self.reconcile(0, 15).status, "UNCHANGED")

    def test_one_that_is_open_stays_as_it_was(self):
        self.reconcile(1, 6, 30)
        self.move(1, 6, 30)
        self.reconcile(1, 6, 30)
        self.assertIn((1, 7, 0), self.effective())
        self.assertNotIn((2, 7, 0), self.effective())


class ModuleBreakTests(AssetOwedCase):
    """EQC-17: obligations start again with the first due time after the return."""

    def test_a_window_that_opened_in_the_break_is_owed_when_it_is_due_after_it(self):
        self.set_schedule(0, window_seconds=4 * 3600)
        with self.broken((-1, 0), (1, 5)):
            self.reconcile(1, 5)
        self.assertIn((1, 7, 0), self.effective())

    def test_one_not_created_before_the_break_opens_with_the_return(self):
        with self.broken((-1, 0), (2, 6, 30)):
            self.set_schedule(-1, 12)
            self.reconcile(2, 6, 30)
        self.assertEqual(self.row(2, 7).early_at, self.when(2, 6, 30))
        self.assertIsNone(self.row(1, 7))

    def test_one_that_opened_and_was_due_in_the_break_is_not_owed(self):
        self.set_schedule(0)
        with self.broken((0, 1), (1, 12)):
            self.reconcile(1, 12)
        self.assertEqual(self.effective(), [(2, 7, 0), (3, 7, 0)])

    def test_a_window_that_opened_in_the_break_takes_the_version_of_the_return(self):
        """It was created before the break, and a version set earlier took effect during it."""
        self.set_schedule(0, window_seconds=4 * 3600)
        old = self.row(1, 7)
        # The version takes effect at 04:00, after the window opened at 03:00.
        later = partial(checklist_commands.publish_checklist_draft, effective_at=self.when(1, 4))
        with self.at(0, 1), patch.object(checklist_commands, "publish_checklist_draft", later):
            newer = self.edited(*self.monitor)
        self.assertEqual(self.row(1, 7).pk, old.pk)
        with self.broken((0, 12), (1, 5)):
            self.reconcile(1, 5)
            row = self.row(1, 7)
            self.assertNotEqual(row.pk, old.pk)
            self.assertEqual(
                (str(row.asset_item_version_id), row.early_at),
                (newer[0]["asset_item_version_id"], self.when(1, 5)),
            )
            self.assertEqual(self.reconcile(1, 5).status, "UNCHANGED")
            # A later run leaves it alone once someone has checked it.
            with self.at(1, 6):
                self.passes(newer[0])
            self.assertEqual(self.reconcile(1, 6, 30).status, "UNCHANGED")

    def test_a_break_longer_ago_than_the_lookback_is_still_settled(self):
        self.set_schedule(0)
        with self.broken((0, 1), (1, 12)):
            self.reconcile(9, 12)
        self.assertNotIn((0, 7, 0), self.effective())
        self.assertNotIn((1, 7, 0), self.effective())
        self.assertIn((9, 7, 0), self.effective())

    def test_two_breaks_with_no_run_between_them_are_both_settled(self):
        self.set_schedule(0)
        with self.broken((0, 1), (0, 12), (0, 18), (1, 12)):
            # Neither break is owed, before and after the run that settles them.
            for _ in range(2):
                due = asset_due.due_times(
                    self.org.pk,
                    self.asset_id,
                    self.when(5, 12),
                    since=self.when(0),
                    until=self.when(1, 12),
                )
                self.assertEqual(due, [])
                self.reconcile(5, 12)
        self.assertNotIn((0, 7, 0), self.effective())
        self.assertNotIn((1, 7, 0), self.effective())
        self.assertIn((5, 7, 0), self.effective())

    def test_what_is_due_between_two_breaks_stays_owed(self):
        self.set_schedule(0, window_seconds=4 * 3600)
        with self.broken((0, 1), (0, 5), (0, 8), (0, 12)):
            self.reconcile(0, 12)
            self.assertIn((0, 7, 0), self.effective())
            opened = asset_due.due_times(self.org.pk, self.asset_id, self.when(0, 12))[0]
            self.assertEqual(opened.due_at, self.when(0, 7))
            state = opened.states[self.power["asset_item_id"]]
            self.assertEqual(state.obligation.early_at, self.when(0, 5))

    def never_run(self):
        """The first run is still to come: setting the schedule created nothing."""
        return patch.object(checklist_commands, "asset_schedule_changed")

    def test_a_missed_run_between_two_breaks_loses_nothing(self):
        with self.never_run():
            self.set_schedule(0)
        with self.broken((0, 1), (0, 5), (0, 8), (0, 12)):
            self.reconcile(0, 12)
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 7, 0), (2, 7, 0)])
        self.assertEqual(self.row(0, 7).early_at, self.when(0, 6))

    def test_a_break_longer_than_the_lookback_hides_nothing_that_is_still_owed(self):
        with self.never_run():
            self.set_schedule(0, repeat="days", every=10)
        # The run looks 7 days back.
        with self.broken((0, 8), (9, 8)):
            self.reconcile(9, 9)
        self.assertEqual(self.effective(), [(0, 7, 0), (10, 7, 0)])

    def test_a_check_never_counts_for_a_due_time_in_the_break(self):
        """The run before the check failed, so the due time is still stored as owed."""
        self.set_schedule(0)
        with self.broken((0, 1), (0, 12)):
            with (
                self.at(0, 12, 30),
                patch.object(asset_obligations, "reconcile_asset", side_effect=RuntimeError),
                self.assertLogs(asset_obligations.logger, "ERROR"),
            ):
                self.assertIsNone(self.passes(self.power)["obligation_id"])
            self.assertIn((0, 7, 0), self.effective())
            self.reconcile(0, 13)
        self.assertNotIn((0, 7, 0), self.effective())

    def test_one_that_opened_before_the_break_is_still_owed(self):
        self.set_schedule(0)
        with self.broken((0, 6, 30), (0, 12)):
            self.reconcile(0, 12)
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 7, 0), (2, 7, 0)])


class JobTests(AssetOwedCase):
    def run_job(self, *when, options=()):
        out = StringIO()
        with self.at(*when):
            call_command(
                "generate_obligations", "--organization", str(self.org.pk), *options, stdout=out
            )
        return out.getvalue()

    def test_the_job_serves_assets_and_is_idempotent(self):
        self.set_schedule(0)
        self.assertIn("2 selected", self.run_job(0, 6))
        self.assertEqual(self.effective(), [(0, 7, 0), (1, 7, 0), (2, 7, 0)])
        self.assertIn("Wrote: 0 selected", self.run_job(0, 6))
        self.assertIn(
            "Wrote: 0 selected", self.run_job(1, 6, options=("--vehicle", str(self.vehicles[0].pk)))
        )
        self.assertIn("Would write: 2 selected", self.run_job(1, 6, options=("--dry-run",)))

    def test_one_asset_that_fails_does_not_stop_the_others(self):
        self.set_schedule(0)
        real = asset_obligations.build_asset_plan

        def fails(organization_id, asset_id, *args, **options):
            if asset_id == "broken":
                raise RuntimeError("Synthetic")
            return real(organization_id, asset_id, *args, **options)

        hooks = asset_obligations.registered_hooks("ASSET_PROBLEMS")
        both = {**hooks, "scheduled": lambda _org: {"broken", self.asset_id}}
        with (
            self.at(0, 6),
            patch.object(asset_obligations, "registered_hooks", return_value=both),
            patch.object(asset_obligations, "build_asset_plan", side_effect=fails),
        ):
            summary = asset_obligations.run_asset_generation(str(self.org.pk))
        self.assertEqual((len(summary.failures), summary.total("selected")), (1, 2))


class DueCase(AssetOwedCase):
    """Two items, the power check and the leads, owe a check at 07:00 every day from day 0."""

    def setUp(self):
        super().setUp()
        self.set_schedule(0)

    def check(self, *when, pin=None, actor=None, outcome="PASSED", **values):
        if outcome != "PASSED":
            values = {"deficiency": self.new_problem(), "explanation": "Synthetic", **values}
        with self.at(*when):
            return self.record(pin, actor, outcome=outcome, **values)

    def check_after_a_failed_run(self, *when, **values):
        """The asset is not brought up to date before this check, so it finds no obligation."""
        with (
            patch.object(asset_obligations, "reconcile_asset", side_effect=RuntimeError),
            self.assertLogs(asset_obligations.logger, "ERROR"),
        ):
            made = self.check(*when, **values)
        self.assertIsNone(made["obligation_id"])
        return made

    def due(self, day, *when):
        """The due time of that day as it was at that moment."""
        [found] = asset_due.due_times(
            self.org.pk,
            self.asset_id,
            self.when(*when),
            since=self.when(day, 7),
            until=self.when(day, 7),
        ) or [None]
        return found

    def state(self, day, *when, pin=None):
        found = self.due(day, *when)
        state = found and found.states.get((pin or self.power)["asset_item_id"])
        return state and str(state.state)

    def linked(self, check_id):
        return asset_links.linked_obligation(str(self.org.pk), check_id)


class StateTests(DueCase):
    def test_an_unmet_check_becomes_due_overdue_and_missed(self):
        self.reconcile(0, 6)
        for when, state in (
            ((0, 5, 59), "UPCOMING"),
            ((0, 6), "CURRENT"),
            ((0, 7), "DUE"),
            ((0, 8), "DUE"),
            ((0, 8, 1), "OVERDUE"),
            ((1, 5, 59), "OVERDUE"),
            ((1, 6), "MISSED"),
            ((5, 0), "MISSED"),
        ):
            with self.subTest(when=when):
                self.assertEqual(self.state(0, *when), state)

    def test_a_check_counts_for_the_window_that_is_open(self):
        for when, day, late in (
            ((0, 5, 59), None, None),
            ((0, 6), 0, 0),
            ((1, 8), 1, 0),
            ((2, 9), 2, 3600),
            ((4, 5, 59), 3, 21 * 3600 + 3540),
            ((5, 6), 5, 0),
        ):
            with self.subTest(when=when):
                answer = self.check(*when)
                self.assertEqual(self.linked(answer["check_id"]), answer["obligation_id"])
                if day is None:
                    self.assertIsNone(answer["obligation_id"])
                    continue
                self.assertEqual(answer["obligation_id"], str(self.row(day, 7).pk))
                state = self.due(day, *when).states[self.power["asset_item_id"]]
                self.assertEqual((str(state.state), state.late_seconds), ("SATISFIED", late))
                self.assertIn(self.leads["asset_item_id"], self.due(day, *when).left)
        self.assertEqual(self.state(4, 5, 6), "MISSED")

    def test_a_failed_check_satisfies_and_a_second_one_stands_alone(self):
        self.assertIsNotNone(self.check(0, 6, outcome="FAILED")["obligation_id"])
        self.assertIsNone(self.check(0, 7)["obligation_id"])
        self.assertEqual(self.state(0, 0, 7), "SATISFIED")

    def test_unable_to_inspect_leaves_it_to_do(self):
        first = self.check(0, 6, outcome="UNABLE_TO_INSPECT")
        self.assertEqual(self.state(0, 0, 6, 30), "CURRENT")
        second = self.check(0, 7)
        self.assertEqual(second["obligation_id"], first["obligation_id"])
        self.assertEqual(self.state(0, 0, 7), "SATISFIED")

    def test_a_correction_keeps_the_time_and_the_due_time_of_the_first_check(self):
        first = self.check(0, 7, outcome="FAILED")
        with self.at(2, 7):
            tip = self.correct_check(first["check_id"], outcome="PASSED", explanation="Synthetic")
        self.assertEqual(self.linked(tip["check_id"]), first["obligation_id"])
        state = self.due(0, 2, 8).states[self.power["asset_item_id"]]
        self.assertEqual(
            (str(state.state), state.outcome, state.late_seconds), ("SATISFIED", "PASSED", 0)
        )
        # As it was known before the correction.
        self.assertEqual(self.due(0, 1, 0).states[self.power["asset_item_id"]].outcome, "FAILED")

    def test_a_check_made_before_its_obligation_existed_counts_by_its_time(self):
        """The run before the check failed; a later one creates what the check was made for."""
        self.check_after_a_failed_run(4, 5, 30, pin=self.leads)
        made = self.check_after_a_failed_run(4, 6, 30, outcome="FAILED")
        self.assertIsNone(self.due(4, 4, 7))
        self.reconcile(4, 7)
        self.assertEqual(self.state(4, 4, 7), "SATISFIED")
        satisfied = self.due(4, 4, 7).states[self.power["asset_item_id"]]
        self.assertEqual(satisfied.completed_at, self.when(4, 6, 30))
        # Nobody knew of the due time before the run that created it.
        self.assertIsNone(self.due(4, 4, 6, 45))
        # Not for the due time before it, and not when it was made before the window.
        self.assertEqual(self.state(3, 4, 7), "MISSED")
        self.assertEqual(self.state(4, 4, 7, pin=self.leads), "DUE")
        # So a further check stands on its own.
        self.assertIsNone(self.check(4, 7, 5)["obligation_id"])
        # The result in force counts, as for a check with a link.
        with self.at(4, 7, 10):
            self.correct_check(made["check_id"], outcome="PASSED", explanation="Synthetic")
        for when, outcome in (((4, 7), "FAILED"), ((4, 7, 10), "PASSED")):
            state = self.due(4, *when).states[self.power["asset_item_id"]]
            self.assertEqual((state.outcome, state.completed_at), (outcome, self.when(4, 6, 30)))

    def test_a_failed_run_after_a_change_of_schedule_links_nothing_to_the_old_one(self):
        """The old due time is over when the new schedule opens a window, created or not."""
        with patch.object(checklist_commands, "asset_schedule_changed"):
            self.set_schedule(0, 6, 30, revision=1, due_time=time(9))
        self.assertIsNone(self.row(0, 9))
        self.check_after_a_failed_run(0, 8, 30)
        self.assertNotEqual(self.state(0, 0, 8, 45), "SATISFIED")
        self.reconcile(0, 9)
        [due] = asset_due.due_times(
            self.org.pk,
            self.asset_id,
            self.when(0, 9),
            since=self.when(0, 9),
            until=self.when(0, 9),
        )
        self.assertEqual(str(due.states[self.power["asset_item_id"]].state), "SATISFIED")
        self.assertNotEqual(self.state(0, 0, 9), "SATISFIED")

    def test_an_invalidated_one_made_before_its_obligation_does_not_count(self):
        made = self.check_after_a_failed_run(4, 6, 30)
        self.reconcile(4, 7)
        with self.at(4, 7, 10):
            self.invalidate(made["check_id"])
        self.assertEqual(self.state(4, 4, 7), "SATISFIED")
        self.assertEqual(self.state(4, 4, 7, 10), "DUE")
        self.assertIsNotNone(self.check(4, 7, 20)["obligation_id"])

    def test_an_invalidated_check_no_longer_counts_and_another_can(self):
        first = self.check(0, 6)
        with self.at(0, 6, 30):
            self.invalidate(first["check_id"])
        self.assertEqual(self.state(0, 0, 6, 30), "CURRENT")
        self.assertEqual(self.state(0, 0, 6, 10), "SATISFIED")
        self.assertEqual(self.check(0, 7)["obligation_id"], first["obligation_id"])

    def ended(self, *when):
        with self.at(*when):
            self.end_checklist()
        return self.state(0, 0, 12)

    def test_the_end_of_the_checklist_drops_what_was_not_yet_due(self):
        self.assertIsNone(self.ended(0, 6, 30))

    def test_the_end_of_the_checklist_misses_what_was_due(self):
        self.assertEqual(self.ended(0, 7, 30), "MISSED")

    def test_the_end_of_the_checklist_misses_what_was_overdue(self):
        self.assertEqual(self.ended(0, 9), "MISSED")

    def test_a_removed_item_is_dropped_and_the_others_stay(self):
        with self.at(0, 6, 30):
            self.new_version(self.power["asset_item_id"])
        self.assertEqual(self.state(0, 0, 6, 40), "CURRENT")
        self.assertIsNone(self.state(0, 0, 6, 40, pin=self.leads))
        self.assertEqual(self.effective(self.leads), [(0, 7, 0)])

    def test_a_suspended_item_is_named_apart(self):
        with self.at(0, 5):
            problem_id = self.in_progress(item_id=self.leads["asset_item_id"])
            self.do(
                suspension.suspend_checks,
                problem_id,
                explanation="Synthetic",
                items=[{"item_id": self.leads["asset_item_id"]}],
            )
        self.check(0, 6)
        found = self.due(0, 0, 12)
        self.assertEqual(found.suspended, (self.leads["asset_item_id"],))
        self.assertEqual((found.left, found.missed, found.checked), ((), (), True))

    def test_an_overdue_check_changes_nothing_else(self):
        before = self.asset_facts()
        self.reconcile(3, 0)
        self.assertEqual(self.state(2, 3, 0), "OVERDUE")
        self.assertEqual(self.asset_facts(), before)

    def asset_facts(self):
        return (
            assets.asset_subjects(self.org.pk, [self.asset_id]),
            list(MaintenanceRule.objects.values()),
            Deficiency.all_subjects.count(),
        )

    def test_another_agency_reads_nothing(self):
        other, _stranger = other_agency()
        self.assertEqual(asset_due.due_times(other.pk, self.asset_id, self.when(0, 7)), [])

    def test_two_people_at_once_satisfy_it_once(self):
        with self.at(0, 7):
            self.at_once(self.passes, lambda: self.passes(actor=self.partner))
        self.assertEqual(
            CheckObligationLink.objects.filter(obligation_id=self.row(0, 7).pk).count(), 1
        )


class WarningTests(DueCase):
    def test_a_check_for_an_earlier_due_time_does_not_warn(self):
        """CON-3 compares within the due time."""
        self.check(0, 7, actor=self.partner)
        self.check(1, 7)

    def test_a_check_for_this_due_time_does(self):
        self.check(0, 6, actor=self.partner)
        with self.assertRaises(CheckConflict):
            self.check(0, 7)

    def test_an_item_that_owes_nothing_compares_with_what_was_shown(self):
        self.check(0, 1, actor=self.partner)
        with self.assertRaises(CheckConflict):
            self.check(0, 2)


class CompletionTests(DueCase):
    def setUp(self):
        super().setUp()
        self.unable = self.check(0, 6, outcome="UNABLE_TO_INSPECT")

    def complete(self, *when, actor=None, context=None, **values):
        with self.at(*(when or (0, 7))):
            return asset_uti.complete_unable_asset_obligation(
                **{
                    "obligation_id": self.unable["obligation_id"],
                    "check_id": self.unable["check_id"],
                    "explanation": "Synthetic",
                    **values,
                },
                **(context or self.context(actor or self.supervisor)),
            ).body

    def take_back(self, determination_id, *when, actor=None):
        with self.at(*when):
            return asset_uti.invalidate_asset_completion(
                determination_id=determination_id,
                explanation="Synthetic",
                **self.context(actor or self.admin),
            ).body

    def refuses(self, code, call):
        before = ObligationDetermination.objects.count()
        with self.assertRaises(UnableCompletionError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(ObligationDetermination.objects.count(), before)

    def test_a_manager_completes_it_and_the_problem_stays_open(self):
        problem_id = self.unable["deficiency_ids"][0]
        before = self.status(problem_id)
        self.complete()
        found = self.due(0, 0, 7)
        self.assertEqual(found.completed_unable, (self.power["asset_item_id"],))
        self.assertEqual(found.left, (self.leads["asset_item_id"],))
        self.assertEqual(self.status(problem_id), before)
        self.refuses("OBLIGATION_ALREADY_DETERMINED", self.complete)

    def test_one_made_before_its_obligation_existed_is_completed_and_corrected(self):
        early = self.check_after_a_failed_run(4, 5, 30, pin=self.leads, outcome="UNABLE_TO_INSPECT")
        made = self.check_after_a_failed_run(4, 6, 30, outcome="UNABLE_TO_INSPECT")
        self.reconcile(4, 7)
        item, leads = self.power["asset_item_id"], self.leads["asset_item_id"]
        of = {key: state.obligation.id for key, state in self.due(4, 4, 7).states.items()}
        for wrong in (
            {"check_id": early["check_id"], "obligation_id": of[leads]},
            {"check_id": made["check_id"], "obligation_id": of[leads]},
        ):
            self.refuses("INELIGIBLE_CHECK", lambda wrong=wrong: self.complete(4, 7, **wrong))
        self.complete(4, 7, check_id=made["check_id"], obligation_id=of[item])
        self.assertEqual(self.due(4, 4, 7).completed_unable, (item,))
        with self.at(4, 7, 10):
            self.correct_check(made["check_id"], outcome="PASSED", explanation="Synthetic")
        after = self.due(4, 4, 7, 10)
        self.assertEqual((after.completed_unable, after.states[item].outcome), ((), "PASSED"))
        self.refuses(
            "INELIGIBLE_CHECK",
            lambda: self.complete(4, 7, 20, check_id=made["check_id"], obligation_id=of[item]),
        )

    def test_one_made_after_a_change_of_schedule_does_not_complete_the_old_due_time(self):
        """No run succeeded since the change, so only the old obligation exists."""
        old = self.unable["obligation_id"]
        with patch.object(checklist_commands, "asset_schedule_changed"):
            self.set_schedule(0, 6, 30, revision=1, due_time=time(9))
        made = self.check_after_a_failed_run(0, 8, 30, outcome="UNABLE_TO_INSPECT")
        self.refuses(
            "INELIGIBLE_CHECK",
            lambda: self.complete(0, 8, 40, check_id=made["check_id"], obligation_id=old),
        )

    def test_only_manage_checks_completes(self):
        before = AuditEvent.objects.filter(outcome="DENIED").count()
        with self.assertRaises(CommandDenied):
            self.complete(actor=self.crew)
        self.assertEqual(AuditEvent.objects.filter(outcome="DENIED").count(), before + 1)
        # The group decides, whatever the built-in role.
        self.groups("CREW", "check_equipment", "manage_checks")
        self.complete(actor=self.crew)

    def test_only_an_administrator_takes_it_back(self):
        determination_id = self.complete()["determination_id"]
        with self.assertRaises(CommandDenied):
            self.take_back(determination_id, 0, 7, 10, actor=self.supervisor)
        self.take_back(determination_id, 0, 7, 10)
        self.assertEqual(self.state(0, 0, 7, 20), "DUE")
        self.refuses(
            "NOT_CURRENT_DETERMINATION", lambda: self.take_back(determination_id, 0, 7, 30)
        )
        self.complete(0, 7, 40)
        self.assertEqual(self.state(0, 0, 7, 50), "SATISFIED")

    def test_what_cannot_be_completed(self):
        passed = self.check(0, 6, pin=self.leads)
        self.refuses("INVALID_REQUEST", lambda: self.complete(explanation=" "))
        self.refuses("INVALID_REQUEST", lambda: self.complete(check_id="nothing"))
        self.refuses("NOT_FOUND", lambda: self.complete(check_id=new_id()))
        self.refuses("NOT_FOUND", lambda: self.complete(obligation_id=new_id()))
        self.refuses("INELIGIBLE_CHECK", lambda: self.complete(check_id=passed["check_id"]))
        self.refuses(
            "INELIGIBLE_CHECK", lambda: self.complete(obligation_id=passed["obligation_id"])
        )
        self.check(0, 6, 30)
        self.refuses("OBLIGATION_ALREADY_SATISFIED", self.complete)

    def lost(self, change, kind, state):
        completed = self.complete()["determination_id"]
        with self.at(0, 7, 10):
            change(self.unable["check_id"])
        child = ObligationDetermination.objects.get(prior_determination_id=completed)
        self.assertEqual((child.determination_type, child.vehicle_id), (kind, None))
        self.assertEqual(self.state(0, 0, 7, 20), state)
        self.assertEqual(self.due(0, 0, 7, 20).completed_unable, ())

    def test_a_correction_takes_the_place_of_the_completion(self):
        self.lost(
            lambda check_id: self.correct_check(check_id, outcome="PASSED"),
            "SUPERSEDED",
            "SATISFIED",
        )

    def test_an_invalidation_takes_the_completion_with_it(self):
        self.lost(self.invalidate, "INVALIDATED", "DUE")

    def test_a_later_check_counts_as_well_as_for_a_vehicle(self):
        """The item was inspected after all. Without that check, the completion counts again."""
        self.complete()
        later = self.check(0, 7, 30)
        self.assertEqual(later["obligation_id"], self.unable["obligation_id"])
        state = self.due(0, 0, 7, 30).states[self.power["asset_item_id"]]
        self.assertEqual(state.outcome, "PASSED")
        with self.at(0, 7, 40):
            self.invalidate(later["check_id"])
        self.assertEqual(len(self.due(0, 0, 7, 40).completed_unable), 1)

    def test_the_same_operation_completes_once(self):
        context = self.context(self.supervisor)
        self.assertEqual(self.complete(context=context), self.complete(context=context))
        self.assertEqual(
            ObligationDetermination.objects.filter(
                determination_type="SUPERVISOR_COMPLETED"
            ).count(),
            1,
        )

    def test_nothing_while_closed_or_without_the_module(self):
        determination_id = self.complete()["determination_id"]
        for off in (
            lambda: open_equipment_checks(False),
            lambda: test_agency_modules({VEHICLE_CHECKS}),
        ):
            for call in (self.complete, lambda: self.take_back(determination_id, 0, 8)):
                with off(), self.assertRaises(CommandDenied):
                    call()

    def test_another_agencys_records_are_unknown(self):
        other, stranger = other_agency()
        self.enterContext(test_agency_modules(MODULES, agency_id=str(other.pk)))
        bootstrap_maintenance_access(str(other.pk), EQUIPMENT_MAINTENANCE)
        there = {**self.context(stranger), "organization_id": str(other.pk)}
        self.refuses("NOT_FOUND", lambda: self.complete(context=there))

    def test_a_vehicles_commands_do_not_find_it(self):
        self.refuses(
            "NOT_FOUND",
            lambda: uti.complete_unable_obligation(
                obligation_id=self.unable["obligation_id"],
                check_id=self.unable["check_id"],
                explanation="Synthetic",
                **self.context(self.supervisor),
            ),
        )
        determination_id = self.complete()["determination_id"]
        self.refuses(
            "NOT_FOUND",
            lambda: uti.invalidate_supervisor_completion(
                determination_id=determination_id,
                explanation="Synthetic",
                **self.context(self.admin),
            ),
        )


class BreakStateTests(DueCase):
    """EQC-17, as of any moment (§19.3). The rows were created before the break."""

    def test_nothing_opens_during_the_break(self):
        self.reconcile(0, 9)
        with self.broken((0, 12), (1, 6, 30)):
            for when, state in (
                ((1, 6, 10), "UPCOMING"),
                ((1, 6, 30), "CURRENT"),
                ((1, 7), "DUE"),
            ):
                with self.subTest(when=when):
                    self.assertEqual(self.state(1, *when), state)
            # The due time before it stays the newest one that opened.
            newest = asset_due.due_times(self.org.pk, self.asset_id, self.when(1, 6, 10))[0]
            self.assertEqual(newest.due_at, self.when(0, 7))

    def test_what_was_due_in_the_break_was_never_owed(self):
        """Also before the first run after the return has retired it."""
        self.reconcile(0, 9)
        with self.broken((0, 12), (1, 12)):
            for when in ((1, 6, 30), (1, 9), (1, 12)):
                self.assertIsNone(self.state(1, *when))
            self.reconcile(1, 12)
            self.assertIsNone(self.state(1, 1, 13))

    def test_a_moment_before_the_break_does_not_know_it(self):
        self.reconcile(0, 9)
        with self.broken((1, 5), (1, 8)):
            self.assertEqual(self.state(1, 0, 12), "UPCOMING")
            self.assertEqual(self.state(1, 1, 4, 59), "UPCOMING")
            self.assertIsNone(self.state(1, 1, 5))

    def test_what_opened_before_the_break_stays_owed_until_the_next_window(self):
        self.reconcile(0, 9)
        with self.broken((0, 6, 30), (0, 12)):
            self.assertEqual(self.state(0, 0, 9), "OVERDUE")
            self.assertEqual(self.state(0, 1, 6), "MISSED")


class SessionItemTests(DueCase):
    def start(self, *when):
        with self.at(*when):
            return self.open()["session_id"]

    def done(self, session_id, *when):
        """Which of the power check and the leads is done in the session."""
        found = asset_due.session_items(self.org.pk, session_id, self.when(*when))
        return tuple(found[pin["asset_item_id"]].done for pin in (self.power, self.leads))

    def test_a_check_before_the_session_counts_while_the_due_time_lasts(self):
        self.check(0, 6)
        session_id = self.start(0, 7)
        self.assertEqual(self.done(session_id, 0, 7), (True, False))
        self.check(0, 7, 10, pin=self.leads)
        self.assertEqual(self.done(session_id, 0, 7, 10), (True, True))
        # It stays done in this session after the grace.
        self.assertEqual(self.done(session_id, 0, 9), (True, True))

    def test_it_still_counts_after_the_grace_while_another_item_is_owed(self):
        self.check(0, 6)
        session_id = self.start(0, 12)
        self.assertEqual(self.done(session_id, 0, 12), (True, False))
        self.check(0, 13, pin=self.leads, session_id=session_id)
        self.assertEqual(self.done(session_id, 0, 13), (True, True))

    def test_a_new_session_after_everything_is_done_asks_for_all(self):
        self.check(0, 6)
        self.check(0, 6, pin=self.leads)
        session_id = self.start(0, 12)
        self.assertEqual(self.done(session_id, 0, 12), (False, False))
        answer = self.check(0, 12, 10, session_id=session_id)
        self.assertIsNone(answer["obligation_id"])
        self.assertEqual(self.done(session_id, 0, 12, 10), (True, False))

    def test_the_next_window_asks_again(self):
        session_id = self.start(0, 7)
        self.check(0, 7, session_id=session_id)
        self.assertEqual(self.done(session_id, 0, 23), (True, False))
        self.reconcile(0, 23)
        self.assertEqual(self.done(session_id, 1, 6), (False, False))

    def test_an_item_that_owes_nothing_is_done_when_checked_here(self):
        self.check(0, 1)
        session_id = self.start(0, 2)
        self.assertEqual(self.done(session_id, 0, 2), (False, False))
        self.check(0, 2, 10, session_id=session_id)
        self.assertEqual(self.done(session_id, 0, 2, 10), (True, False))
        with self.at(0, 2, 20):
            self.invalidate(CheckRecord.all_subjects.latest("recorded_at").pk)
        self.assertEqual(self.done(session_id, 0, 2, 20), (False, False))
