"""Emails about overdue checks and expiring dates of assets (SPEC MAL-1 to MAL-4, #843)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import DatabaseError, transaction
from django.urls import reverse

from cya.accounts.models import User
from cya.equipment_maintenance import check_alerts, facade
from cya.equipment_maintenance.models import EquipmentCheckAlert, EquipmentCheckAlertEvent
from cya.maintenance import assets, check_gate
from cya.maintenance.alerts import AlertReport
from cya.maintenance.check_policy import check_access
from cya.maintenance.tests.test_asset_states import StatesCase
from cya.notifications import commands, digests
from cya.notifications.models import NotificationDeliveryEvent, NotificationOutbox
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
from cya.testing.agency_case import other_agency


class Sender:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)


class AlertCase(StatesCase):
    def run_job(self, *when, **values):
        report = AlertReport()
        with self.at(*when):
            check_alerts.notify_check_alerts(self.org_id, report, **values)
        self.assertEqual(report.errors, 0)
        return report

    def events(self, **values):
        return EquipmentCheckAlertEvent.objects.filter(organization_id=self.org_id, **values)

    def told(self, asset_id, user=None):
        """The due times, or the days, that a person was told of, the earliest first."""
        return [
            alert.event.days if alert.event.due_at is None else alert.event.due_at
            for alert in EquipmentCheckAlert.objects.filter(
                event__asset_id=asset_id, recipient_user=user or self.admin
            )
            .select_related("event")
            .order_by("event__recorded_at", "event__due_at")
        ]

    def emails(self, asset_id, user=None):
        """The held emails about an asset, as the digest job reads them."""
        ids = EquipmentCheckAlert.objects.filter(event__asset_id=asset_id).values("outbox_id")
        rows = NotificationOutbox.objects.filter(pk__in=ids)
        return list(rows.filter(recipient_user=user) if user else rows)

    def visible(self, asset_id, user, *when):
        user.refresh_from_db()
        rows = self.emails(asset_id, user)
        with self.at(*when):
            found = facade.still_visible_many(rows, user)
        return [row.payload["state"] for row in rows if found[row.pk]]


class OverdueTests(AlertCase):
    def setUp(self):
        super().setUp()
        self.generate(0, 5, 30)

    def test_one_event_for_an_asset_and_due_time_only_to_those_with_manage_checks(self):
        self.assertEqual(self.run_job(0, 7).transitions, 0)  # due, and not yet overdue
        with self.at(0, 9):
            report = AlertReport()
            check_alerts.notify_check_alerts(self.org_id, report)
        # A second pass on the same day does nothing.
        self.assertEqual(report.transitions, 0)
        report = self.run_job(1, 5)
        self.assertEqual(report.transitions, self.events().count())
        self.assertEqual(self.told(self.asset_id), [self.when(0, 7)])
        recipients = set(
            EquipmentCheckAlert.objects.values_list("recipient_user_id", flat=True).distinct()
        )
        users = User.objects.filter(organization=self.org).select_related("organization")
        allowed = {user.pk for user in users if check_access(user).may("set_up_equipment_checks")}
        self.assertEqual(recipients, allowed)
        self.assertNotIn(self.crew.pk, recipients)
        self.assertEqual(self.run_job(1, 5, 30).transitions, 0)
        [row] = self.emails(self.asset_id, self.admin)
        self.assertEqual(
            (row.channel, row.payload["check_name"], row.payload["state"]),
            ("EMAIL", f"check due {self.first_day.isoformat()} 07:00", "overdue, 2 items left"),
        )
        self.assertIsNotNone(row.digest_due_at)
        self.assertEqual(row.deep_link, reverse("equipment-asset", args=[self.asset_id]))

    def test_the_next_day_is_a_new_event_and_the_old_one_is_not_told_again(self):
        self.run_job(0, 9)
        self.generate(1, 5, 30)
        self.run_job(1, 9)
        self.assertEqual(
            self.told(self.asset_id),
            [self.when(0, 7), self.when(1, 7)],
        )

    def test_what_was_done_since_is_left_out_when_the_email_is_sent(self):
        self.run_job(0, 9)
        self.assertEqual(self.visible(self.asset_id, self.admin, 0, 10), ["overdue, 2 items left"])
        self.check(0, 11)
        self.assertEqual(self.visible(self.asset_id, self.admin, 0, 12), ["overdue, 1 item left"])
        self.check(0, 13, pin=self.leads)
        self.assertEqual(self.visible(self.asset_id, self.admin, 0, 14), [])
        # The other assets of the same email are still told.
        self.assertEqual(len(self.visible(self.pumps[0], self.admin, 0, 14)), 1)

    def test_who_lost_the_permission_and_a_closed_gate_get_nothing(self):
        self.groups("SUPPLY_OFFICER", "view", "check_equipment", "manage_checks")
        self.run_job(0, 9)
        self.assertEqual(len(self.visible(self.asset_id, self.officer, 0, 10)), 1)
        with patch.object(check_gate, "_OPEN", False):
            self.assertEqual(self.visible(self.asset_id, self.officer, 0, 10), [])
        self.groups("SUPPLY_OFFICER", "view", "check_equipment")
        self.assertEqual(self.visible(self.asset_id, self.officer, 0, 10), [])

    def test_who_gains_the_permission_later_is_not_sent_earlier_events(self):
        self.run_job(0, 9)
        self.groups("SUPPLY_OFFICER", "view", "check_equipment", "manage_checks")
        self.run_job(1, 5)
        self.assertEqual(self.emails(self.asset_id, self.officer), [])

    def test_an_asset_out_of_use_has_no_event_and_its_held_email_is_dropped(self):
        self.set_status(self.pumps[0], assets.retire_equipment_asset, 0, 6)
        self.run_job(0, 9)
        self.assertEqual(self.told(self.pumps[0]), [])
        self.set_status(self.pumps[1], assets.retire_equipment_asset, 0, 10)
        self.assertEqual(self.visible(self.pumps[1], self.admin, 0, 11), [])

    def test_nothing_while_closed_without_the_module_or_of_another_agency(self):
        with patch.object(check_gate, "_OPEN", False):
            self.run_job(0, 9)
        with test_agency_modules({INVENTORY, VEHICLE_CHECKS}):
            self.run_job(0, 9)
        other, _user = other_agency()
        with self.at(0, 9):
            check_alerts.notify_check_alerts(str(other.pk), AlertReport())
        self.assertFalse(EquipmentCheckAlertEvent.objects.exists())

    def test_what_became_overdue_while_the_module_was_off_is_not_told(self):
        """AC-62(4)."""
        report = self.run_job(0, 10, resumed_at=self.when(0, 9))
        self.assertEqual(report.transitions, 0)
        self.assertEqual(report.baselined, self.events(outcome="BASELINE").count())
        self.assertGreater(report.baselined, 0)
        self.generate(1, 5, 30)
        report = self.run_job(1, 9, resumed_at=self.when(0, 9))
        self.assertEqual(report.baselined, 0)
        self.assertEqual(self.told(self.asset_id), [self.when(1, 7)])

    def test_a_person_may_turn_the_email_off(self):
        commands.set_preference(
            event_type=check_alerts.EVENT,
            channel="EMAIL",
            enabled=False,
            **self.context(self.admin),
        )
        self.run_job(0, 9)
        self.assertEqual(self.emails(self.asset_id, self.admin), [])
        self.assertTrue(self.events(asset_id=self.asset_id).exists())

    def test_the_digest_names_the_asset_the_check_and_what_is_left_now(self):
        self.run_job(0, 9)
        self.check(0, 11)
        self.check(0, 11, pin=self.pin(self.pumps[0]))
        sender = Sender()
        with self.at(1, 13):
            digests.send_digests(self.org_id, sender, base_url="https://cya.test")
        body = "\n".join(message.body for message in sender.sent)
        self.assertIn(
            f"check due {self.first_day.isoformat()} 07:00 — missed, 1 item not checked", body
        )
        self.assertNotIn("PUMP-7", body)
        self.assertIn("PUMP-8", body)
        [row] = self.emails(self.pumps[0], self.admin)
        self.assertEqual(
            NotificationDeliveryEvent.objects.get(outbox=row).error_code, "NOT_VISIBLE"
        )

    def test_a_check_that_nobody_did_is_told_after_the_next_window_opened(self):
        """EQC-9: it is missed from then on, for a daily check before the job and the email."""
        self.run_job(0, 5, 30)
        self.generate(1, 5, 30)
        self.run_job(1, 7, 5)
        self.assertEqual(self.told(self.asset_id), [self.when(0, 7)])
        # What is checked now counts for today, and yesterday's stays missed.
        self.check(1, 7, 30)
        self.assertEqual(
            self.visible(self.asset_id, self.admin, 1, 7, 45), ["missed, 2 items not checked"]
        )

    def test_after_a_long_stop_of_the_job_every_missed_check_is_told(self):
        self.run_job(0, 5, 30)
        days = range(10)
        for day in days[1:]:
            self.generate(day, 5, 30)
        self.run_job(9, 9)
        self.assertEqual(sorted(self.told(self.asset_id)), [self.when(day, 7) for day in days])

    def test_what_was_done_late_before_the_job_is_not_told(self):
        self.run_job(0, 5, 30)
        self.check(0, 11)
        self.check(0, 12, pin=self.leads)
        self.check(0, 12, pin=self.pin(self.pumps[0]))
        self.generate(1, 5, 30)
        self.run_job(1, 7, 5)
        self.assertEqual(self.told(self.asset_id), [])
        self.assertEqual(self.told(self.pumps[0]), [])
        self.assertEqual(self.told(self.pumps[1]), [self.when(0, 7)])

    def test_the_first_run_does_not_tell_of_earlier_days(self):
        self.generate(1, 5, 30)
        self.run_job(1, 9)
        self.assertEqual(self.told(self.asset_id), [self.when(1, 7)])

    def test_a_missed_check_from_before_the_module_was_off_is_not_told(self):
        self.run_job(0, 5, 30)
        self.generate(1, 5, 30)
        self.run_job(1, 7, 5, resumed_at=self.when(1, 5))
        self.assertEqual(self.told(self.asset_id), [])

    def test_an_asset_out_of_service_is_told_nothing_of_its_checks(self):
        self.run_job(0, 9)
        self.set_status(
            self.pumps[0], assets.set_equipment_asset_status, 0, 10, status="OUT_OF_SERVICE"
        )
        self.assertEqual(self.visible(self.pumps[0], self.admin, 0, 11), [])
        self.generate(1, 5, 30)
        self.run_job(1, 9)
        self.assertEqual(self.told(self.pumps[0]), [self.when(0, 7)])

    def test_an_error_is_reported_and_the_next_run_catches_up(self):
        report = AlertReport()
        target = "cya.equipment_maintenance.check_alerts.asset_states"
        with self.at(0, 9), patch(target, side_effect=DatabaseError("x")):
            check_alerts.notify_check_alerts(self.org_id, report)
        self.assertEqual((report.errors, self.events().count()), (1, 0))
        self.assertGreater(self.run_job(0, 10).transitions, 0)

    def test_the_daily_command_runs_this_pass(self):
        out = StringIO()
        with self.at(0, 9):
            call_command("notify_maintenance_due_alerts", stdout=out)
        self.assertTrue(self.events(asset_id=self.asset_id).exists())
        self.assertIn("errors=0", out.getvalue())

    def test_the_database_refuses_an_event_no_job_wrote_and_any_change(self):
        self.run_job(0, 9)
        event = self.events(asset_id=self.asset_id).get()
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.events().update(outcome="BASELINE")
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.events().delete()
        values = {
            "organization_id": self.org_id,
            "checklist_id": event.checklist_id,
            "asset_id": self.asset_id,
            "outcome": "SENT",
            "command_id": event.command_id,
            "recorded_at": event.recorded_at,
        }
        date = {"observed_date": self.first_day, "days": 7}
        for wrong in (
            {"due_at": event.due_at},  # told already
            {"due_at": self.when(3, 7), "recorded_at": self.when(3, 9)},  # not the job's instant
            {"due_at": self.when(3, 7), "asset_id": self.pumps[0]},  # of another asset
            {"due_at": self.when(3, 7), "days": 7},  # both kinds
            {"item_id": self.power["asset_item_id"], **date},  # an item that is no date
        ):
            with self.subTest(wrong), self.assertRaises(DatabaseError), transaction.atomic():
                EquipmentCheckAlertEvent.objects.create(**{**values, **wrong})


class DateTests(AlertCase):
    def setUp(self):
        super().setUp()
        self.flare = self.flares(0, 5)

    def dated(self, days, *when):
        observed = self.when(days, 12).date()
        with self.at(*when):
            self.record(self.pin(self.flare), observed_date=observed.isoformat())
        return observed

    def new(self, *when):
        """The days of the events about the asset that a run records."""
        known = set(self.events(asset_id=self.flare).values_list("pk", flat=True))
        self.run_job(*when)
        rows = self.events(asset_id=self.flare).exclude(pk__in=known)
        return list(rows.values_list("days", flat=True))

    def test_each_interval_and_the_end_are_told_once(self):
        observed = self.dated(31, 0, 6)
        for day, days in ((0, None), (1, 30), (2, None), (24, 7), (25, None), (31, None), (32, 0)):
            with self.subTest(day=day):
                self.assertEqual(self.new(day, 9), [] if days is None else [days])
        self.assertEqual(sorted(self.told(self.flare)), sorted((30, 7, 0)))
        states = {row.payload["state"] for row in self.emails(self.flare)}
        self.assertEqual(states, {f"expires {observed}", f"expired {observed}"})

    def test_a_new_date_ends_the_warning_and_starts_its_own(self):
        self.dated(20, 0, 6)
        self.run_job(0, 9)
        self.assertEqual(len(self.visible(self.flare, self.admin, 0, 10)), 1)
        self.dated(60, 0, 11)
        self.assertEqual(self.visible(self.flare, self.admin, 0, 12), [])
        self.assertEqual(self.new(1, 9), [])
        self.assertEqual(self.new(31, 9), [30])
