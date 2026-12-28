"""Enqueue: atomic with the causing command, de-duplicated, mandatory over optional."""

from datetime import UTC, datetime
from unittest import mock
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db import DatabaseError, connection, transaction

from cya.accounts.models import User
from cya.core.audit_commands import CommandDenied
from cya.notifications import commands, digests, enqueue, hooks
from cya.notifications.models import NotificationOutbox, NotificationPref
from cya.notifications.rules import NotificationError
from cya.notifications.tests.support import NotificationCase
from cya.routing.modules import VEHICLE_MAINTENANCE, test_agency_modules
from cya.testing.installed import requires_module


class EnqueueTests(NotificationCase):
    def test_rows_commit_with_the_command_one_per_recipient_and_channel(self):
        source, rows = self.emit(user_ids=[str(self.crew.pk)])
        found = self.outbox(source_event_id=source)
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            {(r.channel, r.recipient_user_id) for r in found},
            {
                ("IN_APP", self.crew.pk),
                ("EMAIL", self.crew.pk),
            },
        )
        self.assertTrue(all(r.command.command_type == "NOTIFICATION_TEST_EMIT" for r in found))

    def test_rollback_with_the_command_leaves_no_intent(self):
        with self.assertRaises(RuntimeError):
            self.emit(user_ids=[str(self.crew.pk)], fail_after=True)
        self.assertFalse(NotificationOutbox.objects.exists())

    def test_role_and_user_recipients_are_deduplicated(self):
        source, rows = self.emit(
            roles=["SUPERVISOR", "ADMINISTRATOR"],
            user_ids=[str(self.supervisor.pk), str(self.crew.pk)],
        )
        users = sorted(r.recipient_user_id for r in rows if r.channel == "IN_APP")
        self.assertEqual(users, sorted({self.supervisor.pk, self.admin.pk, self.crew.pk}))
        self.assertEqual(len(rows), 6)

    def test_every_user_is_considered_however_large_the_organization(self):
        extra = [self.make_user(f"bulk-{n}") for n in range(12)]
        with mock.patch.object(enqueue, "MAX_RECIPIENTS", 2):
            for user in extra:  # named users anywhere in the organization are found
                _, rows = self.emit(user_ids=[str(user.pk)])
                self.assertEqual({r.recipient_user_id for r in rows}, {user.pk})
            for user in extra:
                self.grant(user, "SUPERVISOR")
            with self.assertRaises(NotificationError) as raised:
                self.emit(roles=["SUPERVISOR"])  # overflow is explicit, never a silent omission
            self.assertEqual(raised.exception.code, "MALFORMED_REQUEST")
        _, rows = self.emit(roles=["SUPERVISOR"])
        holders = {r.recipient_user_id for r in rows if r.channel == "IN_APP"}
        self.assertTrue({u.pk for u in extra} <= holders)

    def test_actor_can_be_excluded_and_inactive_users_are_skipped(self):
        self.crew.active = False
        self.crew.save()
        _, rows = self.emit(roles=["CREW", "SUPERVISOR"], exclude_user_ids=[self.supervisor.pk])
        recipients = {r.recipient_user_id for r in rows}
        self.assertNotIn(self.crew.pk, recipients)
        self.assertNotIn(self.supervisor.pk, recipients)

    def test_the_unique_key_is_the_backstop_for_a_repeated_source_event(self):
        source, _ = self.emit(user_ids=[str(self.crew.pk)])
        with self.assertRaises(DatabaseError):
            self.emit(user_ids=[str(self.crew.pk)], source_id=source)
        self.assertEqual(self.outbox(source_event_id=source).count(), 2)

    def test_invalid_input_writes_nothing(self):
        for label, kwargs in {
            "event": dict(event_type="Bad Event"),
            "unknown role": dict(roles=["PILOT"]),
            "unknown user": dict(user_ids=[str(uuid4())]),
            "channel": dict(channels=("SMS",)),
        }.items():
            with self.subTest(label), self.assertRaises(NotificationError):
                self.emit(**{"user_ids": [str(self.crew.pk)], **kwargs})
        self.assertFalse(NotificationOutbox.objects.exists())

    @requires_module("vehicle_maintenance")
    def test_fixed_daily_event_ignores_frequency_and_uses_only_email(self):
        event = "maintenance.vehicle_rule_due"
        with test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)):
            NotificationPref.objects.create(
                organization=self.org,
                user=self.crew,
                event_type=event,
                channel="EMAIL",
                enabled=True,
                frequency="WEEKLY",
            )
            source, rows = self.emit(
                event_type=event,
                channels=("EMAIL",),
                user_ids=[str(self.crew.pk)],
            )
        self.assertEqual([row.channel for row in rows], ["EMAIL"])
        self.assertIsNotNone(rows[0].digest_due_at)
        self.assertEqual(
            rows[0].digest_due_at,
            enqueue.fixed_daily_due(rows[0].recorded_at, ZoneInfo(self.org.station_zone)),
        )
        self.assertEqual(rows[0].digest_due_at.hour, 7)
        self.assertEqual(
            rows[0].digest_due_at.date(),
            rows[0].recorded_at.astimezone(ZoneInfo(self.org.station_zone)).date(),
        )
        self.assertEqual(self.outbox(source_event_id=source).count(), 1)

    @requires_module("vehicle_maintenance")
    def test_fixed_daily_event_after_seven_is_due_on_the_next_digest_pass(self):
        event = "maintenance.vehicle_rule_due"
        zone = ZoneInfo(self.org.station_zone)
        after_seven = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
        with (
            test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)),
            mock.patch("django.utils.timezone.now", return_value=after_seven),
        ):
            _source, rows = self.emit(
                event_type=event,
                channels=("EMAIL",),
                user_ids=[str(self.crew.pk)],
            )
        local = rows[0].recorded_at.astimezone(zone)
        due = rows[0].digest_due_at.astimezone(zone)
        self.assertGreater(local.hour, 7)
        self.assertLess(due, local)
        self.assertEqual((due.date(), due.hour), (local.date(), 7))

    @requires_module("vehicle_maintenance")
    def test_email_only_event_rejects_an_in_app_outbox_row(self):
        with (
            test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)),
            self.assertRaises(NotificationError) as caught,
        ):
            self.emit(
                event_type="maintenance.vehicle_rule_due",
                channels=("IN_APP",),
                user_ids=[str(self.crew.pk)],
            )
        self.assertEqual(caught.exception.code, "INVALID_CHANNEL")
        self.assertFalse(NotificationOutbox.objects.exists())

    @requires_module("vehicle_maintenance")
    def test_fixed_daily_digest_includes_only_declared_maintenance_details_and_link(self):
        with test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)):
            _source, rows = self.emit(
                event_type="maintenance.vehicle_rule_due",
                channels=("EMAIL",),
                user_ids=[str(self.crew.pk)],
                payload={
                    "vehicle_name": "Synthetic Medic 4",
                    "rule_name": "Synthetic monthly service",
                    "state": "Due soon",
                },
                deep_link="/vehicle-maintenance/rules/00000000-0000-4000-8000-000000000001/",
            )
        message = digests.render(self.crew, rows, "https://example.test")
        self.assertIn("Synthetic Medic 4 — Synthetic monthly service — Due soon", message.body)
        self.assertIn("https://example.test/vehicle-maintenance/rules/", message.body)
        self.assertNotIn("Synthetic update", message.body)
        self.assertNotIn("cost", message.body.lower())

    def test_enqueue_outside_a_transaction_is_refused(self):
        self.assertFalse(connection.in_atomic_block)
        with self.assertRaises(RuntimeError):
            enqueue.enqueue(
                None,
                source_event_type="TEST_EVENT",
                source_event_id=str(uuid4()),
                event_type="vehicle.status_changed",
                template_key="test.template",
                payload={},
                deep_link="/x",
            )

    def test_foreign_organization_users_are_not_recipients(self):
        from cya.accounts.models import Organization

        other = Organization.objects.create(name="Other Sample Agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=other,
            idp_issuer="https://accounts.google.com",
            idp_subject="stranger",
            email="stranger@example.test",
            display_name="User stranger",
        )
        with self.assertRaises(NotificationError):
            self.emit(user_ids=[str(stranger.pk)])
        self.assertFalse(NotificationOutbox.objects.exists())


class PreferenceTests(NotificationCase):
    def pref(self, actor, enabled, channel="EMAIL", event="vehicle.status_changed"):
        return commands.set_preference(
            event_type=event, channel=channel, enabled=enabled, **self.context(actor)
        )

    def policy(self, mandatory, channel="EMAIL", event="vehicle.status_changed", actor=None):
        return commands.set_policy(
            event_type=event,
            channel=channel,
            mandatory=mandatory,
            **self.context(actor or self.admin),
        )

    def test_optional_preference_suppresses_only_that_users_channel(self):
        self.pref(self.crew, False)
        self.grant(self.supervisor, "SUPERVISOR")
        _, rows = self.emit(user_ids=[str(self.crew.pk), str(self.supervisor.pk)])
        pairs = {(r.recipient_user_id, r.channel) for r in rows}
        self.assertNotIn((self.crew.pk, "EMAIL"), pairs)
        self.assertIn((self.crew.pk, "IN_APP"), pairs)
        self.assertIn((self.supervisor.pk, "EMAIL"), pairs)

    def test_preferences_are_isolated_between_users_and_events(self):
        self.pref(self.crew, False)
        self.assertEqual(self.pref(self.supervisor, True).body["enabled"], True)
        from cya.notifications.models import NotificationPref

        self.assertEqual(NotificationPref.objects.filter(user=self.supervisor).count(), 1)
        self.assertEqual(NotificationPref.objects.filter(user=self.crew, enabled=False).count(), 1)
        _, rows = self.emit(user_ids=[str(self.crew.pk)], event_type="deficiency.reported")
        self.assertIn("EMAIL", {r.channel for r in rows})

    def test_mandatory_policy_cannot_be_overridden_by_a_preference(self):
        self.policy(True)
        with self.assertRaises(NotificationError) as caught:
            self.pref(self.crew, False)
        self.assertEqual(caught.exception.code, "MANDATORY_EVENT")
        self.pref(self.crew, True)

    def test_policy_set_after_a_preference_still_wins_at_enqueue(self):
        self.pref(self.crew, False)
        self.policy(True)
        _, rows = self.emit(user_ids=[str(self.crew.pk)])
        email = [r for r in rows if r.channel == "EMAIL"]
        self.assertEqual(len(email), 1)
        self.assertTrue(email[0].mandatory)

    def test_policy_is_administrator_only_and_audited(self):
        for actor in (self.crew, self.supervisor):
            with self.subTest(actor=actor.pk), self.assertRaises(CommandDenied):
                self.policy(True, actor=actor)
        self.policy(True)
        self.policy(False)
        from cya.core.models import AuditEvent

        audits = AuditEvent.objects.filter(action="NOTIFICATION_POLICY_SET")
        self.assertEqual(audits.filter(outcome="SUCCEEDED").count(), 2)
        self.assertEqual(audits.filter(outcome="DENIED").count(), 2)

    @requires_module("vehicle_maintenance")
    def test_email_only_event_rejects_an_in_app_mandatory_policy_or_preference(self):
        event = "maintenance.vehicle_rule_due"
        with test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)):
            with self.assertRaises(NotificationError) as policy_error:
                self.policy(True, channel="IN_APP", event=event)
            with self.assertRaises(NotificationError) as pref_error:
                self.pref(self.crew, False, channel="IN_APP", event=event)
        self.assertEqual(policy_error.exception.code, "INVALID_CHANNEL")
        self.assertEqual(pref_error.exception.code, "INVALID_CHANNEL")

    def test_malformed_policy_and_preference_input(self):
        for call in (
            lambda: self.policy("yes"),
            lambda: self.policy(True, channel="SMS"),
            lambda: self.policy(True, event="Bad Event"),
            lambda: self.pref(self.crew, "no"),
            lambda: self.pref(self.crew, True, event=""),
        ):
            with self.assertRaises(NotificationError):
                call()

    def test_dispatcher_runs_after_commit_and_never_fails_the_command(self):
        seen = []
        hooks.register_dispatcher(seen.append)

        def boom(_):
            raise RuntimeError("synthetic")

        hooks.register_dispatcher(boom)
        self.emit(user_ids=[str(self.crew.pk)])
        self.assertEqual(seen, [str(self.org.pk)])
        seen.clear()
        with self.assertRaises(RuntimeError):
            self.emit(user_ids=[str(self.crew.pk)], fail_after=True)
        self.assertEqual(seen, [])


class DatabaseGuardTests(NotificationCase):
    def test_outbox_is_append_only_and_receipt_attributed(self):
        _, rows = self.emit(user_ids=[str(self.crew.pk)])
        row = NotificationOutbox.objects.get(pk=rows[0].pk)
        for action in (
            lambda: row.delete(),
            lambda: NotificationOutbox.objects.filter(pk=row.pk).update(mandatory=True),
        ):
            with self.assertRaises(DatabaseError), transaction.atomic():
                action()
        forged = NotificationOutbox(
            organization_id=self.org.pk,
            command=row.command,
            recorded_at=row.recorded_at.replace(year=2000),
            source_event_type="TEST_EVENT",
            source_event_id=str(uuid4()),
            event_type="vehicle.status_changed",
            channel="IN_APP",
            recipient_user=self.crew,
            template_key="test.template",
            deep_link="/x",
        )
        with self.assertRaises(DatabaseError), transaction.atomic():
            forged.save(force_insert=True)
