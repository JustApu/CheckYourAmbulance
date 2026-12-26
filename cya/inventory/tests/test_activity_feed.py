"""Inventory activity in plain words, from the audit events real commands write (issue #793)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import RequestFactory, SimpleTestCase

from cya.accounts.models import User
from cya.core.models import AuditEvent
from cya.inventory import activity_feed, holds
from cya.inventory.activity_views import activity_list
from cya.inventory.home_views import home
from cya.inventory.tests.test_transfers import TransferCase
from cya.inventory.tests.test_withdrawals import WithdrawalCase
from cya.routing.modules import INVENTORY, test_agency_modules


def audit(**changes):
    values = {
        "recorded_at": datetime(2026, 12, 26, 5, 30, tzinfo=UTC),
        "actor_user_id": None,
        "actor_user": None,
        "service_identity": None,
        "job_key": None,
        "target_type": None,
        "target_id": None,
        "action": "SYNTHETIC_INTERNAL_ACTION",
        "outcome": "SUCCEEDED",
        "new_snapshot": None,
    }
    return SimpleNamespace(**(values | changes))


def snapshot(**values):
    return {"schema_version": 1, "values": values}


class DescribeTests(SimpleTestCase):
    def describe(self, event):
        return activity_feed.describe(event, {"here": "Station"}, activity_feed._Known(), UTC)

    def test_an_unknown_action_says_nothing_of_its_code(self):
        found = self.describe(audit(new_snapshot=snapshot(location_id="here")))
        self.assertEqual(
            (found.description, found.details, found.actor),
            ("Inventory activity recorded", ("At Station",), "Unknown person"),
        )
        self.assertNotIn("SYNTHETIC", repr(found))

    def test_a_missing_or_malformed_record_is_left_out(self):
        for value in (
            None,
            [],
            "x",
            {"schema_version": 2, "values": {"location_id": "here"}},
            {"schema_version": 1, "values": []},
            snapshot(),
            snapshot(location_id=7),
            snapshot(location_id="elsewhere"),
            snapshot(lines="x"),
            snapshot(lines=[None, 3, {"location_id": ["here"]}]),
            snapshot(source_location_id="here"),
        ):
            with self.subTest(value=value):
                self.assertIsNone(self.describe(audit(new_snapshot=value)))

    def test_an_automated_task_is_named_as_one_without_its_key(self):
        found = self.describe(
            audit(
                service_identity="synthetic-worker",
                job_key="synthetic-job",
                new_snapshot=snapshot(location_id="here"),
            )
        )
        self.assertEqual(found.actor, "Automated task")
        self.assertNotIn("synthetic-", repr(found))

    def test_an_action_that_did_not_happen_is_not_told_as_if_it_had(self):
        found = self.describe(
            audit(
                action="INVENTORY_RECEIPT_POST",
                outcome="REFUSED",
                new_snapshot=snapshot(location_id="here"),
            )
        )
        self.assertEqual(
            (found.description, found.result), ("Attempted: stock received", "Not completed")
        )

    def test_the_report_permission_is_checked_before_any_audit_read(self):
        with (
            patch("cya.inventory.activity_feed.reports.available_reports", return_value={}),
            patch("cya.inventory.activity_feed.reports._user_activity_queryset") as query,
        ):
            self.assertEqual(activity_feed.page(object()), activity_feed.Page())
            self.assertEqual(activity_feed.preview(object()), activity_feed.Page())
        query.assert_not_called()


class FeedMixin:
    def feed(self, user=None, **kwargs):
        return activity_feed.page(user or self.admin, **kwargs).events

    def told(self, description, user=None):
        return [event for event in self.feed(user) if event.description.startswith(description)]

    def limited_viewer(self):
        """A person with the activity report who may see stock on the shelf only."""
        self.allow("inventory_settings")
        self.allow("view_stock", self.shelf)
        return self.supervisor


class WithdrawalActivityTests(FeedMixin, WithdrawalCase):
    def withdraw(self, *lines):
        withdrawal_id = self.wdraft(list(lines))
        self.submit(withdrawal_id)
        return withdrawal_id

    def test_a_withdrawal_reads_in_plain_words(self):
        group = self.stock(5, unit_cost="98765.4321")
        withdrawal_id = self.withdraw(self.wline(2, [self.pick(group, 2)]))
        (event,) = self.told("Stock issued")
        self.assertEqual(event.description, "Stock issued for training")
        self.assertEqual(len(event.details), 1)
        self.assertIn("Synthetic exam glove", event.details[0])
        self.assertIn(", 2 each at ", event.details[0])
        self.assertEqual(event.actor, User.objects.get(pk=self.admin.pk).display_name)
        for hidden in ("GLV-1", "98765", self.item_id, withdrawal_id, "INVENTORY_"):
            self.assertNotIn(hidden, repr(self.feed()))

    def test_only_lines_at_visible_locations_are_told(self):
        here = self.stock(5)
        there = self.stock(9, self.cabinet)
        self.withdraw(
            self.wline(7, [self.pick(there, 7)], self.cabinet),
            self.wline(2, [self.pick(here, 2)]),
        )
        viewer = self.limited_viewer()
        (event,) = self.told("Stock issued", viewer)
        self.assertEqual(len(event.details), 1)
        self.assertIn(", 2 each at ", event.details[0])
        self.assertNotIn("7 each", repr(event))

    def test_a_withdrawal_elsewhere_is_left_out(self):
        there = self.stock(9, self.cabinet)
        self.withdraw(self.wline(7, [self.pick(there, 7)], self.cabinet))
        self.assertEqual(self.told("Stock issued", self.limited_viewer()), [])

    def lot(self, name):
        self.post("RECEIPT", [self.line(self.shelf, 5, lot=name)])
        return self.group(lot=name)

    def test_long_documents_say_how_many_visible_lines_are_not_listed(self):
        groups = [self.lot(f"L{number}") for number in range(7)]
        self.withdraw(*[self.wline(1, [self.pick(group, 1)]) for group in groups])
        (event,) = self.told("Stock issued")
        self.assertEqual((len(event.details), event.details[-1]), (6, "and 2 more lines"))

    def test_holds_are_told_with_their_place(self):
        self.stock(5)
        common = {"target_kind": "ITEM", "item_id": self.item_id, "reason": "Synthetic reason"}
        self.invoke(holds.place_hold, scope="AGENCY", **common)
        self.invoke(holds.place_hold, scope="LOCATION", location_id=self.shelf, **common)
        found = [event.details[0] for event in self.told("Stock put on hold")]
        self.assertEqual(len(found), 2)
        self.assertNotIn("every location", found[0])
        self.assertTrue(found[1].endswith("at every location"))
        self.assertNotIn("Synthetic reason", repr(self.feed()))

    def test_search_and_pages(self):
        group = self.stock(50)
        for _ in range(3):
            self.withdraw(self.wline(1, [self.pick(group, 1)]))
        self.assertEqual(len(self.feed(query="  ISSUED for ")), 3)
        self.assertEqual(self.feed(query="nothing like this"), ())
        self.assertEqual(self.feed(query="INVENTORY_WITHDRAWAL_POST"), ())
        everything = self.feed()
        with patch.object(activity_feed, "PAGE_SIZE", 2):
            seen, start, until = [], 0, None
            while start is not None:
                found = activity_feed.page(self.admin, start=start, until=until)
                self.assertLessEqual(len(found.events), 2)
                seen.extend(found.events)
                start = found.next_start
                until = found.until
                # Work done while someone reads does not move the later pages.
                self.withdraw(self.wline(1, [self.pick(group, 1)]))
        self.assertEqual(tuple(seen), everything)

    def test_a_long_history_is_read_in_parts_and_never_makes_the_page_unavailable(self):
        group = self.stock(50)
        self.withdraw(self.wline(1, [self.pick(group, 1)]))
        with (
            patch.object(activity_feed, "SCAN_EVENTS", 3),
            patch.object(activity_feed, "BATCH_EVENTS", 2),
        ):
            found = activity_feed.page(self.admin, query="nothing like this")
            self.assertEqual((found.events, found.next_start), ((), 3))
            page = self.get("?q=nothing+like+this")
        self.assertContains(page, "Older activity has not been searched yet")
        self.assertContains(page, "?q=nothing%20like%20this&amp;start=3&amp;until=")

    def test_reading_more_events_takes_no_more_queries(self):
        group = self.stock(50)
        self.withdraw(self.wline(1, [self.pick(group, 1)]))
        with self.assertNumQueries(self.queries()):
            self.feed()
        before = self.queries()
        for _ in range(4):
            self.withdraw(self.wline(1, [self.pick(group, 1)]))
        self.assertEqual(self.queries(), before)

    def queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as found:
            self.feed()
        return len(found)

    def test_the_preview_leaves_out_drafts_and_background_work(self):
        group = self.stock(50)
        self.withdraw(self.wline(1, [self.pick(group, 1)]))
        self.wdraft([self.wline(1, [self.pick(group, 1)])])
        event = AuditEvent.objects.get(action="INVENTORY_WITHDRAWAL_POST")
        # A task that moved or held stock is stock work; a housekeeping job is not.
        for action in ("STOCK_HOLD_PLACE", "INVENTORY_SYNTHETIC_JOB"):
            AuditEvent.objects.create(
                organization=self.org,
                request_attempt_id=uuid4(),
                correlation_id=uuid4(),
                service_identity="synthetic.worker",
                job_key="synthetic-job",
                action=action,
                recorded_at=event.recorded_at - timedelta(minutes=1),
                outcome="SUCCEEDED",
                new_snapshot=snapshot(location_id=self.shelf),
            )
        found = activity_feed.preview(self.admin).events
        self.assertEqual(found[1].actor, "Automated task")
        everything = [event.description for event in activity_feed.page(self.admin).events]
        self.assertIn("Withdrawal draft started", everything)
        self.assertEqual(everything.count(activity_feed.UNKNOWN_ACTION), 1)
        self.assertEqual(
            [event.description for event in found],
            ["Stock issued for training", "Stock put on hold"],
        )

    def test_the_dashboard_says_when_it_did_not_look_far_enough(self):
        there = self.stock(50, self.cabinet)
        for _ in range(3):
            self.withdraw(self.wline(1, [self.pick(there, 1)], self.cabinet))
        viewer = self.limited_viewer()
        self.assertEqual(activity_feed.preview(viewer), activity_feed.Page())
        with patch.object(activity_feed, "PREVIEW_SCAN_EVENTS", 2):
            self.assertEqual(activity_feed.preview(viewer).next_start, 2)
            request = RequestFactory().get("/inventory/")
            request.cya_user = viewer
            with test_agency_modules({INVENTORY}):
                self.assertContains(home(request), "Open the list to look further back")

    def get(self, query="", user=None):
        request = RequestFactory().get(f"/inventory/activity/{query}")
        request.cya_user = user or self.admin
        with test_agency_modules({INVENTORY}):
            return activity_list(request)

    def test_the_page_shows_activity_and_ignores_a_bad_start(self):
        group = self.stock(5)
        self.withdraw(self.wline(2, [self.pick(group, 2)]))
        for query in ("", "?start=x", "?start=-4", "?start=99999999999999"):
            with self.subTest(query=query):
                self.assertContains(self.get(query), "Stock issued for training")
        self.assertContains(self.get("?q=%3Cb%3E"), "No activity to show for this search")

    def test_the_page_needs_the_report_permission(self):
        self.allow("view_stock", self.shelf)
        self.assertEqual(self.get(user=self.supervisor).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_ACTIVITY", outcome="DENIED", organization=self.org
            ).exists()
        )

    def test_the_page_is_absent_when_the_module_is_off(self):
        request = RequestFactory().get("/inventory/activity/")
        request.cya_user = self.admin
        with test_agency_modules(set()):
            self.assertNotEqual(activity_list(request).status_code, 200)


class TransferActivityTests(FeedMixin, TransferCase):
    def test_a_transfer_is_told_only_to_those_who_may_see_both_ends(self):
        group = self.stock(5)
        self.submit(self.tdraft([self.tline(3, [self.pick(group, 3)])]))
        (event,) = self.told("Stock transferred")
        self.assertIn(", 3 each from ", event.details[0])
        viewer = self.limited_viewer()
        self.assertEqual(self.told("Stock transferred", viewer), [])
        self.allow("view_stock", self.cabinet)
        self.assertEqual(len(self.told("Stock transferred", viewer)), 1)
