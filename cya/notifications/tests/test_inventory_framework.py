"""The notification framework for inventory events (SPEC IRP-1, NOT-1, NOT-4, NOT-6; issue #602).

Named recipients (notification_recipient_target), the email frequency of a preference, held
digest emails and the digest job. The producers and their visibility checks are tested in
cya/inventory/tests/test_notifications.py.
"""

from datetime import UTC, datetime, timedelta
from unittest import mock
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db import DatabaseError, transaction
from django.test import SimpleTestCase
from django.urls import reverse

from cya.core.audit_commands import CommandDenied
from cya.core.models import CommandReceipt
from cya.inspections.tests.test_crew_ui import CrewUiCase
from cya.notifications import commands, delivery, digests, inbox, recipients
from cya.notifications.enqueue import digest_due
from cya.notifications.models import (
    NotificationDeliveryEvent,
    NotificationPref,
    NotificationRecipientTarget,
)
from cya.notifications.rules import NotificationError
from cya.notifications.tests.support import NotificationCase
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, VEHICLE_MAINTENANCE, test_agency_modules
from cya.testing.installed import requires_module
from cya.testing.notifications import StubSender, transient
from cya.view_as.routes import READABLE, READABLE_WHILE_OFFBOARDING, ROUTE_MARKS

HOLD = "inventory.hold_placed"
VEHICLE = "vehicle.status_changed"
VISIBLE = "cya.inventory.facade.still_visible"


class DigestDueTests(SimpleTestCase):
    zone = ZoneInfo("America/New_York")

    def local(self, *parts):
        return datetime(*parts, tzinfo=self.zone)

    def test_a_daily_digest_is_due_at_the_next_seven_local(self):
        before = self.local(2026, 12, 17, 6, 59)  # a Thursday
        self.assertEqual(digest_due(before, self.zone, "DAILY"), self.local(2026, 12, 17, 7))
        at = self.local(2026, 12, 17, 7)
        self.assertEqual(digest_due(at, self.zone, "DAILY"), self.local(2026, 12, 18, 7))
        self.assertEqual(
            digest_due(at.astimezone(UTC), self.zone, "DAILY"), self.local(2026, 12, 18, 7)
        )

    def test_a_weekly_digest_is_due_on_the_next_monday_at_seven(self):
        thursday = self.local(2026, 12, 17, 12)
        self.assertEqual(digest_due(thursday, self.zone, "WEEKLY"), self.local(2026, 12, 21, 7))
        early_monday = self.local(2026, 12, 21, 6)
        self.assertEqual(digest_due(early_monday, self.zone, "WEEKLY"), self.local(2026, 12, 21, 7))
        late_monday = self.local(2026, 12, 21, 8)
        self.assertEqual(digest_due(late_monday, self.zone, "WEEKLY"), self.local(2026, 12, 28, 7))

    def test_seven_local_holds_across_a_daylight_saving_change(self):
        due = digest_due(self.local(2027, 3, 14, 1), self.zone, "DAILY")  # clocks go forward
        self.assertEqual(due.astimezone(UTC), datetime(2027, 3, 14, 11, tzinfo=UTC))


@requires_module("inventory")
class InventoryFrameworkCase(NotificationCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            test_agency_modules({VEHICLE_CHECKS, INVENTORY}, agency_id=str(self.org.pk))
        )
        self.org_id = str(self.org.pk)
        self.medic = self.make_user("medic")

    def pref(self, user, event=HOLD, channel="EMAIL", enabled=True, frequency=None):
        return commands.set_preference(
            event_type=event,
            channel=channel,
            enabled=enabled,
            frequency=frequency,
            **self.context(user),
        ).body

    def refused(self, call, **kwargs):
        with self.assertRaises(NotificationError) as raised:
            call(**kwargs)
        return raised.exception.code, raised.exception.status

    def stored(self, user, event=HOLD, channel="EMAIL"):
        return NotificationPref.objects.get(user=user, event_type=event, channel=channel)

    def held(self, user):
        return list(self.outbox(recipient_user=user, channel="EMAIL", event_type=HOLD))

    def run_digests(self, now, sender=None, **kwargs):
        sender = sender if sender is not None else StubSender()
        return sender, digests.send_digests(self.org_id, sender, now=now, base_url="", **kwargs)


class PreferenceFrequencyTests(InventoryFrameworkCase):
    def test_a_new_preference_is_immediate_and_an_omitted_frequency_is_kept(self):
        self.assertEqual(self.pref(self.crew)["frequency"], "IMMEDIATE")
        self.assertEqual(self.pref(self.crew, frequency="DAILY")["frequency"], "DAILY")
        self.assertEqual(self.pref(self.crew, enabled=False)["frequency"], "DAILY")
        row = self.stored(self.crew)
        self.assertEqual((row.enabled, row.frequency), (False, "DAILY"))
        self.assertEqual(
            self.pref(self.medic, enabled=False, frequency="WEEKLY")["frequency"], "WEEKLY"
        )

    def test_only_an_inventory_email_takes_a_frequency(self):
        invalid = ("INVALID_FREQUENCY", 400)
        for kwargs in (
            {"channel": "IN_APP", "frequency": "DAILY"},
            {"event": VEHICLE, "frequency": "DAILY"},
            {"frequency": "HOURLY"},
            {"frequency": "daily"},
        ):
            with self.subTest(**kwargs):
                self.assertEqual(self.refused(self.pref, user=self.crew, **kwargs), invalid)
        self.assertFalse(NotificationPref.objects.filter(user=self.crew))

    def test_a_mandatory_email_may_change_frequency_but_not_be_switched_off(self):
        commands.set_policy(
            event_type=HOLD, channel="EMAIL", mandatory=True, **self.context(self.admin)
        )
        self.assertEqual(self.pref(self.crew, frequency="WEEKLY")["frequency"], "WEEKLY")
        self.assertEqual(
            self.refused(self.pref, user=self.crew, enabled=False), ("MANDATORY_EVENT", 409)
        )

    def test_the_preference_list_shows_the_frequency(self):
        self.pref(self.crew, frequency="DAILY")
        self.pref(self.crew, channel="IN_APP", enabled=False)
        found = {(row["event_type"], row["channel"]): row for row in inbox.preferences(self.crew)}
        self.assertEqual(found[(HOLD, "EMAIL")]["frequency"], "DAILY")
        self.assertEqual(found[(HOLD, "IN_APP")]["frequency"], "IMMEDIATE")

    def test_the_database_refuses_an_unknown_or_in_app_frequency(self):
        for channel, frequency in (("EMAIL", "HOURLY"), ("IN_APP", "DAILY")):
            with self.subTest(channel=channel, frequency=frequency):
                with self.assertRaises(DatabaseError), transaction.atomic():
                    NotificationPref.objects.create(
                        organization=self.org,
                        user=self.crew,
                        event_type=HOLD,
                        channel=channel,
                        enabled=True,
                        frequency=frequency,
                    )


class HeldEmailTests(InventoryFrameworkCase):
    def test_a_digest_preference_holds_only_that_users_email_until_seven_local(self):
        self.pref(self.crew, frequency="DAILY")
        source, rows = self.emit(event_type=HOLD, user_ids=[str(self.crew.pk), str(self.medic.pk)])
        by = {(str(row.recipient_user_id), row.channel): row for row in rows}
        receipt = by[(str(self.crew.pk), "EMAIL")].command
        zone = ZoneInfo(self.org.station_zone)
        self.assertEqual(
            by[(str(self.crew.pk), "EMAIL")].digest_due_at,
            digest_due(receipt.recorded_at, zone, "DAILY"),
        )
        self.assertIsNone(by[(str(self.crew.pk), "IN_APP")].digest_due_at)
        self.assertIsNone(by[(str(self.medic.pk), "EMAIL")].digest_due_at)

    def test_a_switched_off_digest_preference_writes_no_email(self):
        self.pref(self.crew, frequency="WEEKLY")
        self.pref(self.crew, enabled=False)
        _, rows = self.emit(event_type=HOLD, user_ids=[str(self.crew.pk)])
        self.assertEqual([row.channel for row in rows], ["IN_APP"])

    def test_immediate_delivery_skips_and_does_not_count_held_emails(self):
        self.pref(self.crew, frequency="DAILY")
        self.emit(event_type=HOLD, user_ids=[str(self.crew.pk), str(self.medic.pk)])
        self.assertEqual(delivery.pending_summary(self.org_id)[0], 1)
        sender = StubSender()
        report = delivery.deliver_pending(
            self.org_id, sender, now=datetime.now(UTC) + timedelta(days=8), base_url=""
        )
        self.assertEqual(report.sent, 1)
        self.assertEqual([message.to for message in sender.sent], [self.medic.email])
        self.assertFalse(NotificationDeliveryEvent.objects.filter(outbox__in=self.held(self.crew)))
        self.assertEqual(delivery.pending_summary(self.org_id)[0], 0)


class DigestJobTests(InventoryFrameworkCase):
    def setUp(self):
        super().setUp()
        self.pref(self.crew, frequency="DAILY")

    def due(self, user=None):
        return max(row.digest_due_at for row in self.held(user or self.crew))

    def outcomes(self, user=None):
        return sorted(
            NotificationDeliveryEvent.objects.filter(
                outbox__in=self.held(user or self.crew)
            ).values_list("attempt_number", "outcome", "error_code")
        )

    def test_nothing_is_sent_before_it_is_due(self):
        self.emit(event_type=HOLD, user_ids=[str(self.crew.pk)])
        with mock.patch(VISIBLE, return_value=True):
            sender, report = self.run_digests(self.due() - timedelta(minutes=1))
        self.assertEqual((report.emails, sender.calls), (0, 0))

    def test_one_email_per_user_and_due_time_and_a_rerun_sends_nothing(self):
        self.pref(self.medic, frequency="DAILY")
        for _ in range(3):
            self.emit(event_type=HOLD, user_ids=[str(self.crew.pk), str(self.medic.pk)])
        now = self.due() + timedelta(minutes=1)
        with mock.patch(VISIBLE, return_value=True):
            sender, report = self.run_digests(now)
            _, again = self.run_digests(now + timedelta(hours=1), sender)
        self.assertEqual((report.emails, report.sent), (2, 6))
        self.assertEqual((again.emails, again.sent), (0, 0))
        self.assertEqual(
            sorted(m.to for m in sender.sent), sorted([self.crew.email, self.medic.email])
        )
        message = sender.sent[0]
        self.assertEqual(message.subject, digests.SUBJECT)
        self.assertIn("Hold placed: 3", message.body)
        self.assertNotIn("Synthetic update", message.body)  # no payload text
        self.assertEqual(self.outcomes(), [(1, "SENT", None)] * 3)

    @requires_module("vehicle_maintenance")
    def test_fixed_daily_digest_sends_one_email_for_more_than_500_rows(self):
        recorded_at = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
        event = "maintenance.vehicle_rule_due"
        with (
            test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=self.org_id),
            mock.patch("django.utils.timezone.now", return_value=recorded_at),
        ):
            for _ in range(digests.MAX_ROWS + 1):
                self.emit(event_type=event, channels=("EMAIL",), user_ids=[str(self.crew.pk)])
            held = list(self.outbox(recipient_user=self.crew, channel="EMAIL", event_type=event))
            due_at = held[0].digest_due_at
            sender = StubSender()
            now = due_at + timedelta(minutes=1)
            with mock.patch.object(digests, "_drop_code", return_value=None):
                report = digests.send_digests(self.org_id, sender, now=now, base_url="")
                again = digests.send_digests(
                    self.org_id, sender, now=now + timedelta(hours=1), base_url=""
                )

        self.assertEqual((report.emails, report.sent, sender.calls), (1, 501, 1))
        self.assertIn("and 1 more: /notifications/", sender.sent[0].body)
        self.assertEqual((again.emails, again.sent, sender.calls), (0, 0, 1))
        self.assertEqual(
            NotificationDeliveryEvent.objects.filter(
                outbox__in=held, outcome="SENT", attempt_number=1
            ).count(),
            digests.MAX_ROWS + 1,
        )

    @requires_module("vehicle_maintenance")
    def test_mixed_fixed_daily_overflow_links_to_the_notifications_inbox(self):
        event = "maintenance.vehicle_rule_due"
        zone = ZoneInfo(self.org.station_zone)
        before_seven = datetime(2026, 12, 28, 6, 0, tzinfo=zone)
        with (
            test_agency_modules({INVENTORY, VEHICLE_MAINTENANCE}),
            test_agency_modules({INVENTORY, VEHICLE_MAINTENANCE}, agency_id=self.org_id),
            mock.patch("django.utils.timezone.now", return_value=before_seven),
        ):
            self.pref(self.crew, frequency="DAILY")
            for _ in range(digests.MAX_ROWS + 1):
                self.emit(
                    event_type=HOLD,
                    channels=("EMAIL",),
                    user_ids=[str(self.crew.pk)],
                )
            self.emit(
                event_type=event,
                channels=("EMAIL",),
                user_ids=[str(self.crew.pk)],
            )
            rows = list(
                self.outbox(
                    recipient_user=self.crew,
                    channel="EMAIL",
                    event_type__in=(HOLD, event),
                )
            )
            due_at = rows[0].digest_due_at
            sender = StubSender()
            with mock.patch.object(digests, "_drop_code", return_value=None):
                report = digests.send_digests(
                    self.org_id, sender, now=due_at + timedelta(minutes=1), base_url=""
                )

        self.assertEqual(len(rows), digests.MAX_ROWS + 2)
        self.assertEqual((report.emails, report.sent, sender.calls), (1, len(rows), 1))
        self.assertIn("and 2 more: /notifications/", sender.sent[0].body)
        self.assertEqual(
            NotificationDeliveryEvent.objects.filter(
                outbox__in=rows, outcome="SENT", attempt_number=1
            ).count(),
            len(rows),
        )

    def test_a_row_the_user_may_no_longer_see_is_dropped(self):
        # The test event's source is not an inventory record, so the second look finds nothing.
        self.emit(event_type=HOLD, user_ids=[str(self.crew.pk)])
        sender, report = self.run_digests(self.due() + timedelta(minutes=1))
        self.assertEqual((report.emails, report.dropped, sender.calls), (0, 1, 0))
        self.assertEqual(self.outcomes(), [(1, "GAVE_UP", "NOT_VISIBLE")])

    def test_a_row_switched_off_since_is_dropped_unless_mandatory(self):
        self.emit(event_type=HOLD, user_ids=[str(self.crew.pk)])
        self.pref(self.crew, enabled=False)
        with mock.patch(VISIBLE, return_value=True):
            sender, report = self.run_digests(self.due() + timedelta(minutes=1))
        self.assertEqual((report.emails, report.dropped), (0, 1))
        self.assertEqual(self.outcomes(), [(1, "GAVE_UP", "PREFERENCE_DISABLED")])
        # A dropped row is not a failure an administrator could send again.
        self.assertEqual(delivery.given_up_count(self.org_id), 0)
        self.assertEqual(delivery.given_up(self.org_id), [])
        self.assertEqual(list(delivery.failures(self.org_id)), [])

    def test_a_mandatory_row_is_sent_whatever_the_preference(self):
        self.pref(self.crew, enabled=False)
        commands.set_policy(
            event_type=HOLD, channel="EMAIL", mandatory=True, **self.context(self.admin)
        )
        self.emit(event_type=HOLD, user_ids=[str(self.crew.pk)])
        with mock.patch(VISIBLE, return_value=True):
            _, report = self.run_digests(self.due() + timedelta(minutes=1))
        self.assertEqual((report.emails, report.sent), (1, 1))

    def test_a_failed_send_is_retried_by_the_next_run(self):
        self.emit(event_type=HOLD, user_ids=[str(self.crew.pk)])
        now = self.due() + timedelta(minutes=1)
        with mock.patch(VISIBLE, return_value=True):
            sender, first = self.run_digests(now, StubSender([transient()]))
            _, second = self.run_digests(now + timedelta(hours=1), sender)
        self.assertEqual((first.retrying, second.sent), (1, 1))
        self.assertEqual(self.outcomes(), [(1, "RETRY", "TRANSIENT"), (2, "SENT", None)])

    def test_an_agency_without_inventory_gets_no_digest(self):
        self.emit(event_type=HOLD, user_ids=[str(self.crew.pk)])
        with (
            test_agency_modules({VEHICLE_CHECKS}, agency_id=self.org_id),
            mock.patch(VISIBLE, return_value=True),
        ):
            sender, report = self.run_digests(self.due() + timedelta(minutes=1))
        self.assertEqual((report.emails, sender.calls), (0, 0))
        self.assertEqual(self.outcomes(), [])

    def test_the_new_delivery_codes_pass_the_database_check(self):
        _, rows = self.emit(event_type=HOLD, user_ids=[str(self.crew.pk), str(self.medic.pk)])
        emails = [row for row in rows if row.channel == "EMAIL"]
        for row, code in zip(emails, ("NOT_VISIBLE", "PREFERENCE_DISABLED"), strict=True):
            delivery._record(self.org_id, row, 1, "GAVE_UP", code)
        self.assertEqual(
            sorted(
                NotificationDeliveryEvent.objects.filter(outbox__in=emails).values_list(
                    "error_code", flat=True
                )
            ),
            ["NOT_VISIBLE", "PREFERENCE_DISABLED"],
        )


class RecipientTargetTests(InventoryFrameworkCase):
    def target(self, kind, reference, enabled=True, event=HOLD, actor=None):
        return commands.set_recipient_target(
            event_type=event,
            kind=kind,
            reference=str(reference),
            enabled=enabled,
            **self.context(actor or self.admin),
        ).body

    def configured(self, event=HOLD):
        (entry,) = [
            e for e in recipients.target_configuration(self.org_id) if e["event_type"] == event
        ]
        return {(t["kind"], t["reference"], t["active"]) for t in entry["targets"]}

    def test_an_administrator_names_and_removes_roles_and_users(self):
        self.assertEqual(self.target("ROLE", "SUPERVISOR")["code"], "SAVED")
        self.assertEqual(self.target("ROLE", "SUPERVISOR")["code"], "NO_CHANGE")
        self.target("USER", self.crew.pk)
        self.assertEqual(
            self.configured(),
            {("ROLE", "SUPERVISOR", True), ("USER", str(self.crew.pk), True)},
        )
        named = recipients.target_user_ids(self.org_id, HOLD)
        self.assertLessEqual({str(self.supervisor.pk), str(self.crew.pk)}, named)
        self.assertNotIn(str(self.medic.pk), named)
        self.target("USER", self.crew.pk, enabled=False)
        self.assertEqual(self.configured(), {("ROLE", "SUPERVISOR", True)})
        # Removing keeps the row, switched off: the runtime account deletes nothing.
        self.assertFalse(
            NotificationRecipientTarget.objects.get(user=self.crew, event_type=HOLD).enabled
        )
        self.assertEqual(
            CommandReceipt.objects.filter(
                organization=self.org, command_type="NOTIFICATION_RECIPIENT_TARGET_SET"
            ).count(),
            4,
        )

    def test_an_inactive_user_resolves_to_nobody_but_stays_listed(self):
        self.target("USER", self.crew.pk)
        type(self.crew).objects.filter(pk=self.crew.pk).update(active=False)
        self.assertEqual(recipients.target_user_ids(self.org_id, HOLD), set())
        self.assertEqual(self.configured(), {("USER", str(self.crew.pk), False)})
        # It may still be removed, but not added again.
        self.target("USER", self.crew.pk, enabled=False)
        self.assertEqual(
            self.refused(self.target, kind="USER", reference=self.crew.pk), ("NOT_FOUND", 404)
        )

    def test_invalid_targets_are_refused(self):
        self.assertEqual(
            self.refused(self.target, kind="ROLE", reference="SUPERVISOR", event=VEHICLE),
            ("MALFORMED_REQUEST", 400),
        )
        self.assertEqual(
            self.refused(self.target, kind="ROLE", reference="CAPTAIN"),
            ("MALFORMED_REQUEST", 400),
        )
        self.assertEqual(
            self.refused(self.target, kind="USER", reference=uuid4()), ("NOT_FOUND", 404)
        )
        self.assertEqual(
            self.refused(self.target, kind="CUSTOM_ROLE", reference=uuid4()), ("NOT_FOUND", 404)
        )
        with test_agency_modules({VEHICLE_CHECKS}, agency_id=self.org_id):
            self.assertEqual(
                self.refused(self.target, kind="ROLE", reference="SUPERVISOR"), ("NOT_FOUND", 404)
            )
        self.assertFalse(NotificationRecipientTarget.objects.exists())

    def test_only_an_administrator_names_targets(self):
        with self.assertRaises(CommandDenied):
            self.target("ROLE", "SUPERVISOR", actor=self.supervisor)

    def test_the_database_holds_one_reference_matching_the_kind(self):
        for kind, values in (
            ("ROLE", {"user": self.crew}),
            ("USER", {"user": self.crew, "built_in_role": "CREW"}),
            ("ROLE", {"built_in_role": "CAPTAIN"}),
            ("USER", {}),
        ):
            with self.subTest(kind=kind, values=values):
                with self.assertRaises(DatabaseError), transaction.atomic():
                    NotificationRecipientTarget.objects.create(
                        organization=self.org, event_type=HOLD, kind=kind, **values
                    )


class MyNotificationsPageTests(CrewUiCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            test_agency_modules({VEHICLE_CHECKS, INVENTORY}, agency_id=str(self.org.pk))
        )
        self.url = reverse("my-notifications")

    def save(self, **fields):
        return self.client.post(
            self.url, {"operation_id": str(uuid4()), **fields}, HTTP_X_CSRFTOKEN=self.token
        )

    @requires_module("inventory")
    def test_the_page_lists_the_users_switches_and_saves_a_frequency(self):
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Hold placed: Email")
        self.assertContains(page, 'name="frequency"')
        saved = self.save(event_type=HOLD, channel="EMAIL", enabled="on", frequency="WEEKLY")
        self.assertEqual(saved["Location"], self.url + "?saved=1")
        row = NotificationPref.objects.get(user=self.user, event_type=HOLD, channel="EMAIL")
        self.assertEqual((row.enabled, row.frequency), (True, "WEEKLY"))

    def test_a_refused_change_changes_nothing(self):
        refused = self.save(event_type=VEHICLE, channel="EMAIL", enabled="on", frequency="DAILY")
        self.assertEqual(refused.status_code, 400)
        self.assertFalse(NotificationPref.objects.filter(user=self.user))

    def test_view_as_may_read_the_page_and_offboarding_users_too(self):
        self.assertEqual(ROUTE_MARKS["my-notifications"], READABLE)
        self.assertIn("my-notifications", READABLE_WHILE_OFFBOARDING)
        self.assertNotEqual(ROUTE_MARKS.get("api-notification-recipient-targets"), READABLE)
