"""When the items of many assets were last checked, and the dates in use (SPEC EQC-15, EQC-16)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from datetime import date, timedelta

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cya.checks import asset_checks
from cya.checks.models import CheckEvent, CheckRecord
from cya.equipment_maintenance.models import EquipmentChecklistVersionItem
from cya.maintenance.tests.test_asset_check_commands import AssetCheckCommandCase, at

HOUR = timedelta(hours=1)
FLARES, LATER = date(2090, 5, 1), date(2091, 5, 1)


class AssetCheckReadTests(AssetCheckCommandCase):
    def setUp(self):
        super().setUp()
        self.start = timezone.now() + HOUR
        pins = self.mixed()
        kinds = dict(EquipmentChecklistVersionItem.objects.values_list("item_id", "kind"))
        [self.flares] = [pin for pin in pins if kinds[pin["asset_item_id"]] == "expiration_date"]

    def when(self, hour):
        return at(self.start + hour * HOUR)

    def read(self):
        """{item id: (hour last checked, date in use)} of every item of the agency."""
        organization_id = str(self.org.pk)
        rows = EquipmentChecklistVersionItem.objects.filter(organization_id=organization_id)
        with CaptureQueriesContext(connection) as made:
            found = {
                str(item_id): (checked and round((checked - self.start) / HOUR), in_use)
                for item_id, checked, in_use in rows.annotate(
                    checked=asset_checks.last_checked_at(organization_id),
                    in_use=asset_checks.date_in_use(organization_id),
                ).values_list("item_id", "checked", "in_use")
            }
        self.assertEqual(len(made.captured_queries), 1)
        self.assertEqual(found, self.by_definition(found))
        return found

    def by_definition(self, item_ids):
        """The same from every check, one chain after the other, without a subquery."""
        ended = set(
            CheckEvent.objects.filter(event_type="INVALIDATION").values_list(
                "root_check_id", flat=True
            )
        )
        rows = {row.pk: row for row in CheckRecord.all_subjects.filter(asset_id__isnull=False)}
        followed = {row.predecessor_check_id for row in rows.values()}
        tips = [
            row for pk, row in rows.items() if pk not in followed and row.root_check_id not in ended
        ]
        found = {}
        for item_id in item_ids:
            own = [row for row in tips if str(row.asset_item_id) == item_id]
            checked = [
                rows[row.root_check_id].recorded_at
                for row in own
                if row.outcome in ("PASSED", "FAILED")
            ]
            dated = [(row.recorded_at, row.pk, row.observed_date) for row in own]
            dated = [each for each in dated if each[2] is not None]
            found[item_id] = (
                round((max(checked) - self.start) / HOUR) if checked else None,
                max(dated)[2] if dated else None,
            )
        return found

    def test_an_item_that_was_never_checked_has_neither(self):
        self.assertEqual(set(self.read().values()), {(None, None)})

    def test_a_check_counts_for_its_own_item(self):
        with self.when(1):
            self.passes()
        with self.when(2):
            self.fails(self.pump[1][0])
        found = self.read()
        self.assertEqual(found.pop(self.power["asset_item_id"]), (1, None))
        self.assertEqual(found.pop(self.pump[1][0]["asset_item_id"]), (2, None))
        self.assertEqual(set(found.values()), {(None, None)})

    def test_unable_to_inspect_leaves_the_earlier_time(self):
        item = self.power["asset_item_id"]
        with self.when(1):
            self.passes()
        with self.when(2):
            self.record(
                outcome="UNABLE_TO_INSPECT",
                explanation="Synthetic",
                deficiency=self.new_problem(),
            )
        self.assertEqual(self.read()[item], (1, None))

    def test_a_correction_keeps_the_time_and_an_invalidation_removes_it(self):
        item = self.power["asset_item_id"]
        with self.when(1):
            first = self.fails()["check_id"]
        with self.when(2):
            second = self.fails()["check_id"]
        with self.when(3):
            self.correct_check(second, outcome="PASSED", explanation="Synthetic")
        self.assertEqual(self.read()[item], (2, None))
        # A late correction of the older check does not make it the newer one.
        with self.when(4):
            self.correct_check(first, outcome="PASSED", explanation="Synthetic")
        self.assertEqual(self.read()[item], (2, None))
        with self.when(5):
            self.invalidate(second)
        self.assertEqual(self.read()[item], (1, None))
        with self.when(6):
            self.invalidate(first)
        self.assertEqual(self.read()[item], (None, None))

    def test_the_date_in_use_is_that_of_the_newest_check_with_one(self):
        item = self.flares["asset_item_id"]
        with self.when(1):
            self.record(self.flares, observed_date=FLARES.isoformat())
        self.assertEqual(self.read()[item], (1, FLARES))
        # The date could not be read: Failed, without one.
        with self.when(2):
            self.fails(self.flares)
        self.assertEqual(self.read()[item], (2, FLARES))
        with self.when(3):
            newest = self.record(self.flares, observed_date=LATER.isoformat())["check_id"]
        self.assertEqual(self.read()[item], (3, LATER))
        with self.when(4):
            self.invalidate(newest)
        self.assertEqual(self.read()[item], (2, FLARES))
