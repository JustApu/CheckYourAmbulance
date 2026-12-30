"""What many assets owe, read at once, is what each of them owes alone (issue #844)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch

from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext

from cya.core import admin_pages
from cya.core.row_budget import RowBudget
from cya.deficiencies import suspension
from cya.equipment_maintenance import check_templates
from cya.equipment_maintenance.models import EquipmentChecklistOpen
from cya.maintenance import asset_status, assets
from cya.maintenance.tests import test_asset_obligation_commands as base
from cya.obligations import asset_due, asset_obligations
from cya.obligations.state import State

HOUR = 3600


def shown(found):
    return [(str(each.row.pk), each.state, each.limits) for each in found]


def newest_by_its_definition(organization_id, asset_id, at):
    """Every obligation of the asset is read, and the newest that opened is looked for."""
    breaks = asset_due._known_breaks(at)
    rows = asset_due.tails(organization_id, [asset_id], at, None, None)
    found = asset_due.item_states(organization_id, rows, at, breaks)
    opened = [each for each in found if each.opened_at <= at]
    if not opened:
        return found
    newest = max(opened, key=lambda each: (each.opened_at, each.row.due_at))
    first = min(each.row.due_at for each in opened if each.limits.date == newest.limits.date)
    return [each for each in found if each.row.due_at >= first]


class ManyAssetsCase(base.DueCase):
    """The monitor of ``DueCase`` and three pumps, each with one item and its own state of things."""

    def setUp(self):
        super().setUp()
        self.org_id = str(self.org.pk)
        with self.at(0, 5):
            self.pumps = [
                assets.create_equipment_asset(
                    values={"asset_tag": f"PUMP-{number}", "name": "Suction pump"},
                    **self.context(self.admin),
                ).body["asset_id"]
                for number in (7, 8, 9)
            ]
            self.apply("Daily", self.pumps[:2], repeat="daily", window=HOUR)
            # A long window: the due time before is still the newest one for most of the time.
            self.apply("Weekly", self.pumps[2:], repeat="days", every=7, window=3 * 24 * HOUR)
        self.all = [self.asset_id, *self.pumps]

    def apply(self, name, asset_ids, *, repeat, window, every=None):
        ids = admin_pages.context_ids
        template = check_templates.save_template(
            user=self.admin,
            name=name,
            items=[{"name": "Case", "kind": "condition"}],
            schedule={
                "repeat": repeat,
                "every": every,
                "weekdays": [],
                "due_time": time(7),
                "window_seconds": window,
                "grace_seconds": HOUR,
            },
            **ids(self.admin),
        ).body
        check_templates.apply_template(
            user=self.admin,
            template_id=template["template_id"],
            expected_revision=1,
            asset_ids=asset_ids,
            skipped={},
            first_date=self.first_day,
            **ids(self.admin),
        )

    def generate(self, *when):
        with self.at(*when):
            asset_obligations.run_asset_generation(self.org_id)

    def set_status(self, asset_id, command, *when, **values):
        revision = assets.asset_contexts(self.admin, [asset_id])[asset_id].revision
        with self.at(*when):
            command(
                asset_id=asset_id,
                revision=revision,
                reason="Synthetic",
                **values,
                **self.context(self.admin),
            )

    def history(self):
        """Six days in which the four assets go through every state."""
        out, service = assets.set_equipment_asset_status, "OUT_OF_SERVICE"
        with self.at(0, 5):
            problem_id = self.in_progress(item_id=self.leads["asset_item_id"])
            self.do(
                suspension.suspend_checks,
                problem_id,
                explanation="Synthetic",
                items=[{"item_id": self.leads["asset_item_id"]}],
            )
        self.check(0, 7)
        self.generate(0, 8)
        self.set_status(self.pumps[0], out, 0, 9, status=service)
        self.check(1, 9, outcome="FAILED")
        self.generate(2, 0)
        self.set_status(self.pumps[0], out, 2, 9, status="IN_SERVICE")
        self.set_status(self.pumps[1], assets.retire_equipment_asset, 2, 10)
        self.set_schedule(2, 12, revision=1, due_time=time(15))
        self.check(2, 15, outcome="UNABLE_TO_INSPECT")
        self.generate(4, 0)
        self.set_status(self.pumps[1], assets.restore_equipment_asset, 4, 5)
        self.generate(5, 0)

    def moments(self):
        return [self.when(day, hour) for day in range(7) for hour in (5, 7, 9, 13, 16)]


class ManyAssetsTests(ManyAssetsCase):
    def test_together_and_alone_give_the_same(self):
        self.history()
        seen = set()
        for breaks in ((), ((1, 8), (2, 6)), ((0, 6), (1, 4), (3, 0), (4, 6))):
            for at in self.moments():
                with self.subTest(breaks=breaks, at=at), self.broken(*breaks):
                    together = asset_due.newest_of(self.org_id, self.all, at)
                    self.assertEqual(set(together), set(self.all))
                    since, until = self.when(1), self.when(4)
                    period = asset_due.states_of(
                        self.org_id, self.all, at, since=since, until=until
                    )
                    for asset_id in self.all:
                        alone = newest_by_its_definition(self.org_id, asset_id, at)
                        self.assertEqual(shown(together[asset_id]), shown(alone))
                        self.assertEqual(
                            shown(asset_due.newest_states(self.org_id, asset_id, at)), shown(alone)
                        )
                        of_it = [each for each in period if str(each.row.asset_id) == asset_id]
                        self.assertEqual(
                            shown(of_it),
                            shown(
                                asset_due.states_of(
                                    self.org_id, [asset_id], at, since=since, until=until
                                )
                            ),
                        )
                        seen |= {each.state.state for each in (*alone, *of_it)}
        wanted = set(State) - {State.NO_LONGER_OWED, State.WAIVED}
        self.assertEqual(seen, wanted)

    def test_without_ids_every_asset_of_the_agency_is_read(self):
        self.generate(0, 8)
        everything = asset_due.states_of(self.org_id, None, self.when(0, 9), since=self.when(0))
        self.assertEqual({str(each.row.asset_id) for each in everything}, set(self.all))

    def test_an_asset_that_owes_nothing_has_an_empty_answer(self):
        with self.at(0, 5):
            other = assets.create_equipment_asset(
                values={"asset_tag": "PUMP-10", "name": "Spare"}, **self.context(self.admin)
            ).body["asset_id"]
        found = asset_due.newest_of(self.org_id, [other, self.asset_id], self.when(0, 9))
        self.assertEqual(found[other], [])
        self.assertTrue(found[self.asset_id])
        self.assertEqual(asset_due.newest_of(self.org_id, [], self.when(0, 9)), {})

    def test_more_stored_rows_than_the_limit_are_refused(self):
        self.check(0, 7)
        values = {"since": self.when(0), "until": self.when(1)}

        def states(limit):
            budget = RowBudget(limit)
            asset_due.states_of(self.org_id, self.all, self.when(0, 9), budget=budget, **values)
            return limit - budget.left

        # The obligations, and what was recorded about them.
        count = states(1000)
        owed = asset_due.tails(self.org_id, self.all, self.when(0, 9), None, None)
        self.assertGreater(count, len(owed))
        self.assertEqual(states(count), count)
        with self.assertRaises(asset_due.TooManyRows):
            states(count - 1)
        with self.assertRaises(asset_due.TooManyRows):
            asset_due.newest_of(self.org_id, self.all, self.when(0, 9), limit=1)

    def test_too_many_changes_of_status_are_refused(self):
        self.set_status(
            self.pumps[0], assets.set_equipment_asset_status, 0, 9, status="OUT_OF_SERVICE"
        )
        with patch("cya.inventory.shared_assets.STATUS_ROWS", 4):
            with self.assertRaises(assets.TooManyStatusChanges):
                asset_due.newest_of(self.org_id, self.all, self.when(0, 10))

    def queries(self, asset_ids, at):
        with CaptureQueriesContext(connection) as made:
            asset_due.newest_of(self.org_id, asset_ids, at)
        return len(made.captured_queries)

    def test_the_queries_do_not_grow_with_the_assets(self):
        for day in (0, 2, 4):
            self.generate(day, 0)
        at = self.when(4, 9)
        counts = [
            self.queries(asset_ids, at)
            for asset_ids in (self.pumps[:1], self.pumps[:2], [*self.pumps[:2], self.asset_id])
        ]
        self.assertEqual(len(set(counts)), 1, counts)

    def test_whatever_happened_to_them_the_queries_stay_few(self):
        self.history()
        for day in range(5):
            with self.subTest(day=day):
                self.assertLess(self.queries(self.all, self.when(day, 9)), 25)

    def test_assets_whose_newest_due_times_were_replaced_are_read_further_back(self):
        """Each day's check is put off to the next day before it is due, by another schedule."""
        self.generate(0, 5, 30)
        self.check(0, 6)
        for day in range(1, 7):
            for asset_id in (self.asset_id, *self.pumps[:2]):
                self.put_off(asset_id, day)
            self.generate(day, 6, 40)
        at = self.when(6, 6, 50)
        with patch.object(asset_due, "_reaches", wraps=asset_due._reaches) as reads:
            found = asset_due.newest_of(self.org_id, self.all, at)
        rounds = [set(call.args[1]) for call in reads.call_args_list]
        self.assertGreater(len(rounds), 1)
        for asset_id in self.all:
            self.assertEqual(
                shown(found[asset_id]), shown(newest_by_its_definition(self.org_id, asset_id, at))
            )
        counts = [self.queries(asset_ids, at) for asset_ids in (self.pumps[:1], self.pumps[:2])]
        self.assertEqual(len(set(counts)), 1, counts)
        self.limit_holds_for_all_reads(at)

    def limit_holds_for_all_reads(self, at):
        left = []

        def noted(limit, rows):
            left.append(left_of(limit, rows))
            return left[-1]

        left_of = asset_due._left_of
        with patch.object(asset_due, "_left_of", noted):
            asset_due.newest_of(self.org_id, self.all, at, limit=1000)
        reads = [before - after for before, after in zip([1000, *left], left, strict=False)]
        total = sum(reads)
        self.assertLess(max(reads), total)
        asset_due.newest_of(self.org_id, self.all, at, limit=total)
        with self.assertRaises(asset_due.TooManyRows):
            asset_due.newest_of(self.org_id, self.all, at, limit=total - 1)

    def put_off(self, asset_id, day):
        opened = EquipmentChecklistOpen.objects.get(asset_id=asset_id)
        with (
            patch.object(self, "asset_id", asset_id),
            patch.object(self, "checklist_id", str(opened.checklist_id)),
        ):
            self.set_schedule(
                day, 6, 30, revision=day, due_time=time(7), first_date=self.when(day + 1).date()
            )

    def test_an_asset_that_owed_something_long_ago_does_not_lengthen_the_others(self):
        """The monitor was retired on day 1; since then a pump went out of service every day."""
        self.generate(0, 8)
        self.set_status(self.asset_id, assets.retire_equipment_asset, 1, 0)
        change = assets.set_equipment_asset_status
        for day in range(1, 21):
            self.set_status(self.pumps[0], change, day, 1, status="OUT_OF_SERVICE")
            self.set_status(self.pumps[0], change, day, 2, status="IN_SERVICE")
            self.generate(day, 5)
        at = self.when(20, 9)
        wanted = {pk: newest_by_its_definition(self.org_id, pk, at) for pk in self.all}
        # All its changes are 40, and those of the last days, from its own start, at most half.
        with patch("cya.inventory.shared_assets.STATUS_ROWS", 25):
            found = asset_due.newest_of(self.org_id, self.all, at)
        for asset_id in self.all:
            self.assertEqual(shown(found[asset_id]), shown(wanted[asset_id]))
        self.assertLess(max(each.row.due_at for each in found[self.asset_id]), self.when(2))


class SharedStartTests(SimpleTestCase):
    def test_assets_share_few_starts_and_none_is_read_much_further_back(self):
        latest = datetime(2026, 12, 1, tzinfo=UTC)
        since = {str(days): latest - timedelta(days=days) for days in range(1000)}
        starts = asset_status.shared_starts(since)
        self.assertLess(len(starts), 12)
        self.assertEqual({pk for ids in starts.values() for pk in ids}, set(since))
        for start, ids in starts.items():
            for pk in ids:
                needed = latest - since[pk]
                self.assertLessEqual(start, since[pk])
                self.assertLessEqual(latest - start, max(2 * needed, asset_status.SPAN))
        self.assertEqual(starts[latest], ["0"])
        self.assertEqual(asset_status.shared_starts({}), {})
