"""Alerts for inventory conditions no command records (SPEC IRP-1, IAZ-5, INVM-5, PROP-10; issue
#602 part B): one alert when a condition begins, none while it lasts, another when it returns."""

import datetime
import io
from unittest import mock

from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import condition_notices, notices, property_audits, stock, thresholds
from cya.inventory.condition_notices import EVENTS, notify_conditions
from cya.inventory.models import (
    ALERT_KINDS,
    InventoryAlertState,
    InventoryCountLine,
    StockBalance,
)
from cya.inventory.tests.test_count_reconciliation import ReconciliationCase
from cya.inventory.tests.test_ledger import LATER
from cya.inventory.tests.test_notifications import NoticeMixin, inventory_on
from cya.inventory.tests.test_property_audits import AuditCase
from cya.inventory.tests.test_thresholds import ThresholdCase
from cya.notifications import inbox
from cya.notifications.models import NotificationOutbox

BELOW = "inventory.stock_below_minimum"
ABOVE = "inventory.stock_above_maximum"
WARNING = "inventory.expiry_warning"
EXPIRED = "inventory.stock_expired"
DUE = "inventory.property_audit_due"
OVERDUE = "inventory.property_audit_overdue"
REVIEW = "inventory.count_awaiting_review"


class ConditionMixin(NoticeMixin):
    def run_pass(self, **kwargs):
        with inventory_on(self.org):
            return notify_conditions(str(self.org.pk), **kwargs)

    def sent(self, event, user=None):
        """How many in-app alerts of ``event`` the user has had."""
        return NotificationOutbox.objects.filter(
            organization=self.org,
            event_type=event,
            channel="IN_APP",
            recipient_user=user or self.supervisor,
        ).count()

    def state(self, kind):
        return InventoryAlertState.objects.get(organization=self.org, kind=kind)


class ThresholdAlertTests(ConditionMixin, ThresholdCase):
    def setUp(self):
        super().setUp()
        self.allow("manage_stock", self.shelf)
        self.allow("view_stock", self.shelf)

    def test_an_alert_is_sent_once_while_the_condition_lasts_and_again_when_it_returns(self):
        threshold_id = self.put(minimum=5)["threshold_id"]
        self.assertEqual(self.run_pass().notified, 1)
        row = self.notices(BELOW)[str(self.supervisor.pk)]
        self.assertEqual(row.deep_link, f"/inventory/thresholds/{threshold_id}/")
        self.assertEqual(
            row.payload,
            {"threshold_id": threshold_id, "item_id": self.item_id, "location_id": self.shelf},
        )
        self.assertEqual(self.notices(BELOW, "EMAIL").keys(), self.notices(BELOW).keys())
        self.assertEqual(self.run_pass().notified, 0)
        self.receive(self.shelf, 9)
        report = self.run_pass()
        self.assertEqual((report.notified, report.cleared), (0, 1))
        state = self.state("STOCK_BELOW_MINIMUM")
        self.assertEqual((state.state, state.fingerprint, state.revision), ("INACTIVE", "", 2))
        self.post("WITHDRAWAL", [self.line(self.shelf, 7)])
        self.assertEqual(self.run_pass().notified, 1)
        self.assertEqual(self.sent(BELOW), 2)
        self.assertEqual(self.state("STOCK_BELOW_MINIMUM").revision, 3)

    def test_going_straight_from_below_to_above_and_back_alerts_each_time(self):
        self.put(minimum=2, maximum=4)
        self.run_pass()
        self.receive(self.shelf, 9)
        report = self.run_pass()
        self.assertEqual((report.notified, report.cleared), (1, 1))
        self.assertEqual(self.state("STOCK_BELOW_MINIMUM").state, "INACTIVE")
        self.assertEqual(self.state("STOCK_ABOVE_MAXIMUM").state, "ACTIVE")
        self.post("WITHDRAWAL", [self.line(self.shelf, 8)])
        report = self.run_pass()
        self.assertEqual((report.notified, report.cleared), (1, 1))
        self.assertEqual((self.sent(BELOW), self.sent(ABOVE)), (2, 1))

    def test_within_levels_below_target_and_cleared_thresholds_send_nothing(self):
        body = self.put(minimum=None, target=5)
        self.assertEqual(self.run_pass().notified, 0)
        self.put(minimum=5, revision=body["revision"])
        self.run_pass()
        self.invoke(
            thresholds.clear_threshold, threshold_id=body["threshold_id"], revision=2, reason=""
        )
        self.assertEqual(self.run_pass().cleared, 1)
        self.assertEqual(self.sent(BELOW), 1)

    def test_only_those_who_may_see_the_threshold_are_told(self):
        self.allow("manage_stock", self.cabinet, role="SUPPLY_OFFICER")
        self.allow("view_stock", self.cabinet, role="SUPPLY_OFFICER")
        officer = self.make_user("officer")
        self.grant(officer, "SUPPLY_OFFICER")
        self.target(BELOW, "USER", self.crew.pk)
        self.put(minimum=5)
        self.run_pass()
        told = self.notices(BELOW)
        self.assertIn(str(self.supervisor.pk), told)
        self.assertNotIn(str(officer.pk), told)
        self.assertNotIn(str(self.crew.pk), told)
        # An agency threshold is seen with view stock at the agency root only.
        self.put(scope="AGENCY", minimum=5)
        self.run_pass()
        self.assertEqual(self.sent(BELOW), 1)
        self.assertEqual(self.sent(BELOW, self.admin), 2)

    def test_an_alert_stops_showing_once_the_recipient_loses_access(self):
        self.put(minimum=5)
        self.run_pass()
        user = User.objects.get(pk=self.supervisor.pk)
        with inventory_on(self.org):
            self.assertEqual([i["event_type"] for i in inbox.inbox(user)["items"]], [BELOW])
            self.set_effect("manage_stock", self.shelf, "NONE")
            self.set_effect("view_stock", self.shelf, "NONE")
            self.assertEqual(inbox.inbox(user)["items"], [])

    def test_a_daily_email_waits_and_the_in_app_alert_does_not(self):
        self.preference(self.supervisor, BELOW, frequency="DAILY")
        self.put(minimum=5)
        self.run_pass()
        user_id = str(self.supervisor.pk)
        self.assertIsNotNone(self.notices(BELOW, "EMAIL")[user_id].digest_due_at)
        self.assertIsNone(self.notices(BELOW)[user_id].digest_due_at)

    def test_each_beginning_is_audited_with_its_notices_or_not_at_all(self):
        self.put(minimum=5)
        with mock.patch.object(notices, "notify_inventory", side_effect=DatabaseError("synthetic")):
            report = self.run_pass()
        self.assertEqual((report.notified, report.errors), (0, 1))
        self.assertFalse(InventoryAlertState.objects.exists())
        self.assertEqual(self.run_pass().notified, 1)
        event = AuditEvent.objects.get(action=condition_notices.COMMAND, outcome="SUCCEEDED")
        self.assertEqual(
            (event.actor_user_id, event.service_identity), (None, condition_notices.SERVICE)
        )
        self.assertEqual(event.new_snapshot["values"]["condition"], "STOCK_BELOW_MINIMUM")

    def test_the_limit_leaves_the_rest_for_the_next_pass(self):
        self.put(minimum=5)
        self.put(minimum=5, location_id=self.cabinet)
        report = self.run_pass(limit=1)
        self.assertEqual((report.notified, report.waiting), (1, 1))
        report = self.run_pass(limit=1)
        self.assertEqual((report.notified, report.waiting), (1, 0))
        for limit in (0, 501, True, "5"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.run_pass(limit=limit)

    def test_nothing_is_sent_for_the_time_inventory_was_off(self):
        self.put(minimum=5)
        resumed_at = timezone.now()
        report = self.run_pass(resumed_at=resumed_at)
        self.assertEqual((report.notified, report.baselined), (0, 1))
        self.assertEqual(self.run_pass(resumed_at=resumed_at).notified, 0)
        self.assertEqual(self.sent(BELOW), 0)
        # What begins afterwards is alerted, and so is the same condition when it returns.
        self.put(minimum=5, location_id=self.cabinet)
        self.assertEqual(self.run_pass(resumed_at=resumed_at).notified, 1)
        self.receive(self.shelf, 9)
        self.run_pass(resumed_at=resumed_at)
        self.post("WITHDRAWAL", [self.line(self.shelf, 7)])
        self.assertEqual(self.run_pass(resumed_at=resumed_at).notified, 1)
        # A later interruption has its own baseline.
        self.put(minimum=5, scope="AGENCY")
        report = self.run_pass(resumed_at=timezone.now())
        self.assertEqual((report.notified, report.baselined), (0, 1))

    def test_a_group_that_cannot_be_read_keeps_its_states_and_the_others_still_run(self):
        self.put(minimum=5)
        self.run_pass()
        self.receive(self.shelf, 1)
        expired = datetime.datetime.fromisoformat(f"{LATER}T18:00:00+00:00")
        expired += datetime.timedelta(days=1)
        with mock.patch.object(thresholds, "MAX_THRESHOLDS", 0):
            report = self.run_pass(now=expired)
        self.assertEqual((report.errors, report.notified, report.cleared), (1, 1, 0))
        self.assertEqual(self.state("STOCK_BELOW_MINIMUM").state, "ACTIVE")

    def test_a_state_another_pass_changed_meanwhile_is_not_ended(self):
        self.put(minimum=5)
        self.run_pass()
        seen = self.state("STOCK_BELOW_MINIMUM")
        self.receive(self.shelf, 9)
        self.run_pass()
        self.post("WITHDRAWAL", [self.line(self.shelf, 7)])
        self.run_pass()
        with inventory_on(self.org):
            # Ending what an earlier pass already ended replays that pass's command.
            condition_notices._clear(str(self.org.pk), condition_notices.GROUPS[0], [seen])
            seen.revision = 2
            with self.assertRaises(CommandRefused):
                condition_notices._clear(str(self.org.pk), condition_notices.GROUPS[0], [seen])
        state = self.state("STOCK_BELOW_MINIMUM")
        self.assertEqual((state.state, state.revision), ("ACTIVE", 3))

    def test_another_agency_is_neither_read_nor_told(self):
        other = Organization.objects.create(name="Synthetic other agency", station_zone="UTC")
        self.put(minimum=5)
        self.assertEqual(notify_conditions(str(other.pk)).notified, 0)
        self.assertFalse(InventoryAlertState.objects.filter(organization=other).exists())

    def test_the_command_reports_each_agency_and_fails_on_an_error(self):
        self.put(minimum=5)
        output = io.StringIO()
        with inventory_on(self.org):
            call_command("notify_inventory_conditions", stdout=output)
        self.assertIn(f"{self.org.pk}: notified=1 updated=0 cleared=0", output.getvalue())
        with (
            inventory_on(self.org),
            mock.patch.object(thresholds, "MAX_THRESHOLDS", 0),
            self.assertRaises(CommandError),
        ):
            call_command("notify_inventory_conditions", stdout=io.StringIO())

    def test_the_database_lets_only_the_running_job_write_a_state(self):
        self.put(minimum=5)
        self.run_pass()
        for statement in (
            "UPDATE inventory_alert_state SET state='INACTIVE', fingerprint='', revision=2",
            "DELETE FROM inventory_alert_state",
            "INSERT INTO inventory_alert_state (id, organization_id, kind, subject_key, state, "
            "fingerprint, revision, since, command_id) SELECT UUID(), organization_id, kind, "
            "'other', state, fingerprint, 1, since, command_id FROM inventory_alert_state",
        ):
            with (
                self.subTest(statement=statement[:6]),
                self.assertRaises(DatabaseError),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(statement)

    def test_every_kind_has_an_event_and_a_permission(self):
        self.assertEqual(set(EVENTS), set(ALERT_KINDS))
        self.assertEqual(
            {kind for group in condition_notices.GROUPS for kind in group.kinds}, set(ALERT_KINDS)
        )
        self.assertLessEqual(set(EVENTS.values()), set(notices.PERMISSIONS))


class ExpiryAlertTests(ConditionMixin, ThresholdCase):
    def setUp(self):
        super().setUp()
        self.allow("manage_stock", self.shelf)
        self.allow("view_stock", self.shelf)
        self.receive(self.shelf, 3)
        self.balance_row = StockBalance.objects.get(location_id=self.shelf)

    def at(self, days_left):
        day = datetime.date.fromisoformat(LATER) - datetime.timedelta(days=days_left)
        return datetime.datetime.combine(day, datetime.time(18), tzinfo=datetime.UTC)

    def test_each_interval_and_then_expired_stock_is_alerted_once(self):
        with mock.patch.object(stock, "warning_intervals", return_value=(30, 7)):
            self.assertEqual(self.run_pass(now=self.at(31)).notified, 0)
            self.assertEqual(self.run_pass(now=self.at(30)).notified, 1)
            self.assertEqual(self.run_pass(now=self.at(20)).notified, 0)
            self.assertEqual(self.run_pass(now=self.at(7)).notified, 1)
            self.assertEqual(self.run_pass(now=self.at(0)).notified, 0)
            self.assertEqual(self.run_pass(now=self.at(-1)).notified, 1)
            self.assertEqual(self.run_pass(now=self.at(-9)).notified, 0)
        self.assertEqual((self.sent(WARNING), self.sent(EXPIRED)), (2, 1))
        row = self.notices(EXPIRED)[str(self.supervisor.pk)]
        self.assertEqual(
            row.deep_link, f"/inventory/stock/?location={self.shelf}&item={self.item_id}"
        )
        self.assertEqual(row.payload["expires_on"], LATER)

    def test_used_up_stock_ends_its_alert(self):
        self.run_pass(now=self.at(-1))
        self.post(
            "DISPOSITION", [self.line(self.shelf, 3)], reason="Synthetic expired stock removed"
        )
        report = self.run_pass(now=self.at(-1))
        self.assertEqual((report.cleared, report.notified), (1, 0))


class AuditAlertTests(ConditionMixin, AuditCase):
    def schedule(self, **scope):
        return self.invoke(
            property_audits.set_schedule,
            scope=scope,
            interval_unit="MONTHS",
            interval_count=1,
            anchor_on="2027-03-10",
        ).body["schedule_id"]

    def on(self, day):
        return datetime.datetime(2027, 3, day, 18, tzinfo=datetime.UTC)

    def test_a_due_then_overdue_audit_is_alerted_once_each_until_it_is_opened(self):
        schedule_id = self.schedule(home_location_id=self.station)
        self.assertEqual(self.run_pass(now=self.on(9)).notified, 0)
        self.assertEqual(self.run_pass(now=self.on(10)).notified, 1)
        self.assertEqual(self.run_pass(now=self.on(10)).notified, 0)
        report = self.run_pass(now=self.on(11))
        self.assertEqual((report.notified, report.cleared), (1, 1))
        self.assertEqual(self.run_pass(now=self.on(20)).notified, 0)
        row = self.notices(OVERDUE)[str(self.admin.pk)]
        self.assertEqual(row.payload, {"schedule_id": schedule_id, "due_on": "2027-03-10"})
        self.assertEqual(row.deep_link, "/inventory/property-audits/schedules/")
        self.assertEqual(self.sent(DUE, self.admin), 1)
        self.open(schedule_id=schedule_id)
        report = self.run_pass(now=self.on(20))
        self.assertEqual((report.notified, report.cleared), (0, 1))

    def test_a_stopped_schedule_ends_its_alert_and_a_viewer_without_property_gets_none(self):
        schedule_id = self.schedule(home_location_id=self.station)
        self.target(OVERDUE, "USER", self.crew.pk)
        self.run_pass(now=self.on(20))
        self.assertEqual(self.sent(OVERDUE, self.crew), 0)
        self.invoke(property_audits.stop_schedule, schedule_id=schedule_id, revision=1)
        self.assertEqual(self.run_pass(now=self.on(20)).cleared, 1)


class CountReviewAlertTests(ConditionMixin, ReconciliationCase):
    def setUp(self):
        super().setUp()
        self.allow("manage_stock", self.shelf)
        self.allow("view_stock", self.shelf)
        self.stock(10)

    def backdate(self, line_id, quantity=1):
        line = InventoryCountLine.objects.get(pk=line_id)
        self.post(
            "RECEIPT",
            [self.line(self.shelf, quantity)],
            effective_at=line.counted_at - datetime.timedelta(seconds=1),
            reason="Synthetic paper receipt entered late",
        )

    def test_a_reconciled_count_is_alerted_when_its_expected_quantity_changes(self):
        spot = self.spot(8)
        before = self.sent(REVIEW)  # finishing the count told them already
        self.assertEqual(self.run_pass().notified, 0)  # not reconciled yet
        self.reconcile(spot["count_id"])
        self.assertEqual(self.run_pass().notified, 0)
        self.stock(4)  # effective now, after the count
        self.assertEqual(self.run_pass().notified, 0)
        self.backdate(spot["line_id"])
        self.assertEqual(self.run_pass().notified, 1)
        self.assertEqual(self.run_pass().notified, 0)
        self.assertEqual(self.sent(REVIEW), before + 1)
        row = NotificationOutbox.objects.get(
            event_type=REVIEW,
            channel="IN_APP",
            recipient_user=self.supervisor,
            source_event_type=notices.ALERT_SOURCE,
        )
        self.assertEqual(row.deep_link, f"/inventory/counts/{spot['count_id']}/")
        self.assertEqual(row.payload["review_count"], 1)
        self.reconcile(spot["count_id"])
        self.assertEqual(self.run_pass().cleared, 1)
        self.backdate(spot["line_id"])
        self.assertEqual(self.run_pass().notified, 1)
        self.assertEqual(self.sent(REVIEW), before + 2)

    def test_other_changed_lines_update_the_state_without_another_alert(self):
        spot = self.spot(8)
        self.reconcile(spot["count_id"])
        self.backdate(spot["line_id"])
        self.run_pass()
        first = self.state("COUNT_REVIEW")
        sent = self.sent(REVIEW)
        real = condition_notices._count_conditions

        def wider(org, today):
            for found in real(org, today):
                yield condition_notices._condition(
                    found.kind, found.subject_key, found.location_id, found.payload, ["a", "b"]
                )

        groups = tuple(
            condition_notices.Group(group.name, group.kinds, wider)
            if group.name == "COUNTS"
            else group
            for group in condition_notices.GROUPS
        )
        with mock.patch.object(condition_notices, "GROUPS", groups):
            report = self.run_pass()
        self.assertEqual((report.notified, report.updated), (0, 1))
        second = self.state("COUNT_REVIEW")
        self.assertEqual((second.state, second.since), ("ACTIVE", first.since))
        self.assertNotEqual(second.fingerprint, first.fingerprint)
        self.assertEqual(self.sent(REVIEW), sent)
