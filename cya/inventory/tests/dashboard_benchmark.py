"""How long the Inventory dashboard takes to read on a synthetic workload (issue #897).

Not part of the suite: no test module name matches it. Run it on a test database with

    python manage.py test cya.inventory.tests.dashboard_benchmark --noinput

CYA_BENCH_ITEMS (default 120) sets the number of stocked items. Each has stock in four
locations, from two receipts, a transfer and two withdrawals per location, with one cost in five
unknown. It prints the server time and queries of the whole page with Stock value shown and
hidden, for the same user, and of each widget alone.
"""

import os
import statistics
import time

from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from cya.inventory import dashboard, dashboard_data, dashboard_preferences, navigation
from cya.inventory.home_views import home
from cya.inventory.models import CostLayer, LedgerLine, StockBalance
from cya.inventory.tests.test_thresholds import ThresholdCase
from cya.routing.modules import INVENTORY, test_agency_modules

ITEMS = int(os.environ.get("CYA_BENCH_ITEMS", "120"))
REPEATS = 7
LINES = 40  # per posting


class DashboardBenchmark(ThresholdCase):
    def setUp(self):
        super().setUp()
        places = [self.shelf, self.cabinet]
        places += [self.location(f"Synthetic room {number}") for number in range(2)]
        items = [
            self.create_item(internal_id=f"BENCH-{number}", name=f"Synthetic item {number}")
            for number in range(ITEMS)
        ]
        stocked = [(item, place) for item in items for place in places]
        for receipt in range(2):
            self.batches(
                "RECEIPT",
                [
                    self.line(
                        place,
                        20,
                        item_id=item,
                        unit_cost=None if number % 5 == 0 else f"{number % 9 + receipt}.25",
                    )
                    for number, (item, place) in enumerate(stocked)
                ],
            )
        self.batches(
            "TRANSFER",
            [
                self.line(places[0], 5, item_id=item, destination_location_id=places[1])
                for item in items
            ],
        )
        for _withdrawal in range(2):
            self.batches(
                "WITHDRAWAL", [self.line(place, 3, item_id=item) for item, place in stocked]
            )
        for item in items:
            self.put(item_id=item, minimum=50)

    def batches(self, kind, lines):
        for start in range(0, len(lines), LINES):
            self.post(kind, lines[start : start + LINES])

    def timed(self, call):
        """(first ms, median ms of the repeats, queries)."""
        started = time.perf_counter()
        call()
        first = (time.perf_counter() - started) * 1000
        with CaptureQueriesContext(connection) as captured:
            call()
        times = []
        for _repeat in range(REPEATS):
            started = time.perf_counter()
            call()
            times.append((time.perf_counter() - started) * 1000)
        return first, statistics.median(times), len(captured)

    def page(self):
        request = RequestFactory().get("/inventory/")
        request.cya_user = self.admin
        response = home(request)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "temporarily unavailable")

    def hide(self, permissions, hidden):
        keys = dashboard.available_widget_keys(permissions)
        dashboard_preferences.save_layout(
            organization_id=str(self.org.pk),
            actor_id=str(self.admin.pk),
            permissions=permissions,
            positions={key: str(place) for place, key in enumerate(keys, start=1)},
            hidden=hidden,
            context=self.context(self.admin),
        )

    def test_report(self):
        rows = []
        with test_agency_modules({INVENTORY}):
            permissions = navigation.permissions(self.admin)
            rows.append(("page, Stock value shown", *self.timed(self.page)))
            self.hide(permissions, ["finance"])
            rows.append(("page, Stock value hidden", *self.timed(self.page)))
            self.hide(permissions, [])
            rows.append(("page, Stock value shown again", *self.timed(self.page)))
            rows.append(("permissions", *self.timed(lambda: navigation.permissions(self.admin))))
            for key in dashboard_data._CARDS:
                rows.append(
                    (
                        f"widget {key}",
                        *self.timed(
                            lambda key=key: dashboard_data.widget_cards(
                                self.admin, permissions, key
                            )
                        ),
                    )
                )
            rows.append(
                (
                    "widget recent_activity",
                    *self.timed(lambda: dashboard_data.recent_activity(self.admin, permissions)),
                )
            )
        print(
            f"\nitems={ITEMS} groups={StockBalance.objects.filter(quantity__gt=0).count()} "
            f"lines={LedgerLine.objects.count()} layers={CostLayer.objects.count()}"
        )
        print(f"{'':32}{'first ms':>10}{'median ms':>11}{'queries':>9}")
        for name, first, median, queries in rows:
            print(f"{name:32}{first:10.1f}{median:11.1f}{queries:9}")
