"""Changing an agency's time zone (SPEC 15.1.0 TIME-5 "Changing the zone"; issue #481).

The agency is the test agency: its organization has the test agency's id, and its routing entry
names the test database, so the change's two transactions run against the real routing and agency
test databases. A daily 06:00 schedule in UTC is bound to one vehicle with three items, and
generation has run at 2026-06-01 00:00 UTC, so obligations are due at 06:00 UTC on 06-01 and
06-02. In America/New_York (EDT, UTC-4) 06:00 local is 10:00 UTC. The drain after raising the fence
is zero here.
"""

import threading
from datetime import timedelta
from io import StringIO
from unittest import mock
from uuid import uuid4

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connections, transaction
from django.test import RequestFactory, override_settings

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.conditions.evaluator import record_obligation_determination
from cya.conditions.models import ObligationDetermination
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent, CommandReceipt
from cya.notifications.relay import SendFailure, encrypt_password
from cya.obligations.models import ObligationSelection
from cya.obligations.tests.support import ObligationCase
from cya.routing import domains_views, offboarding_jobs, schema, zone_changes, zone_notices
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    AgencyZoneChange,
    AgencyZoneChangeEnd,
    AgencyZoneChangeNotice,
    AppendOnly,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    ServerRelay,
)
from cya.routing.test_domains import make_admin
from cya.routing.tests import RoutingAuditCleanup
from cya.schedules import zone_change
from cya.schedules.models import ScheduleRule
from cya.testing.agency import TEST_AGENCY_ID, TEST_SELECTION
from tools.command_identity import worker_operation_id

NEW_YORK = "America/New_York"
REASON = "The county moved the station's dispatch to Eastern time."


class ZoneCase(RoutingAuditCleanup, ObligationCase):
    databases = {"default", ROUTING_ALIAS}

    def make_org(self):
        return Organization.objects.create(
            id=TEST_AGENCY_ID, name="Sample Agency", station_zone="UTC"
        )

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(zone_changes, "drain_seconds", return_value=0)
        patcher.start()
        self.addCleanup(patcher.stop)
        Agency.objects.using(ROUTING_ALIAS).create(
            id=TEST_AGENCY_ID,
            name="Agency A synthetic",
            database_name=TEST_SELECTION.database_name,
            applied_migrations=schema.database_migrations(),
            station_zone="UTC",
        )
        self.published_version()
        self.publish_schedule("test-0600")
        self.bind(reconcile=False)
        self.generate()

    def record(self, zone=NEW_YORK, effective_at=None, reason=REASON):
        return zone_changes.record_zone_change(
            TEST_AGENCY_ID,
            new_zone=zone,
            effective_at=effective_at,
            reason=reason,
            operator="synthetic-operator",
        )

    def apply(self, change):
        with zone_changes.job_lock():
            return zone_changes.apply_change(change, label="test")

    def agency(self):
        return Agency.objects.using(ROUTING_ALIAS).get(pk=TEST_AGENCY_ID)

    def fence(self):
        row = self.agency()
        return (row.maintenance, row.maintenance_reason, row.maintenance_operation)

    def end(self, change):
        return AgencyZoneChangeEnd.objects.using(ROUTING_ALIAS).filter(change_id=change.pk).first()

    def zone(self):
        return Organization.objects.get(pk=TEST_AGENCY_ID).station_zone

    def actions(self):
        return list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action__startswith="AGENCY_ZONE_")
            .order_by("recorded_at", "id")
            .values_list("action", flat=True)
        )

    def zone_receipts(self):
        return CommandReceipt.objects.filter(command_type=zone_change.COMMAND_TYPE).count()

    def assert_applied(self, change):
        self.assertEqual(self.zone(), change.new_zone)
        self.assertEqual(self.agency().station_zone, change.new_zone)
        self.assertEqual(self.fence(), (False, "", None))
        self.assertEqual(self.end(change).outcome, AgencyZoneChangeEnd.APPLIED)
        self.assertEqual(self.zone_receipts(), 1)
        revision = ScheduleRule.objects.get(slot="test-0600", revision=2)
        self.assertEqual(
            (revision.zone, revision.wall_time.hour, revision.recurrence, revision.effective_at),
            (change.new_zone, 6, "DAILY", change.effective_at),
        )


class ZoneChangeTests(ZoneCase):
    def test_a_change_effective_now_is_applied_at_once_and_regenerated_in_the_new_zone(self):
        out = StringIO()
        call_command(
            "change_agency_zone",
            agency=TEST_AGENCY_ID,
            zone=NEW_YORK,
            effective_at="now",
            reason=REASON,
            stdout=out,
        )
        self.assertIn("recorded pending", out.getvalue())
        self.assertIn("applied at", out.getvalue())
        change = AgencyZoneChange.objects.using(ROUTING_ALIAS).get()
        self.assert_applied(change)
        self.assertEqual(
            (change.old_zone, change.new_zone, change.reason), ("UTC", NEW_YORK, REASON)
        )
        # Every obligation was due after the instant, and 06:00 UTC is not 06:00 in New York.
        self.assertEqual(self.obligations(), [])
        retired = ObligationDetermination.objects.filter(determination_type="SUPERSEDED")
        self.assertEqual(retired.count(), 6)
        for determination in retired:
            self.assertEqual(determination.evaluated_inputs["reason"], "ZONE_CHANGED")
            self.assertIn("UTC to America/New_York", determination.explanation)
        self.assertEqual(ObligationSelection.objects.filter(selection_type="RETIRE").count(), 6)
        # The receipt's audit event names the operation, the zones, the instant and the reason.
        event = AuditEvent.objects.get(action=zone_change.COMMAND_TYPE)
        values = event.new_snapshot["values"]
        self.assertEqual(values["operation_id"], str(change.operation_id))
        self.assertEqual((values["old_zone"], values["new_zone"]), ("UTC", NEW_YORK))
        self.assertEqual(values["reason"], REASON)
        self.assertEqual([r["slot"] for r in values["revisions"]], ["test-0600"])
        self.assertEqual(event.service_identity, zone_change.SERVICE_IDENTITY)
        self.assertEqual(
            self.actions(),
            [zone_changes.RECORDED, zone_changes.FENCE_ON, zone_changes.APPLIED],
        )
        # Each routing event is copied to the agency's audit log through the outbox.
        self.assertEqual(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS)
            .filter(event__action__startswith="AGENCY_ZONE_", agency_id=TEST_AGENCY_ID)
            .count(),
            3,
        )
        summary = self.generate()
        self.assertEqual(summary.failures, [])
        self.assertEqual(self.due_instants(), [self.at(hours=10), self.at(days=1, hours=10)])
        self.assertEqual({r.status for r in self.generate().results}, {"UNCHANGED"})
        # An Applied change is never applied again.
        self.assertEqual(self.apply(change), "ENDED")
        self.assertEqual(zone_changes.run().applied, 0)
        self.assertEqual(self.zone_receipts(), 1)

    def test_an_in_window_obligation_is_retired_and_not_revived(self):
        self.clock.set(self.at(hours=5, minutes=30))  # the 06:00 UTC window is open
        change = self.record()
        self.assertEqual(self.apply(change), "APPLIED")
        summary = self.generate()
        self.assertEqual(summary.failures, [])
        self.assertEqual(self.due_instants(), [self.at(hours=10), self.at(days=1, hours=10)])

    def test_a_second_change_restores_an_instant_the_first_retired(self):
        # Codex on PR #496: the second change's revision must count for the first's retirement.
        self.clock.set(self.at(hours=5, minutes=30))  # the 06:00 UTC window is open
        self.assertEqual(self.apply(self.record()), "APPLIED")
        self.assertEqual(self.generate().failures, [])
        self.clock.set(self.at(hours=5, minutes=40))
        self.assertEqual(self.apply(self.record(zone="UTC")), "APPLIED")
        self.assertEqual(self.generate().failures, [])
        self.assertEqual(self.due_instants(), [self.at(hours=6), self.at(days=1, hours=6)])

    def test_an_obligation_someone_acted_on_keeps_its_instant(self):
        self.clock.set(self.at(hours=5, minutes=30))
        kept = min(self.obligations(), key=lambda o: (o.due_at, str(o.pk)))  # due 06:00 today
        record_obligation_determination(
            organization=self.org,
            obligation_id=str(kept.pk),
            determination_type="WAIVED",
            vehicle_id=str(kept.vehicle_id),
            due_at=kept.due_at,
            explanation="Synthetic carry-over waiver.",
            evaluated_inputs={},
        )
        preview = zone_changes.preview(TEST_AGENCY_ID, new_zone=NEW_YORK)
        self.assertNotIn(str(kept.pk), {r["obligation_id"] for r in preview.retirements})
        self.assertEqual(len(preview.retirements), 5)
        self.assertEqual(self.apply(self.record()), "APPLIED")
        self.assertEqual([str(o.pk) for o in self.obligations()], [str(kept.pk)])
        self.assertEqual(self.generate().failures, [])
        self.assertIn(str(kept.pk), {str(o.pk) for o in self.obligations()})
        self.assertEqual(
            self.due_instants(), [self.at(hours=6), self.at(hours=10), self.at(days=1, hours=10)]
        )

    def test_nothing_is_retired_where_the_old_and_new_zones_agree(self):
        change = self.record(zone="Africa/Abidjan")  # UTC+0 all year
        self.assertEqual(self.apply(change), "APPLIED")
        self.assertEqual(ObligationSelection.objects.filter(selection_type="RETIRE").count(), 0)
        self.assertEqual(self.generate().failures, [])
        self.assertEqual(self.due_instants(), [self.at(hours=6), self.at(days=1, hours=6)])

    def test_the_dry_run_shows_revisions_and_retirements_and_writes_nothing(self):
        out = StringIO()
        call_command(
            "change_agency_zone",
            agency=TEST_AGENCY_ID,
            zone=NEW_YORK,
            effective_at="now",
            reason=REASON,
            dry_run=True,
            stdout=out,
        )
        text = out.getvalue()
        self.assertIn(
            "revision: slot test-0600 revision 2: 06:00:00 DAILY in America/New_York", text
        )
        self.assertEqual(text.count("retire: obligation"), 6)
        self.assertEqual(AgencyZoneChange.objects.using(ROUTING_ALIAS).count(), 0)
        self.assertEqual(self.actions(), [])
        self.assertEqual(self.zone(), "UTC")

    def test_a_later_change_is_applied_by_the_job_once_due_and_not_before(self):
        instant = self.at(days=1)
        change = self.record(effective_at=instant)
        result = zone_changes.run(now=self.at(hours=1))
        self.assertEqual((result.applied, result.pending, result.alerts), (0, 1, []))
        self.assertEqual(self.zone(), "UTC")
        self.assertIsNone(self.end(change))
        self.clock.set(instant + timedelta(minutes=5))
        result = zone_changes.run()
        self.assertEqual((result.applied, result.pending, result.alerts), (1, 0, []))
        self.assert_applied(change)
        # Due before the instant: kept. Due after it: retired and regenerated in the new zone.
        self.assertEqual(self.generate().failures, [])
        self.assertEqual(
            self.due_instants(),
            [self.at(hours=6), self.at(days=1, hours=10), self.at(days=2, hours=10)],
        )

    def test_recording_is_refused_for_invalid_requests(self):
        cases = [
            ({"zone": "Mars/Olympus_Mons"}, "invalid_zone"),
            ({"zone": "UTC"}, "same_zone"),
            ({"reason": "   "}, "invalid_reason"),
            ({"effective_at": self.at(hours=-1)}, "instant_past"),
        ]
        for kwargs, code in cases:
            with (
                self.subTest(code=code),
                self.assertRaises(zone_changes.ZoneChangeRefused) as raised,
            ):
                self.record(**kwargs)
            self.assertEqual(raised.exception.code, code)
        self.record(effective_at=self.at(days=3))
        with self.assertRaises(zone_changes.ZoneChangeRefused) as raised:
            self.record(zone="America/Chicago", effective_at=self.at(days=4))
        self.assertEqual(raised.exception.code, "pending_change")
        self.assertEqual(AgencyZoneChange.objects.using(ROUTING_ALIAS).count(), 1)

    def test_recording_is_refused_for_a_closed_agency_or_a_later_schedule_revision(self):
        self.publish_schedule("test-0600", effective_at=self.at(days=2))
        with self.assertRaises(zone_changes.ZoneChangeRefused) as raised:
            self.record()
        self.assertEqual(raised.exception.code, "schedule_revision_later")
        self.assertEqual(self.record(effective_at=self.at(days=3)).new_zone, NEW_YORK)
        zone_changes.cancel_zone_change(TEST_AGENCY_ID, reason="Synthetic cancel.")
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(state=Agency.CLOSED)
        with self.assertRaises(zone_changes.ZoneChangeRefused) as raised:
            self.record(effective_at=self.at(days=3))
        self.assertEqual(raised.exception.code, "agency_state")

    def test_a_pending_change_can_be_cancelled_until_its_fence_is_raised(self):
        change = self.record(effective_at=self.at(days=1))
        cancelled = zone_changes.cancel_zone_change(TEST_AGENCY_ID, reason="Synthetic cancel.")
        self.assertEqual(cancelled.pk, change.pk)
        self.assertEqual(self.end(change).outcome, AgencyZoneChangeEnd.CANCELLED)
        self.assertEqual(zone_changes.run(now=self.at(days=2)).applied, 0)
        self.assertEqual(self.zone(), "UTC")
        with self.assertRaises(zone_changes.ZoneChangeRefused) as raised:
            zone_changes.cancel_zone_change(TEST_AGENCY_ID, reason="Again.")
        self.assertEqual(raised.exception.code, "no_pending_change")
        second = self.record(effective_at=self.at(days=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, second.operation_id)
        with self.assertRaises(zone_changes.ZoneChangeRefused) as raised:
            zone_changes.cancel_zone_change(TEST_AGENCY_ID, reason="Too late.")
        self.assertEqual(raised.exception.code, "fence_held")
        self.assertEqual(
            self.actions(),
            [zone_changes.RECORDED, zone_changes.CANCELLED, zone_changes.RECORDED],
        )

    def test_a_fence_held_by_another_holder_blocks_the_change(self):
        change = self.record(effective_at=self.at(hours=1))
        schema.set_maintenance(TEST_AGENCY_ID, True, schema.FENCE_MANUAL)
        result = zone_changes.run(now=self.at(hours=2))
        self.assertEqual(result.applied, 0)
        self.assertEqual(len(result.alerts), 1)
        self.assertIn("fence_held", result.alerts[0])
        self.assertEqual(self.fence(), (True, schema.FENCE_MANUAL, None))
        self.assertIsNone(self.end(change))
        self.assertEqual(self.zone(), "UTC")
        schema.set_maintenance(TEST_AGENCY_ID, False)
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assert_applied(change)

    def test_a_busy_agency_lock_applies_nothing_and_lowers_the_fence_this_run_raised(self):
        change = self.record(effective_at=self.at(hours=1))
        real = schema.agency_lock

        def busy_unless_immediate(agency_id, timeout):
            if timeout:
                raise schema.AgencyBusy("synthetic busy agency")
            return real(agency_id, timeout)

        with mock.patch.object(zone_changes, "agency_lock", side_effect=busy_unless_immediate):
            result = zone_changes.run(now=self.at(hours=2))
        self.assertIn("agency_busy", result.alerts[0])
        self.assertEqual(self.fence(), (False, "", None))
        self.assertIsNone(self.end(change))
        self.assertEqual(self.zone_receipts(), 0)
        self.assertEqual(
            self.actions(),
            [zone_changes.RECORDED, zone_changes.FENCE_ON, zone_changes.FENCE_OFF],
        )
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assert_applied(change)

    def test_a_still_busy_lock_keeps_the_fence_and_the_next_run_resumes_the_change(self):
        change = self.record(effective_at=self.at(hours=1))
        with mock.patch.object(
            zone_changes, "agency_lock", side_effect=schema.AgencyBusy("synthetic busy agency")
        ):
            result = zone_changes.run(now=self.at(hours=2))
        self.assertIn("the fence stays raised", result.alerts[0])
        self.assertEqual(self.fence(), (True, "ZONE", str(change.operation_id)))
        self.assertEqual(self.zone_receipts(), 0)
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assert_applied(change)

    def test_a_change_that_can_no_longer_apply_alerts_without_raising_the_fence(self):
        change = self.record(effective_at=self.at(hours=1))
        # Published after the change was recorded: the agency's transaction would refuse it.
        self.publish_schedule("test-0600", effective_at=self.at(days=2))
        result = zone_changes.run(now=self.at(hours=2))
        self.assertEqual(result.applied, 0)
        self.assertIn("schedule_revision_later", result.alerts[0])
        self.assertEqual(self.fence(), (False, "", None))
        self.assertEqual(self.actions(), [zone_changes.RECORDED])
        Organization.objects.filter(pk=TEST_AGENCY_ID).update(station_zone="America/Chicago")
        result = zone_changes.run(now=self.at(hours=2))
        self.assertIn("zone_not_current", result.alerts[0])
        self.assertEqual(self.fence(), (False, "", None))
        self.assertIsNone(self.end(change))

    def test_a_failed_agency_transaction_applies_nothing_and_lowers_its_fence(self):
        change = self.record(effective_at=self.at(hours=1))
        with mock.patch.object(
            zone_change, "apply_zone_change", side_effect=RuntimeError("synthetic")
        ):
            result = zone_changes.run(now=self.at(hours=2))
        self.assertIn("failed (RuntimeError)", result.alerts[0])
        self.assertEqual(self.fence(), (False, "", None))
        self.assertIsNone(self.end(change))
        self.assertEqual(self.zone(), "UTC")
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assert_applied(change)


class ZoneChangeRecoveryTests(ZoneCase):
    def test_a_run_stopped_after_raising_the_fence_is_resumed(self):
        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        self.assertEqual(self.fence(), (True, "ZONE", str(change.operation_id)))
        # The job finds the fence even before the change is due.
        result = zone_changes.run(now=self.at(minutes=30))
        self.assertEqual((result.applied, result.alerts), (1, []))
        self.assert_applied(change)

    def test_a_resumed_run_that_applies_nothing_lowers_the_fence_an_earlier_run_raised(self):
        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        with mock.patch.object(
            zone_change, "apply_zone_change", side_effect=RuntimeError("synthetic")
        ):
            result = zone_changes.run(now=self.at(hours=2))
        self.assertIn("failed (RuntimeError)", result.alerts[0])
        self.assertNotIn("fence stays raised", result.alerts[0])
        self.assertEqual(self.fence(), (False, "", None))
        self.assertEqual(self.zone(), "UTC")
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assert_applied(change)

    def test_an_error_after_the_agency_commit_keeps_the_fence(self):
        change = self.record(effective_at=self.at(hours=1))
        real = zone_change.apply_zone_change

        def commit_then_fail(organization_id, spec):
            real(organization_id, spec)
            raise RuntimeError("synthetic lost commit reply")

        with mock.patch.object(zone_change, "apply_zone_change", side_effect=commit_then_fail):
            result = zone_changes.run(now=self.at(hours=2))
        self.assertIn("its fence stays raised", result.alerts[0])
        self.assertEqual(self.fence(), (True, "ZONE", str(change.operation_id)))
        self.assertEqual(self.zone(), NEW_YORK)
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assert_applied(change)

    def test_an_override_never_lowers_or_takes_over_a_committed_change_s_fence(self):
        # Codex on PR #496: --off must not show the agency with one database changed.
        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        zone_change.apply_zone_change(TEST_AGENCY_ID, zone_changes._spec(change))
        held = (True, "ZONE", str(change.operation_id))
        with self.assertRaises(schema.ZoneChangeCommitted):
            schema.set_maintenance(TEST_AGENCY_ID, False)
        self.assertEqual(self.fence(), held)
        with self.assertRaises(CommandError) as raised:
            call_command("agency_maintenance", agency=TEST_AGENCY_ID, off=True, stdout=StringIO())
        self.assertIn("run apply_zone_changes", str(raised.exception))
        schema.set_maintenance(TEST_AGENCY_ID, True, schema.FENCE_MANUAL)  # --on keeps it
        self.assertEqual(self.fence(), held)
        with self.assertRaises(zone_changes.ZoneChangeRefused) as raised:
            zone_changes.cancel_zone_change(TEST_AGENCY_ID, reason="Synthetic cancel.")
        self.assertEqual(raised.exception.code, "fence_held")
        self.assertIsNone(self.end(change))
        result = zone_changes.run(now=self.at(hours=2))
        self.assertEqual((result.applied, result.alerts), (1, []))
        self.assert_applied(change)

    def test_a_restore_started_during_an_apply_takes_the_fence_only_after_it(self):
        # Codex on PR #496: --on --restore raises before it waits for the agency's lock, so it
        # must not take a zone change's fence from an apply already past its fence check.
        change = self.record(effective_at=self.at(hours=1))
        real = zone_change.apply_zone_change
        seen = []

        def restore_starts(agency_id, spec):
            schema.set_maintenance(TEST_AGENCY_ID, True, schema.FENCE_RESTORE)
            seen.append(self.fence())
            return real(agency_id, spec)

        with mock.patch.object(zone_change, "apply_zone_change", restore_starts):
            self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assertEqual(seen, [(True, "ZONE", str(change.operation_id))])
        self.assert_applied(change)
        self.assertEqual(self.fence(), (False, "", None))
        # The restore's raise under the lock then holds the fence as its own.
        schema.set_maintenance(TEST_AGENCY_ID, True, schema.FENCE_RESTORE, locked=True)
        self.assertEqual(self.fence(), (True, "RESTORE", None))

    def test_a_restore_takes_over_a_change_s_fence_under_the_lock_until_it_commits(self):
        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        held = (True, "ZONE", str(change.operation_id))
        zone_change.apply_zone_change(TEST_AGENCY_ID, zone_changes._spec(change))
        with self.assertRaises(schema.ZoneChangeCommitted):
            schema.set_maintenance(TEST_AGENCY_ID, True, schema.FENCE_RESTORE, locked=True)
        self.assertEqual(self.fence(), held)
        with self.assertRaises(CommandError) as raised:
            call_command(
                "agency_maintenance",
                agency=TEST_AGENCY_ID,
                on=True,
                restore=True,
                stdout=StringIO(),
            )
        self.assertIn("run apply_zone_changes", str(raised.exception))
        self.assertEqual(self.fence(), held)
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assert_applied(change)

    def test_a_restore_is_audited_when_the_change_ends_before_it_takes_the_lock(self):
        # Codex on PR #496: the first raise writes nothing under a zone change's fence; if the
        # change then completes, the raise under the lock must still record the operator's --on.
        from cya.routing.management.commands import agency_maintenance

        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        real = agency_maintenance.set_maintenance

        def change_ends_after_the_first_raise(*args, **kwargs):
            result = real(*args, **kwargs)
            if not kwargs.get("locked"):  # the first raise, which wrote nothing
                self.assertEqual(self.fence(), (True, "ZONE", str(change.operation_id)))
                self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
            return result

        with mock.patch.object(
            agency_maintenance, "set_maintenance", change_ends_after_the_first_raise
        ):
            call_command(
                "agency_maintenance",
                agency=TEST_AGENCY_ID,
                on=True,
                restore=True,
                stdout=StringIO(),
            )
        self.assertEqual(self.end(change).outcome, AgencyZoneChangeEnd.APPLIED)
        self.assertEqual((self.zone(), self.agency().station_zone), (change.new_zone,) * 2)
        self.assertEqual(self.fence(), (True, "RESTORE", None))
        on = list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action="AGENCY_MAINTENANCE_ON")
            .values_list("prior_snapshot", "new_snapshot")
        )
        self.assertEqual(len(on), 1)
        self.assertEqual((on[0][0]["maintenance"], on[0][1]["reason"]), (False, "RESTORE"))

    def test_a_restore_takes_over_a_change_s_fence_before_its_agency_transaction(self):
        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        call_command(
            "agency_maintenance", agency=TEST_AGENCY_ID, on=True, restore=True, stdout=StringIO()
        )
        self.assertEqual(self.fence(), (True, "RESTORE", None))
        self.assertIsNone(self.end(change))
        on = RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(action="AGENCY_MAINTENANCE_ON")
        self.assertEqual(on.count(), 1)  # the takeover under the lock, recorded once

    def test_an_override_still_lowers_a_fence_whose_agency_transaction_has_not_committed(self):
        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        schema.set_maintenance(TEST_AGENCY_ID, False)
        self.assertEqual(self.fence(), (False, "", None))
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).applied, 1)
        self.assert_applied(change)

    def test_a_run_stopped_after_the_agency_transaction_is_not_applied_twice(self):
        change = self.record(effective_at=self.at(hours=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        zone_change.apply_zone_change(TEST_AGENCY_ID, zone_changes._spec(change))
        self.assertEqual(self.zone(), NEW_YORK)
        self.assertEqual(self.agency().station_zone, "UTC")  # one database changed, still fenced
        result = zone_changes.run(now=self.at(minutes=30))
        self.assertEqual((result.applied, result.alerts), (1, []))
        self.assert_applied(change)
        self.assertEqual(ScheduleRule.objects.filter(slot="test-0600").count(), 2)

    def test_a_rolled_back_routing_transaction_keeps_the_fence_until_a_run_completes_it(self):
        change = self.record(effective_at=self.at(hours=1))
        real = schema.lower_zone_fence

        def fail_when_applying(agency_id, operation_id, audit=None, also=None):
            if also:
                raise DatabaseError("synthetic routing failure")
            return real(agency_id, operation_id, audit=audit, also=also)

        with mock.patch.object(zone_changes, "lower_zone_fence", side_effect=fail_when_applying):
            result = zone_changes.run(now=self.at(hours=2))
        self.assertIn("its fence stays raised", result.alerts[0])
        self.assertEqual(self.fence(), (True, "ZONE", str(change.operation_id)))
        self.assertIsNone(self.end(change))
        self.assertEqual(self.zone(), NEW_YORK)
        result = zone_changes.run(now=self.at(hours=2))
        self.assertEqual((result.applied, result.alerts), (1, []))
        self.assert_applied(change)
        again = zone_changes.run(now=self.at(hours=3))
        self.assertEqual((again.applied, again.alerts), (0, []))
        self.assertEqual(self.zone_receipts(), 1)

    def test_a_zone_fence_with_no_pending_change_alerts(self):
        change = self.record()
        self.assertEqual(self.apply(change), "APPLIED")
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        result = zone_changes.run()
        self.assertEqual(result.applied, 0)
        self.assertIn("not pending", result.alerts[0])
        with self.assertRaises(CommandError):
            call_command("apply_zone_changes", stdout=StringIO(), stderr=StringIO())
        schema.set_maintenance(TEST_AGENCY_ID, False)
        self.assertEqual(zone_changes.run().alerts, [])

    def test_a_migration_under_a_zone_fence_records_and_leaves_it(self):
        change = self.record(effective_at=self.at(days=1))
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        self.assertFalse(schema.finish_migration(TEST_AGENCY_ID))
        self.assertEqual(self.fence(), (True, "ZONE", str(change.operation_id)))
        with self.assertRaises(ValueError):
            schema.set_maintenance(TEST_AGENCY_ID, True, schema.FENCE_ZONE)

    # --- database guards -------------------------------------------------------------------

    def zone_receipt(self, service="operator.zone_change"):
        key = zone_change.job_key(new_id())
        with transaction.atomic():
            return append_receipt(
                organization=self.org,
                operation_id=str(
                    worker_operation_id(str(self.org.pk), service, zone_change.COMMAND_TYPE, key)
                ),
                service_identity=service,
                job_key=key,
                command_type=zone_change.COMMAND_TYPE,
                request_digest="0" * 64,
                response_status=200,
                response_body={},
                correlation_id=str(uuid4()),
            )

    def refused(self, operation, message):
        with self.assertRaisesMessage(DatabaseError, message), transaction.atomic():
            operation()

    def test_the_schedule_guard_accepts_a_zone_change_only_from_its_command_in_the_zone(self):
        def revision(receipt, zone="UTC"):
            current = ScheduleRule.objects.filter(slot="test-0600").order_by("-revision").first()
            return ScheduleRule.objects.create(
                organization=self.org,
                command=receipt,
                actor_user=None,
                actor_roles_at_time=[],
                recorded_at=receipt.recorded_at,
                slot="test-0600",
                revision=current.revision + 1,
                effective_at=self.at(days=5),
                zone=zone,
                recurrence="DAILY",
                wall_time=current.wall_time,
            )

        other = self.zone_receipt(service="operator.schedules")
        self.refused(lambda: revision(other), "schedule evidence mismatch")
        receipt = self.zone_receipt()
        self.refused(lambda: revision(receipt, zone=NEW_YORK), "schedule station zone mismatch")
        with transaction.atomic():
            self.assertEqual(revision(receipt).revision, 2)

    def test_the_obligation_guards_accept_only_a_retirement_of_an_untouched_obligation(self):
        receipt = self.zone_receipt()
        obligation = self.obligations()[0]

        def determination(**overrides):
            fields = {
                "id": new_id(),
                "organization": self.org,
                "command": receipt,
                "recorded_at": receipt.recorded_at,
                "actor_user": None,
                "actor_roles_at_time": [],
                "service_identity": receipt.service_identity,
                "job_key": receipt.job_key,
                "obligation_id": str(obligation.pk),
                "vehicle_id": str(obligation.vehicle_id),
                "due_at": obligation.due_at,
                "determination_type": "SUPERSEDED",
                "explanation": "Synthetic zone change.",
                "evaluated_inputs": {},
            }
            fields.update(overrides)
            return ObligationDetermination.objects.create(**fields)

        self.refused(
            lambda: determination(determination_type="WAIVED"), "invalid zone change retirement"
        )
        self.refused(lambda: determination(explanation=" "), "invalid zone change retirement")
        tail = ObligationSelection.objects.get(selected_obligation=obligation)

        def selection(kind, determination_id=None):
            return ObligationSelection.objects.create(
                id=new_id(),
                organization=self.org,
                vehicle_id=tail.vehicle_id,
                item_id=tail.item_id,
                kit_key=tail.kit_key,
                due_at=tail.due_at,
                sequence=2,
                selection_type=kind,
                selected_obligation=None,
                previous_selection=tail,
                supersession_determination_id=determination_id,
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=None,
                actor_roles_at_time=[],
                service_identity=receipt.service_identity,
                job_key=receipt.job_key,
            )

        self.refused(lambda: selection("REPLACE"), "selection receipt attribution mismatch")
        with transaction.atomic():
            first = determination()
            selection("RETIRE", first.pk)
        # Once anything is recorded against the obligation, a zone change cannot retire it.
        self.refused(lambda: determination(), "invalid zone change retirement")

    def test_the_routing_guards_keep_one_pending_change_and_the_fence_order(self):
        change = self.record(effective_at=self.at(days=1))

        def insert_change():
            change_id = new_id()
            record_change(
                operation_id=(operation := new_id()),
                actor=RoutingActor.operator("synthetic"),
                action=zone_changes.RECORDED,
                target=(zone_changes.TARGET, change_id),
                agency=TEST_AGENCY_ID,
                prior=None,
                new={"synthetic": True},
                apply=lambda: AgencyZoneChange.objects.using(ROUTING_ALIAS).create(
                    id=change_id,
                    agency_id=TEST_AGENCY_ID,
                    operation_id=operation,
                    old_zone="UTC",
                    new_zone="America/Chicago",
                    effective_at=self.at(days=2),
                    reason="Synthetic.",
                    operator="synthetic",
                    recorded_at=self.clock.now,
                ),
            )

        def insert_end(outcome):
            operation = new_id()
            record_change(
                operation_id=operation,
                actor=RoutingActor.operator("synthetic"),
                action=f"AGENCY_ZONE_CHANGE_{outcome}",
                target=(zone_changes.TARGET, str(change.pk)),
                agency=TEST_AGENCY_ID,
                prior=None,
                new={"synthetic": True},
                apply=lambda: AgencyZoneChangeEnd.objects.using(ROUTING_ALIAS).create(
                    change=change,
                    outcome=outcome,
                    ended_at=self.clock.now,
                    operator="synthetic",
                    operation_id=operation,
                ),
            )

        def routing_refused(operation, message):
            with (
                self.assertRaisesMessage(DatabaseError, message),
                transaction.atomic(using=ROUTING_ALIAS),
            ):
                operation()

        routing_refused(insert_change, "the agency already has a pending zone change")
        routing_refused(lambda: insert_end("APPLIED"), "an applied zone change needs the new zone")
        with self.assertRaisesMessage(DatabaseError, "a zone change end needs its audit event"):
            with transaction.atomic(using=ROUTING_ALIAS):
                AgencyZoneChangeEnd.objects.using(ROUTING_ALIAS).create(
                    change=change,
                    outcome="CANCELLED",
                    ended_at=self.clock.now,
                    operator="synthetic",
                    operation_id=new_id(),
                )
        schema.raise_zone_fence(TEST_AGENCY_ID, change.operation_id)
        routing_refused(
            lambda: insert_end("CANCELLED"), "the fence is still held for the zone change"
        )
        with self.assertRaises(AppendOnly):
            AgencyZoneChange.objects.using(ROUTING_ALIAS).filter(pk=change.pk).update(reason="x")


# --- Part 2: the Administrators' notice and the console's list (issue #481) --------------------

ADMINS = ["chief@agency.example.test", "deputy@agency.example.test"]
NOTICE_KEY = Fernet.generate_key().decode()


class NoticeTransport:
    """Records each message; addresses in `fail` raise that address's code."""

    sent = []
    fail = {}

    def send(self, relay, password, recipients, subject, body, headers=None):
        (address,) = recipients
        if address in NoticeTransport.fail:
            raise SendFailure(NoticeTransport.fail[address])
        NoticeTransport.sent.append({"to": address, "subject": subject, "body": body})


@override_settings(
    CYA_MAIL_RELAY_KEY=NOTICE_KEY,
    CYA_MAIL_RELAY_TRANSPORT="cya.routing.test_zone_changes.NoticeTransport",
)
class ZoneChangeNoticeTests(ZoneCase):
    def setUp(self):
        super().setUp()
        NoticeTransport.sent = []
        NoticeTransport.fail = {}
        self.admins = list(ADMINS)
        patcher = mock.patch.object(
            zone_notices, "administrator_addresses", side_effect=lambda agency: self.admins
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def relay(self):
        ServerRelay.objects.using(ROUTING_ALIAS).create(
            id=1,
            host="smtp-relay.example.test",
            port=587,
            tls_mode="STARTTLS",
            auth_mode="PASSWORD",
            username="relay-user",
            password_ciphertext=encrypt_password("synthetic-relay-password"),  # synthetic
            sender="alerts@example.test",
            operator_addresses=["operator@example.test"],
            deputy_addresses=[],
            revision=1,
        )

    def command(self, **options):
        out, err = StringIO(), StringIO()
        call_command("change_agency_zone", agency=TEST_AGENCY_ID, stdout=out, stderr=err, **options)
        return out.getvalue(), err.getvalue()

    def notices(self, event):
        return list(
            AgencyZoneChangeNotice.objects.using(ROUTING_ALIAS)
            .filter(event=event)
            .order_by("attempted_at", "id")
            .values_list("outcome", flat=True)
        )

    def notice_events(self):
        return list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action__startswith="ZONE_CHANGE_NOTICE_")
            .order_by("recorded_at", "id")
            .values_list("action", flat=True)
        )

    def test_recording_and_cancelling_email_the_administrators_once(self):
        self.relay()
        out, err = self.command(
            zone=NEW_YORK, effective_at=self.at(days=1).isoformat(), reason=REASON
        )
        self.assertIn("recorded notice sent to the agency's Administrators", out)
        self.assertEqual(err, "")
        self.assertEqual(sorted(m["to"] for m in NoticeTransport.sent), ADMINS)
        message = NoticeTransport.sent[0]
        self.assertIn("America/New_York", message["subject"])
        # The old and new zones and the effective instant, in each zone and in UTC; no reason.
        self.assertIn("from UTC to America/New_York", message["body"])
        self.assertIn(
            "effective 2026-06-02 00:00 UTC time (2026-06-01 20:00 America/New_York time; "
            "2026-06-02 00:00 UTC)",
            message["body"],
        )
        self.assertNotIn(REASON, message["body"])
        self.assertEqual(self.notices("RECORDED"), ["SENT", "SENT"])
        self.assertEqual(self.notice_events(), [zone_notices.NOTICE_SENT])
        # Copied to the agency's audit log through the outbox; the change's own events unchanged.
        self.assertTrue(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS)
            .filter(event__action=zone_notices.NOTICE_SENT, agency_id=TEST_AGENCY_ID)
            .exists()
        )
        self.assertEqual(self.actions(), [zone_changes.RECORDED])
        # A rerun of the job sends nothing more.
        result = zone_changes.run(now=self.at(hours=1))
        self.assertEqual((result.alerts, result.notice_alerts), ([], []))
        self.assertEqual(len(NoticeTransport.sent), 2)
        out, err = self.command(cancel=True, reason="Synthetic cancel.")
        self.assertIn("cancelled notice sent", out)
        self.assertEqual(len(NoticeTransport.sent), 4)
        self.assertIn("was cancelled", NoticeTransport.sent[-1]["subject"])
        self.assertIn("The agency stays in UTC.", NoticeTransport.sent[-1]["body"])
        self.assertEqual(self.notices("CANCELLED"), ["SENT", "SENT"])
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).notice_alerts, [])
        self.assertEqual(len(NoticeTransport.sent), 4)

    def test_a_failed_send_blocks_nothing_and_is_retried_for_those_not_reached(self):
        self.relay()
        NoticeTransport.fail = {ADMINS[0]: "DEFERRED"}
        out, err = self.command(zone=NEW_YORK, effective_at="now", reason=REASON)
        # The change was still applied; the failure is reported, not raised.
        self.assertIn("applied at", out)
        self.assertIn("not sent to every recipient (DEFERRED); apply_zone_changes retries", err)
        self.assertNotIn("chief", err)
        self.assert_applied(AgencyZoneChange.objects.using(ROUTING_ALIAS).get())
        self.assertEqual([m["to"] for m in NoticeTransport.sent], [ADMINS[1]])
        self.assertEqual(self.notice_events(), [zone_notices.NOTICE_FAILED])
        # Within the retry interval the job only alerts; an Administrator added since is told too.
        self.admins.append("new@agency.example.test")
        with self.assertRaises(CommandError):
            call_command("apply_zone_changes", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(
            [m["to"] for m in NoticeTransport.sent], [ADMINS[1], "new@agency.example.test"]
        )
        result = zone_changes.run(now=self.at(hours=2))
        self.assertEqual(len(result.notice_alerts), 1)
        self.assertIn("DEFERRED", result.notice_alerts[0])
        self.assertEqual(len(NoticeTransport.sent), 2)
        NoticeTransport.fail = {}
        self.assertEqual(zone_changes.run(now=self.at(hours=4)).notice_alerts, [])
        self.assertEqual(NoticeTransport.sent[-1]["to"], ADMINS[0])
        self.assertEqual(zone_changes.run(now=self.at(hours=6)).notice_alerts, [])
        self.assertEqual(len(NoticeTransport.sent), 3)
        self.assertEqual(self.notices("RECORDED").count("SENT"), 3)

    def test_a_refusal_is_retried_since_the_relay_may_refuse_every_message(self):
        # PR #497 review: the relay maps any 5xx, including a sender or policy refusal, to
        # REJECTED, so a refusal is not taken as final for that recipient.
        self.relay()
        NoticeTransport.fail = {address: "REJECTED" for address in ADMINS}
        change = self.record(effective_at=self.at(days=1))
        with zone_changes.job_lock():
            problems = zone_notices.send_notice(change, "RECORDED", now=self.at(hours=1))
        self.assertEqual(len(problems), 1)
        self.assertIn("not sent to every recipient (REJECTED)", problems[0])
        self.assertEqual(self.notice_events(), [zone_notices.NOTICE_FAILED])
        NoticeTransport.fail = {}
        self.assertIn(
            "to retry", zone_changes.run(now=self.at(hours=1, minutes=30)).notice_alerts[0]
        )
        self.assertEqual(zone_changes.run(now=self.at(hours=3)).notice_alerts, [])
        self.assertEqual(sorted(m["to"] for m in NoticeTransport.sent), ADMINS)

    def test_a_batch_stopped_partway_is_completed_by_the_next_run(self):
        # PR #497 review: rows are written per send, so a stop leaves some recipients untried.
        self.relay()
        change = self.record(effective_at=self.at(days=1))
        AgencyZoneChangeNotice(
            change=change,
            event="RECORDED",
            recipient_digest=offboarding_jobs.recipient_digest(ADMINS[0]),
            outcome="SENT",
            attempted_at=self.at(),
        ).save(using=ROUTING_ALIAS)
        self.assertEqual(zone_changes.run(now=self.at(hours=1)).notice_alerts, [])
        self.assertEqual([m["to"] for m in NoticeTransport.sent], [ADMINS[1]])

    def test_a_change_cancelled_before_its_notice_went_out_sends_neither(self):
        out, err = self.command(
            zone=NEW_YORK, effective_at=self.at(days=1).isoformat(), reason=REASON
        )
        self.assertIn("SERVER_RELAY_NOT_SET", err)
        self.command(cancel=True, reason="Synthetic cancel.")
        self.relay()
        self.assertEqual(zone_changes.run(now=self.at(hours=1)).notice_alerts, [])
        self.assertEqual(NoticeTransport.sent, [])

    def test_attempts_are_not_recorded_without_their_audit_event(self):
        # Codex on PR #497: a batch's attempts commit only with its audit event. If the event
        # cannot be written, no recipient counts as reached, so the next run sends again.
        self.command(zone=NEW_YORK, effective_at=self.at(days=1).isoformat(), reason=REASON)
        self.relay()
        with mock.patch.object(zone_notices, "record_change", side_effect=RuntimeError("audit")):
            result = zone_changes.run(now=self.at(hours=1))
        self.assertEqual(len(NoticeTransport.sent), 2)
        self.assertEqual(len(result.notice_alerts), 1)
        self.assertIn("recorded notice failed (RuntimeError)", result.notice_alerts[0])
        self.assertEqual(self.notices("RECORDED"), [])
        self.assertEqual(self.notice_events(), [])
        result = zone_changes.run(now=self.at(hours=2))
        self.assertEqual(result.notice_alerts, [])
        self.assertEqual(sorted(m["to"] for m in NoticeTransport.sent[2:]), ADMINS)
        self.assertEqual(self.notices("RECORDED"), ["SENT", "SENT"])
        self.assertEqual(self.notice_events(), [zone_notices.NOTICE_SENT])

    def test_a_cancellation_waits_for_a_notice_being_sent(self):
        # Codex on PR #497: a sender checks that the change is not cancelled, then sends; a
        # cancellation committing in between would leave Administrators told of a change that
        # was cancelled. The cancellation takes the job's lock, which the sender holds.
        self.command(zone=NEW_YORK, effective_at=self.at(days=1).isoformat(), reason=REASON)
        self.relay()
        change = AgencyZoneChange.objects.using(ROUTING_ALIAS).get()
        outcome = []
        real_send = NoticeTransport.send

        def cancel_elsewhere():
            try:
                zone_changes.cancel_zone_change(TEST_AGENCY_ID, reason="Synthetic cancel.")
                outcome.append("cancelled")
            except zone_changes.ZoneChangeRefused as refused:
                outcome.append(refused.code)
            except Exception as error:  # reported below
                outcome.append(repr(error))
            finally:
                connections.close_all()

        def send_while_a_cancel_is_tried(transport, *args, **kwargs):
            if not outcome:
                other = threading.Thread(target=cancel_elsewhere)
                other.start()
                other.join(30)
                self.assertFalse(other.is_alive())
            return real_send(transport, *args, **kwargs)

        with (
            mock.patch.object(zone_changes, "CANCEL_LOCK_WAIT_SECONDS", 1),
            mock.patch.object(NoticeTransport, "send", send_while_a_cancel_is_tried),
        ):
            self.assertEqual(zone_changes.run(now=self.at(hours=1)).notice_alerts, [])
        # Refused while the notice was being sent: nothing was cancelled behind it.
        self.assertEqual(outcome, ["zone_job_busy"])
        self.assertIsNone(self.end(change))
        self.assertEqual(sorted(m["to"] for m in NoticeTransport.sent), ADMINS)
        # Once the run has ended, the cancellation goes through and is announced.
        out, err = self.command(cancel=True, reason="Synthetic cancel.")
        self.assertIn("cancelled notice sent", out)
        self.assertEqual(self.end(change).outcome, AgencyZoneChangeEnd.CANCELLED)

    def test_without_a_relay_the_job_alerts_until_seven_days_have_passed(self):
        out, err = self.command(
            zone=NEW_YORK, effective_at=self.at(days=30).isoformat(), reason=REASON
        )
        self.assertIn("recorded pending", out)
        self.assertIn("(SERVER_RELAY_NOT_SET); apply_zone_changes retries it", err)
        result = zone_changes.run(now=self.at(days=6))
        self.assertEqual(result.alerts, [])
        self.assertEqual(len(result.notice_alerts), 1)
        self.assertIn("SERVER_RELAY_NOT_SET", result.notice_alerts[0])
        self.assertEqual(zone_changes.run(now=self.at(days=8)).notice_alerts, [])
        self.assertEqual(AgencyZoneChangeNotice.objects.using(ROUTING_ALIAS).count(), 0)
        self.assertEqual(self.notice_events(), [])

    def test_a_relay_set_later_sends_the_notice_on_the_next_run(self):
        self.record(effective_at=self.at(days=1))
        self.admins = []
        self.relay()
        result = zone_changes.run(now=self.at(hours=1))
        self.assertIn("NO_RECIPIENTS", result.notice_alerts[0])
        self.admins = list(ADMINS)
        self.assertEqual(zone_changes.run(now=self.at(hours=2)).notice_alerts, [])
        self.assertEqual(sorted(m["to"] for m in NoticeTransport.sent), ADMINS)

    def test_notice_rows_are_append_only(self):
        self.relay()
        change = self.record(effective_at=self.at(days=1))
        with zone_changes.job_lock():
            zone_notices.send_notice(change, "RECORDED")
        notice = AgencyZoneChangeNotice.objects.using(ROUTING_ALIAS).first()
        with self.assertRaises(AppendOnly):
            notice.delete()
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            with connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute(
                    "UPDATE routing_agency_zone_change_notice SET outcome = 'X' WHERE id = %s",
                    [str(notice.pk)],
                )

    def test_the_console_lists_past_and_pending_changes_read_only(self):
        first = self.record(effective_at=self.at(days=1))
        zone_changes.cancel_zone_change(TEST_AGENCY_ID, reason="Synthetic cancel.")
        applied = self.record(zone="America/Chicago")
        self.assertEqual(self.apply(applied), "APPLIED")
        pending = zone_changes.record_zone_change(
            TEST_AGENCY_ID,
            new_zone=NEW_YORK,
            effective_at=self.at(days=5),
            reason="Synthetic <b>later</b> change.",
            operator="synthetic-operator",
        )
        rows = domains_views._zone_changes(TEST_AGENCY_ID)
        self.assertEqual(
            [(r["old_zone"], r["new_zone"], r["status"]) for r in rows],
            [
                ("America/Chicago", NEW_YORK, "Pending"),
                ("UTC", NEW_YORK, "Cancelled"),
                ("UTC", "America/Chicago", "Applied"),
            ],
        )
        self.assertEqual(rows[1]["effective_at"], "2026-06-02 00:00 UTC")
        self.assertEqual(rows[1]["reason"], first.reason)
        request = RequestFactory().get(f"/system-admin/agencies/{TEST_AGENCY_ID}/")
        request.cya_system_admin = make_admin()
        body = domains_views.agency(request, TEST_AGENCY_ID).content.decode()
        self.assertIn('<h3 id="agency-zone-changes">Zone changes</h3>', body)
        self.assertIn("Synthetic &lt;b&gt;later&lt;/b&gt; change.", body)
        self.assertIn('<span class="pill pill-wait">Pending</span>', body)
        self.assertIn('<span class="pill pill-ok">Applied</span>', body)
        self.assertNotIn('name="station_zone"', body)
        self.assertEqual(str(pending.agency_id), TEST_AGENCY_ID)

    def test_an_agency_with_no_zone_change_shows_no_list(self):
        request = RequestFactory().get(f"/system-admin/agencies/{TEST_AGENCY_ID}/")
        request.cya_system_admin = make_admin()
        body = domains_views.agency(request, TEST_AGENCY_ID).content.decode()
        self.assertNotIn("agency-zone-changes", body)
