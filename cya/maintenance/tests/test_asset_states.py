"""The state of each of many assets for the list, the attention list and the email (issue #842)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from datetime import timedelta
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext

from cya.core import admin_pages, expiry_warnings
from cya.equipment_maintenance import asset_states, check_templates
from cya.equipment_maintenance.models import EquipmentChecklistVersionItem
from cya.maintenance import assets
from cya.maintenance.tests.test_many_asset_states import HOUR, ManyAssetsCase
from cya.obligations import asset_due


class StatesCase(ManyAssetsCase):
    """The monitor with two items due at 07:00 daily, and three pumps with one item each."""

    def states(self, *when, asset_ids=None):
        subjects = assets.asset_subjects(self.org_id, asset_ids)
        return asset_states.asset_states(self.org_id, subjects, self.when(*when))

    def of_monitor(self, *when):
        return self.states(*when)[self.asset_id]

    def pin(self, asset_id, *args):
        if args:
            return super().pin(asset_id, *args)
        row = EquipmentChecklistVersionItem.objects.get(asset_id=asset_id)
        return super().pin(asset_id, row.item_id, row.version_id)

    def flares(self, *when):
        """An asset whose one item is an expiration date, without a schedule."""
        ids = admin_pages.context_ids
        with self.at(*when):
            asset_id = assets.create_equipment_asset(
                values={"asset_tag": "FLARE-1", "name": "Flares"}, **self.context(self.admin)
            ).body["asset_id"]
            template = check_templates.save_template(
                user=self.admin,
                name="Flares",
                items=[{"name": "Flare date", "kind": "expiration_date"}],
                schedule=None,
                **ids(self.admin),
            ).body
            check_templates.apply_template(
                user=self.admin,
                template_id=template["template_id"],
                expected_revision=1,
                asset_ids=[asset_id],
                skipped={},
                first_date=None,
                **ids(self.admin),
            )
            expiry_warnings.set_expiry_warnings(
                scope=expiry_warnings.EQUIPMENT_MAINTENANCE,
                days=[30, 7],
                **self.context(self.admin),
            )
        return asset_id


class DueTests(StatesCase):
    def test_one_entry_with_the_items_left_through_the_day(self):
        self.generate(0, 5, 30)
        for when, due in (
            ((0, 5, 59), None),
            ((0, 6), ("due", 2)),
            ((0, 8), ("due", 2)),
            ((0, 8, 1), ("overdue", 2)),
            ((1, 5, 59), ("overdue", 2)),
        ):
            with self.subTest(when=when):
                found = self.of_monitor(*when).due
                self.assertEqual([(each.state, each.left) for each in found], [due] if due else [])
        self.check(0, 9)
        [entry] = self.of_monitor(0, 10).due
        self.assertEqual((entry.due_at, entry.left), (self.when(0, 7), 1))
        self.check(0, 11, pin=self.leads)
        self.assertEqual(self.of_monitor(0, 12).due, ())
        self.assertEqual(self.of_monitor(0, 12).states, ())

    def test_the_next_due_time_passes_over_one_that_was_checked_early(self):
        self.generate(0, 5, 30)
        self.assertEqual(self.of_monitor(0, 6, 10).next_due_at, self.when(0, 7))
        self.check(0, 6, 20)
        self.assertEqual(self.of_monitor(0, 6, 30).next_due_at, self.when(0, 7))
        self.check(0, 6, 40, pin=self.leads)
        self.assertEqual(self.of_monitor(0, 6, 50).next_due_at, self.when(1, 7))
        self.assertEqual(self.of_monitor(0, 12).next_due_at, self.when(1, 7))

    def test_every_asset_has_what_its_own_page_says(self):
        self.history()
        for at in self.moments():
            found = asset_states.asset_states(self.org_id, assets.asset_subjects(self.org_id), at)
            for asset_id in self.all:
                alone = [
                    asset_states.DueCheck(due.due_at, len(items), overdue)
                    for due in asset_due.due_times(self.org_id, asset_id, at)
                    for items, overdue in [due.open_at(at)]
                    if items and not due.paused
                ]
                with self.subTest(at=at, asset=asset_id):
                    self.assertEqual(found[asset_id].due, tuple(alone))

    def test_out_of_service_has_no_due_entry_and_keeps_its_other_states(self):
        self.generate(0, 5, 30)
        self.report(item_id=self.leads["asset_item_id"])
        change = assets.set_equipment_asset_status
        self.set_status(self.asset_id, change, 0, 9, status="OUT_OF_SERVICE")
        self.assertEqual(self.of_monitor(0, 10).states, ("attention", "out_of_service"))
        self.set_status(self.asset_id, change, 0, 11, status="IN_SERVICE")
        self.assertEqual(self.of_monitor(0, 12).states, ("overdue", "attention"))

    def test_a_retired_asset_owes_nothing_and_keeps_its_history(self):
        self.generate(0, 5, 30)
        self.check(0, 7)
        self.check(0, 7, pin=self.leads)
        self.set_status(self.asset_id, assets.retire_equipment_asset, 1, 9)
        found = self.of_monitor(1, 10)
        self.assertEqual((found.states, found.next_due_at), ((), None))
        self.assertTrue(found.has_checklist)
        self.assertEqual(found.last_checked_at, self.when(0, 7))


class CheckedTests(StatesCase):
    def test_last_fully_checked_is_the_item_checked_longest_ago(self):
        self.assertIsNone(self.of_monitor(0, 6).last_checked_at)
        self.check(0, 6)
        self.assertIsNone(self.of_monitor(0, 7).last_checked_at)
        self.check(0, 7, pin=self.leads)
        self.check(1, 7)
        self.assertEqual(self.of_monitor(1, 8).last_checked_at, self.when(0, 7))

    def test_attention_until_the_problem_is_closed_or_the_check_passes(self):
        self.assertFalse(self.of_monitor(0, 6).needs_attention)
        failed = self.check(0, 6, outcome="FAILED")
        found = self.of_monitor(0, 7)
        self.assertEqual((found.needs_attention, found.problems), (True, 1))
        # A later Pass leaves the problem open (PRN-6).
        self.check(0, 7)
        self.assertTrue(self.of_monitor(0, 8).needs_attention)
        self.assertTrue(failed["check_id"])
        self.assertFalse(self.states(0, 8)[self.pumps[0]].needs_attention)

    def test_an_asset_without_a_checklist_or_a_schedule_says_so(self):
        with self.at(0, 5):
            bare = assets.create_equipment_asset(
                values={"asset_tag": "BARE-1", "name": "Bare"}, **self.context(self.admin)
            ).body["asset_id"]
        flares = self.flares(0, 5)
        found = self.states(0, 6)
        self.assertEqual((found[bare].has_checklist, found[bare].has_schedule), (False, False))
        self.assertEqual((found[flares].has_checklist, found[flares].has_schedule), (True, False))
        self.assertEqual((found[flares].next_due_at, found[flares].due), (None, ()))
        self.assertTrue(found[self.asset_id].has_schedule)


class DateTests(StatesCase):
    def test_a_date_is_expiring_from_its_interval_and_expired_from_the_day_after(self):
        flares = self.flares(0, 5)
        until = self.first_day + timedelta(days=40)
        with self.at(0, 6):
            self.record(self.pin(flares), observed_date=until.isoformat())
        for day, state, interval in (
            (9, None, None),
            (10, "expiring", 30),
            (33, "expiring", 7),
            (40, "expiring", 7),
            (41, "expired", None),
        ):
            with self.subTest(day=day):
                found = self.states(day, 12)[flares]
                self.assertEqual(
                    [(each.state, each.interval, each.on, each.name) for each in found.dates],
                    [(state, interval, until, "Flare date")] if state else [],
                )
                self.assertEqual(found.states, (state,) if state else ())
                self.assertEqual(found.problems, 0)

    def test_out_of_service_keeps_the_dates_and_retired_gives_none(self):
        flares = self.flares(0, 5)
        with self.at(0, 6):
            self.record(self.pin(flares), observed_date=self.first_day.isoformat())
        change = assets.set_equipment_asset_status
        self.set_status(flares, change, 0, 7, status="OUT_OF_SERVICE")
        self.assertEqual(self.states(1, 0)[flares].states, ("expired", "out_of_service"))
        self.set_status(flares, assets.retire_equipment_asset, 1, 1)
        self.assertEqual(self.states(1, 2)[flares].dates, ())


class SizeTests(StatesCase):
    def queries(self, asset_ids, *when):
        with CaptureQueriesContext(connection) as made:
            self.states(*when, asset_ids=asset_ids)
        return len(made.captured_queries)

    def test_the_queries_are_the_same_for_5_and_for_200_assets(self):
        """Also when some of them have to be read further back than the others."""
        with self.at(0, 5):
            more = [
                assets.create_equipment_asset(
                    values={"asset_tag": f"BULK-{number:03}", "name": "Synthetic"},
                    **self.context(self.admin),
                ).body["asset_id"]
                for number in range(200)
            ]
            self.apply("Bulk A", more[:100], repeat="daily", window=HOUR)
            self.apply("Bulk B", more[100:], repeat="daily", window=HOUR)
        self.generate(0, 5, 30)
        # Each day's check of these three is put off before it is due (EQC-9).
        for day in range(1, 7):
            for asset_id in more[:3]:
                self.put_off(asset_id, day)
        self.generate(6, 6, 40)
        when = 6, 6, 50
        few, many = more[:5], more
        with patch.object(asset_due, "_reaches", wraps=asset_due._reaches) as reads:
            self.assertEqual(self.queries(few, *when), self.queries(many, *when))
        read_again = [set(call.args[1]) for call in reads.call_args_list][1::2]
        self.assertEqual(read_again, [set(more[:3])] * 2)
        found = self.states(*when, asset_ids=many)
        self.assertEqual(len(found), 200)
        self.assertEqual({each.state for each in found[more[150]].due}, {"due"})
