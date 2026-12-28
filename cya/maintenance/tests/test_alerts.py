"""Daily maintenance due-state alerts (SPEC MAL-1 to MAL-4, AC-62)."""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest import skipUnless
from unittest.mock import patch

from django.db import DatabaseError, transaction
from django.utils import timezone

from cya.authorization.backend import AuthorizationUnavailable
from cya.core.models import CommandReceipt
from cya.maintenance import alerts, home_panels, readings, rules, vehicles, work
from cya.maintenance.models import MaintenanceAlert, MaintenanceAlertEvent
from cya.maintenance.subjects import VEHICLE_SCOPE
from cya.maintenance.tests.test_rules import OIL, RuleCase, Start
from cya.maintenance.work import WorkText
from cya.notifications import digests
from cya.notifications.models import (
    NotificationOutbox,
    NotificationPref,
)
from cya.routing.modules import VEHICLE_MAINTENANCE, test_agency_modules
from cya.testing.installed import installed


@skipUnless(installed(VEHICLE_MAINTENANCE), "needs the vehicle_maintenance module")
class AlertTests(RuleCase):
    def setUp(self):
        super().setUp()
        self.rule_id = self.rule(OIL, Start(date(2026, 1, 31), odometer=Decimal("35000")))

    def at(self, day):
        return datetime(2026, 7, day, 12, tzinfo=UTC)

    @property
    def viewer_ids(self):
        return {self.officer.pk, self.admin.pk, self.supervisor.pk}

    def run_at(self, moment, *, resumed_at=None):
        with timezone.override("UTC"), patch("django.utils.timezone.now", return_value=moment):
            return alerts.notify_due_alerts(
                str(self.org.pk), VEHICLE_SCOPE, now=moment, resumed_at=resumed_at
            )

    def test_home_attention_is_visible_to_viewers_for_the_current_due_state_only(self):
        now = self.at(10)
        with (
            test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({VEHICLE_MAINTENANCE}),
        ):
            due_soon = home_panels.vehicle_attention(self.supervisor, now)
            denied = home_panels.vehicle_attention(self.crew, now)
            overdue = home_panels.vehicle_attention(
                self.supervisor, datetime(2026, 8, 1, 12, tzinfo=UTC)
            )

        self.assertEqual(due_soon["total"], 1)
        self.assertEqual(due_soon["rows"][0]["state"], "Due soon")
        self.assertEqual(due_soon["rows"][0]["vehicle"], self.medic1.display_name)
        self.assertFalse(denied["rows"])
        self.assertEqual(overdue["rows"][0]["state"], "Overdue")

    def test_home_attention_is_bounded_and_skipped_when_the_module_is_off(self):
        for index in range(11):
            self.rule(
                replace(OIL, name=f"Oil rule {index}"),
                Start(date(2026, 1, 31), odometer=Decimal("35000")),
            )
        with (
            test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({VEHICLE_MAINTENANCE}),
        ):
            attention = home_panels.vehicle_attention(self.supervisor, self.at(10))
        self.assertEqual(attention["total"], 12)
        self.assertEqual(len(attention["rows"]), home_panels.MAX_ATTENTION_ROWS)

        with (
            test_agency_modules(set(), agency_id=str(self.org.pk)),
            test_agency_modules(set()),
        ):
            skipped = home_panels.vehicle_attention(self.supervisor, self.at(10))
        self.assertEqual(skipped["rows"], ())
        self.assertEqual(skipped["total"], 0)

    def replace_rule_at(self, recorded_at, start):
        self.do(
            rules.end_rule,
            rule_id=self.rule_id,
            expected_revision=1,
            reason="Replace this rule for the alert test",
        )
        with patch("django.utils.timezone.now", return_value=recorded_at):
            self.rule_id = self.rule(OIL, start)
        return self.rule_id

    def test_each_due_state_is_recorded_once_and_overdue_is_a_separate_event(self):
        now = self.at(10)
        report = self.run_at(now)
        self.assertEqual(report.transitions, 1)
        self.assertEqual(MaintenanceAlertEvent.objects.count(), 1)
        event = MaintenanceAlertEvent.objects.get()
        self.assertEqual((event.stage, event.outcome), ("DUE_SOON", "SENT"))
        self.assertEqual(
            (event.module, event.subject_kind, str(event.subject_id)),
            (VEHICLE_SCOPE.module, VEHICLE_SCOPE.kind, str(self.medic1.pk)),
        )
        due_alerts = MaintenanceAlert.objects.filter(event=event)
        self.assertEqual(
            set(due_alerts.values_list("recipient_user_id", flat=True)),
            self.viewer_ids,
        )
        outbox = NotificationOutbox.objects.get(
            event_type=alerts.EVENT, recipient_user=self.officer
        )
        self.assertEqual(outbox.channel, "EMAIL")
        self.assertIsNotNone(outbox.digest_due_at)
        self.assertEqual(outbox.source_event_type, alerts.SOURCE)
        self.assertEqual(
            MaintenanceAlert.objects.get(event=event, recipient_user=self.officer).outbox_id,
            outbox.pk,
        )

        self.assertEqual(self.run_at(now).transitions, 0)
        self.assertEqual(self.run_at(datetime(2026, 7, 11, 12, tzinfo=UTC)).transitions, 0)

        overdue = self.run_at(datetime(2026, 8, 1, 12, tzinfo=UTC))
        self.assertEqual(overdue.transitions, 1)
        self.assertEqual(MaintenanceAlert.objects.filter(recipient_user=self.officer).count(), 2)
        self.assertEqual(
            set(MaintenanceAlertEvent.objects.values_list("stage", flat=True)),
            {"DUE_SOON", "OVERDUE"},
        )

    def test_database_refuses_an_alert_whose_subject_disagrees_with_its_rule(self):
        self.run_at(self.at(10))
        event = MaintenanceAlertEvent.objects.get()
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                MaintenanceAlertEvent.objects.create(
                    organization_id=self.org.pk,
                    module=event.module,
                    subject_kind=event.subject_kind,
                    subject_id=self.medic2.pk,
                    rule_id=event.rule_id,
                    cycle_key=event.cycle_key,
                    stage=event.stage,
                    outcome=event.outcome,
                    command=event.command,
                    recorded_at=event.recorded_at,
                )

    def test_module_resume_baselines_existing_due_state_without_backlog_email(self):
        resumed_at = datetime(2026, 7, 9, 12, tzinfo=UTC)
        self.replace_rule_at(
            datetime(2026, 7, 8, 12, tzinfo=UTC),
            Start(date(2026, 1, 31), odometer=Decimal("35000")),
        )
        first = self.run_at(self.at(10), resumed_at=resumed_at)
        self.assertEqual(first.baselined, 1)
        self.assertEqual(
            list(MaintenanceAlertEvent.objects.values_list("outcome", flat=True)), ["BASELINE"]
        )
        self.assertFalse(
            NotificationOutbox.objects.filter(
                event_type=alerts.EVENT, recipient_user=self.officer
            ).exists()
        )
        self.assertFalse(MaintenanceAlert.objects.filter(recipient_user=self.officer).exists())

        next_day = self.run_at(datetime(2026, 7, 11, 12, tzinfo=UTC), resumed_at=resumed_at)
        self.assertEqual(next_day.transitions, 0)
        self.assertEqual(MaintenanceAlert.objects.filter(recipient_user=self.officer).count(), 0)
        self.assertEqual(MaintenanceAlertEvent.objects.count(), 1)

    def test_transition_after_resume_is_not_lost_when_first_daily_run_is_delayed(self):
        resumed_at = datetime(2026, 6, 20, 12, tzinfo=UTC)
        report = self.run_at(self.at(10), resumed_at=resumed_at)
        self.assertEqual(report.baselined, 0)
        self.assertEqual(report.transitions, 1)
        event = MaintenanceAlertEvent.objects.get(rule_id=self.rule_id)
        self.assertEqual((event.stage, event.outcome), ("DUE_SOON", "SENT"))

    def test_resume_does_not_baseline_a_new_rule_and_still_sends_its_due_alert(self):
        resumed_at = self.at(9)
        now = self.at(10)
        self.replace_rule_at(
            now,
            Start(date(2026, 1, 31), odometer=Decimal("35000")),
        )

        report = self.run_at(now, resumed_at=resumed_at)
        event = MaintenanceAlertEvent.objects.get(rule_id=self.rule_id)
        self.assertEqual(report.baselined, 0)
        self.assertEqual((event.stage, event.outcome), ("DUE_SOON", "SENT"))
        self.assertEqual(
            set(
                MaintenanceAlert.objects.filter(event=event).values_list(
                    "recipient_user_id", flat=True
                )
            ),
            self.viewer_ids,
        )

    def test_non_due_rule_revision_does_not_start_another_alert_cycle(self):
        self.run_at(self.at(10))
        first = MaintenanceAlertEvent.objects.get(rule_id=self.rule_id)
        self.do(
            rules.change_rule,
            rule_id=self.rule_id,
            expected_revision=1,
            text=replace(OIL, name="Oil service"),
            start=Start(date(2026, 1, 31), odometer=Decimal("35000")),
        )

        next_report = self.run_at(datetime(2026, 7, 11, 12, tzinfo=UTC))

        self.assertEqual(next_report.transitions, 0)
        self.assertEqual(MaintenanceAlertEvent.objects.filter(rule_id=self.rule_id).count(), 1)
        self.assertEqual(
            MaintenanceAlertEvent.objects.get(rule_id=self.rule_id).cycle_key, first.cycle_key
        )

    def test_resume_baseline_does_not_hide_a_reading_recorded_after_resume(self):
        resumed_at = self.at(9)
        now = self.at(10)
        with patch("django.utils.timezone.now", return_value=now):
            self.do(
                readings.record_readings,
                vehicle_id=str(self.medic1.pk),
                readings={"odometer": (Decimal("39900"), "mi")},
                taken_at=now,
            )

        report = self.run_at(now, resumed_at=resumed_at)
        event = MaintenanceAlertEvent.objects.get(rule_id=self.rule_id)
        self.assertEqual(report.baselined, 0)
        self.assertEqual((event.stage, event.outcome), ("DUE_SOON", "SENT"))
        self.assertEqual(
            set(
                MaintenanceAlert.objects.filter(event=event).values_list(
                    "recipient_user_id", flat=True
                )
            ),
            self.viewer_ids,
        )

    def test_resume_baseline_does_not_record_work_created_after_resume(self):
        resumed_at = self.at(9)
        now = self.at(10)
        with patch("django.utils.timezone.now", return_value=now):
            self.do(
                work.post_work,
                vehicle_id=str(self.medic1.pk),
                text=WorkText(
                    kind="PREVENTIVE",
                    performed_at=now,
                    description="Oil and filter changed",
                    performed_by="Agency workshop",
                    rule_ids=(self.rule_id,),
                ),
            )

        report = self.run_at(now, resumed_at=resumed_at)
        self.assertEqual(report.baselined, 0)
        self.assertEqual(report.transitions, 0)
        self.assertFalse(MaintenanceAlertEvent.objects.exists())

    def test_backdated_usage_reading_does_not_start_a_due_email_transition(self):
        rule_recorded_at = datetime(2026, 1, 31, 12, tzinfo=UTC)
        recorded_at = datetime(2026, 5, 1, 12, tzinfo=UTC)
        rule_id = self.replace_rule_at(
            rule_recorded_at,
            Start(date(2026, 1, 31), odometer=Decimal("35000")),
        )
        with patch("django.utils.timezone.now", return_value=recorded_at):
            self.do(
                readings.record_readings,
                vehicle_id=str(self.medic1.pk),
                readings={"odometer": (Decimal("39900"), "mi")},
                taken_at=datetime(2026, 2, 1, 12, tzinfo=UTC),
                confirm=("odometer",),
            )

        item = next(
            item
            for item in alerts.due_items(self.org, at=recorded_at)
            if str(item.version.rule_id) == rule_id
        )
        self.assertEqual(item.state, "due_soon")
        self.run_at(recorded_at)
        suppressed = MaintenanceAlertEvent.objects.get(rule_id=rule_id, stage="DUE_SOON")
        self.assertEqual(suppressed.outcome, "BACKDATED")
        self.assertFalse(MaintenanceAlert.objects.filter(event=suppressed).exists())

        report = self.run_at(datetime(2026, 8, 1, 12, tzinfo=UTC))
        self.assertEqual(report.transitions, 1)
        overdue = MaintenanceAlertEvent.objects.get(rule_id=rule_id, stage="OVERDUE")
        self.assertEqual(overdue.outcome, "SENT")
        self.assertTrue(MaintenanceAlert.objects.filter(event=overdue).exists())

    def test_work_logged_a_day_late_does_not_suppress_a_due_stage_reached_months_later(self):
        rule_id = self.replace_rule_at(
            datetime(2026, 1, 31, 12, tzinfo=UTC),
            Start(date(2026, 1, 31)),
        )
        performed_at = datetime(2026, 3, 10, 12, tzinfo=UTC)
        recorded_at = datetime(2026, 3, 11, 12, tzinfo=UTC)
        with patch("django.utils.timezone.now", return_value=recorded_at):
            self.do(
                work.post_work,
                vehicle_id=str(self.medic1.pk),
                text=WorkText(
                    kind="PREVENTIVE",
                    performed_at=performed_at,
                    description="Oil and filter changed",
                    performed_by="Agency workshop",
                    rule_ids=(rule_id,),
                ),
            )

        self.assertEqual(self.run_at(recorded_at).transitions, 0)
        report = self.run_at(datetime(2026, 10, 1, 12, tzinfo=UTC))
        event = MaintenanceAlertEvent.objects.get(rule_id=rule_id, stage="OVERDUE")
        self.assertEqual(report.transitions, 1)
        self.assertEqual(event.outcome, "SENT")
        self.assertTrue(MaintenanceAlert.objects.filter(event=event).exists())

    def test_work_logged_after_its_due_stage_was_already_reached_is_backdated(self):
        rule_id = self.replace_rule_at(
            datetime(2026, 1, 31, 12, tzinfo=UTC),
            Start(date(2026, 1, 31)),
        )
        performed_at = datetime(2026, 1, 31, 12, tzinfo=UTC)
        recorded_at = datetime(2026, 8, 1, 12, tzinfo=UTC)
        with patch("django.utils.timezone.now", return_value=recorded_at):
            self.do(
                work.post_work,
                vehicle_id=str(self.medic1.pk),
                text=WorkText(
                    kind="PREVENTIVE",
                    performed_at=performed_at,
                    description="Oil and filter changed",
                    performed_by="Agency workshop",
                    rule_ids=(rule_id,),
                ),
            )

        self.run_at(recorded_at)
        event = MaintenanceAlertEvent.objects.get(rule_id=rule_id, stage="OVERDUE")
        self.assertEqual(event.outcome, "BACKDATED")
        self.assertFalse(MaintenanceAlert.objects.filter(event=event).exists())

    def test_late_reading_already_over_the_limit_is_backdated(self):
        rule_id = self.replace_rule_at(
            datetime(2026, 1, 31, 12, tzinfo=UTC),
            Start(date(2026, 1, 31), odometer=Decimal("35000")),
        )
        recorded_at = datetime(2026, 5, 1, 12, tzinfo=UTC)
        with patch("django.utils.timezone.now", return_value=recorded_at):
            self.do(
                readings.record_readings,
                vehicle_id=str(self.medic1.pk),
                readings={"odometer": (Decimal("41000"), "mi")},
                taken_at=datetime(2026, 2, 1, 12, tzinfo=UTC),
                confirm=("odometer",),
            )

        self.run_at(recorded_at)
        event = MaintenanceAlertEvent.objects.get(rule_id=rule_id, stage="OVERDUE")
        self.assertEqual(event.outcome, "BACKDATED")
        self.assertFalse(MaintenanceAlert.objects.filter(event=event).exists())

    def test_normal_reading_after_backdated_reading_sends_the_new_stage(self):
        rule_id = self.replace_rule_at(
            datetime(2026, 1, 31, 12, tzinfo=UTC),
            Start(date(2026, 1, 31), odometer=Decimal("35000")),
        )
        late_recorded_at = datetime(2026, 5, 1, 12, tzinfo=UTC)
        with patch("django.utils.timezone.now", return_value=late_recorded_at):
            self.do(
                readings.record_readings,
                vehicle_id=str(self.medic1.pk),
                readings={"odometer": (Decimal("39900"), "mi")},
                taken_at=datetime(2026, 2, 1, 12, tzinfo=UTC),
                confirm=("odometer",),
            )

        ordinary_recorded_at = datetime(2026, 5, 2, 12, tzinfo=UTC)
        with patch("django.utils.timezone.now", return_value=ordinary_recorded_at):
            self.do(
                readings.record_readings,
                vehicle_id=str(self.medic1.pk),
                readings={"odometer": (Decimal("41000"), "mi")},
                taken_at=ordinary_recorded_at,
                confirm=("odometer",),
            )

        self.run_at(ordinary_recorded_at)
        event = MaintenanceAlertEvent.objects.get(rule_id=rule_id, stage="OVERDUE")
        self.assertEqual(event.outcome, "SENT")
        self.assertTrue(MaintenanceAlert.objects.filter(event=event).exists())

    def test_reading_history_change_check_can_be_limited_to_the_relevant_meter(self):
        recorded_at = self.at(10)
        with patch("django.utils.timezone.now", return_value=recorded_at):
            self.do(
                readings.record_readings,
                vehicle_id=str(self.medic1.pk),
                readings={"odometer": (Decimal("39900"), "mi")},
                taken_at=recorded_at,
            )

        self.assertEqual(
            vehicles.reading_changes_after(
                str(self.org.pk), [str(self.medic1.pk)], self.at(9), kind="odometer"
            ),
            {str(self.medic1.pk)},
        )
        self.assertEqual(
            vehicles.reading_changes_after(
                str(self.org.pk), [str(self.medic1.pk)], self.at(9), kind="hours"
            ),
            set(),
        )

    def test_email_opt_out_suppresses_the_transition_and_module_off_skips_the_job(self):
        NotificationPref.objects.create(
            organization=self.org,
            user=self.officer,
            event_type=alerts.EVENT,
            channel="EMAIL",
            enabled=False,
        )
        report = self.run_at(self.at(10))
        self.assertEqual(report.transitions, 1)
        self.assertFalse(
            NotificationOutbox.objects.filter(
                event_type=alerts.EVENT, recipient_user=self.officer
            ).exists()
        )
        self.assertFalse(MaintenanceAlert.objects.filter(recipient_user=self.officer).exists())
        self.assertEqual(
            set(
                NotificationOutbox.objects.filter(event_type=alerts.EVENT).values_list(
                    "recipient_user_id", flat=True
                )
            ),
            {self.admin.pk, self.supervisor.pk},
        )
        self.assertEqual(
            set(MaintenanceAlert.objects.values_list("recipient_user_id", flat=True)),
            {self.admin.pk, self.supervisor.pk},
        )
        self.assertEqual(MaintenanceAlertEvent.objects.get().outcome, "SENT")

        with test_agency_modules(set(), agency_id=str(self.org.pk)):
            skipped = alerts.notify_due_alerts(str(self.org.pk), VEHICLE_SCOPE, now=self.at(11))
        self.assertEqual(skipped.transitions, 0)
        self.assertEqual(MaintenanceAlertEvent.objects.count(), 1)

    def test_digest_visibility_is_rechecked_after_view_access_is_removed(self):
        self.run_at(self.at(10))
        row = NotificationOutbox.objects.get(event_type=alerts.EVENT, recipient_user=self.officer)
        with patch("django.utils.timezone.now", return_value=self.at(10)):
            self.assertTrue(alerts.still_visible(row, self.officer))
        self.set_groups(VEHICLE_MAINTENANCE, "VEHICLE_OFFICER")
        with patch("django.utils.timezone.now", return_value=self.at(10)):
            self.assertFalse(alerts.still_visible(row, self.officer))

    def test_digest_batch_visibility_rechecks_all_rows_with_one_due_projection(self):
        self.rule(OIL, Start(date(2026, 1, 31), odometer=Decimal("35000")), self.medic2)
        self.run_at(self.at(10))
        rows = list(
            NotificationOutbox.objects.filter(
                event_type=alerts.EVENT,
                recipient_user=self.officer,
            ).order_by("id")
        )

        self.assertEqual(len(rows), 2)
        with patch("django.utils.timezone.now", return_value=self.at(10)):
            self.assertEqual(
                digests._visibility_results(rows, self.officer), {row.pk: True for row in rows}
            )

    def test_user_without_current_view_permission_is_not_a_recipient(self):
        no_view = self.make_user("without-view")
        recipients = alerts._view_recipients(str(self.org.pk), VEHICLE_SCOPE.module)
        self.assertIn(str(self.officer.pk), recipients)
        self.assertNotIn(str(no_view.pk), recipients)

    def test_view_recipients_include_each_current_module_view_user(self):
        recipients = set(alerts._view_recipients(str(self.org.pk), VEHICLE_SCOPE.module))
        self.assertEqual(recipients, {str(user_id) for user_id in self.viewer_ids})

    def test_unavailable_authorization_rolls_back_and_the_daily_job_can_retry(self):
        operation_id = alerts._operation(
            str(self.org.pk),
            '["DAILY","vehicle_maintenance","vehicle","2026-07-10"]',
        )
        with patch(
            "cya.maintenance.alerts._view_recipients",
            side_effect=AuthorizationUnavailable("authorization backend unavailable"),
        ):
            failed = self.run_at(self.at(10))

        self.assertEqual(failed.errors, 1)
        self.assertFalse(
            CommandReceipt.objects.filter(organization=self.org, operation_id=operation_id).exists()
        )
        self.assertFalse(MaintenanceAlert.objects.exists())
        self.assertFalse(MaintenanceAlertEvent.objects.exists())
        self.assertFalse(NotificationOutbox.objects.filter(event_type=alerts.EVENT).exists())

        retried = self.run_at(self.at(10))
        self.assertEqual(retried.errors, 0)
        self.assertEqual(retried.transitions, 1)
        self.assertTrue(
            CommandReceipt.objects.filter(organization=self.org, operation_id=operation_id).exists()
        )

    def test_no_configured_recipients_defaults_to_all_current_view_users(self):
        self.assertIn(
            str(self.officer.pk), alerts._view_recipients(str(self.org.pk), VEHICLE_SCOPE.module)
        )

        report = self.run_at(self.at(10))
        self.assertEqual(report.transitions, 1)
        self.assertGreater(report.notifications, 0)
        self.assertTrue(NotificationOutbox.objects.filter(event_type=alerts.EVENT).exists())

    def test_ending_a_rule_does_not_create_another_due_event(self):
        now = self.at(10)
        self.run_at(now)
        self.assertEqual(MaintenanceAlertEvent.objects.filter(rule_id=self.rule_id).count(), 1)

        self.do(
            rules.end_rule,
            rule_id=self.rule_id,
            expected_revision=1,
            reason="No longer maintained",
        )
        self.run_at(datetime(2026, 7, 11, 12, tzinfo=UTC))
        self.assertEqual(MaintenanceAlertEvent.objects.filter(rule_id=self.rule_id).count(), 1)

    def test_due_soon_email_is_dropped_when_the_rule_is_overdue_at_delivery(self):
        self.run_at(self.at(10))
        due_soon = NotificationOutbox.objects.get(
            event_type=alerts.EVENT, recipient_user=self.officer
        )
        overdue_at = datetime(2026, 8, 1, 12, tzinfo=UTC)
        with patch("django.utils.timezone.now", return_value=overdue_at):
            self.assertFalse(alerts.still_visible(due_soon, self.officer))

        self.run_at(overdue_at)
        overdue = NotificationOutbox.objects.exclude(pk=due_soon.pk).get(
            event_type=alerts.EVENT, recipient_user=self.officer
        )
        self.assertEqual(overdue.payload["state"], "overdue")
        with patch("django.utils.timezone.now", return_value=overdue_at):
            self.assertTrue(alerts.still_visible(overdue, self.officer))
        self.assertEqual(
            alerts.still_visible_many([due_soon, overdue], self.officer),
            {due_soon.pk: False, overdue.pk: True},
        )
