"""Delivering routing audit events into agency audit logs (SPEC 9.0.0 TEN-9; issue #368, part B).

The other agency's database is a clone made for the class, so its audit rows persist from test to
test within the class; every test uses new events and counts only its own.
"""

import copy
import io
import json
import uuid
from contextlib import nullcontext
from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, connections, transaction
from django.db.utils import load_backend
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from cya.accounts.models import Organization
from cya.core.models import AuditEvent
from cya.routing import schema
from cya.routing.audit import (
    AGENCY_SNAPSHOT_BYTES,
    RoutingActor,
    agency_audit_row,
    record_change,
)
from cya.routing.audit_delivery import NotReconcilable, deliver, overdue, reconcile
from cya.routing.context import ROUTING_ALIAS, use_agency
from cya.routing.models import (
    Agency,
    RoutingAuditDelivery,
    RoutingAuditEvent,
    RoutingAuditOutbox,
)
from cya.routing.names import database_name
from cya.routing.tests import OTHER_AGENCY_ID, OtherAgencyDatabase
from cya.testing.agency import TEST_AGENCY_ID

ADMIN = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
# Registered, but its database was never created: delivery to it always fails.
MISSING_AGENCY_ID = "00000000-0000-4000-8000-0000000003b3"


def new_op():
    return str(uuid.uuid4())


def second_routing_connection():
    """Another session on the test routing database, to hold a named lock against this one."""
    settings_dict = copy.deepcopy(connections.settings[ROUTING_ALIAS])
    settings_dict["NAME"] = connections[ROUTING_ALIAS].settings_dict["NAME"]
    return load_backend(settings_dict["ENGINE"]).DatabaseWrapper(settings_dict, "lock_holder")


class DeliveryCase(OtherAgencyDatabase, TransactionTestCase):
    def setUp(self):
        # Delivery is core, and these tests count every routing audit event.
        self.register_agencies(modules=False)
        self.addCleanup(schema.forget)
        self.ensure_organization()

    def ensure_organization(self):
        """The agency's one organization row, whose id is the agency id (TEN-3)."""
        with use_agency(OTHER_AGENCY_ID, self.other_name):
            Organization.objects.get_or_create(
                id=OTHER_AGENCY_ID, defaults={"name": "Agency B", "station_zone": "UTC"}
            )

    def record(self, agency=OTHER_AGENCY_ID, *, recorded_at=None, outbox_id=None, **changes):
        fields = {
            "operation_id": new_op(),
            "actor": RoutingActor.system_admin(ADMIN, "Pat"),
            "action": "AGENCY_MODULES_CHANGE",
            "target": ("agency", agency),
            "agency": agency,
            "prior": {"modules": []},
            "new": {"modules": ["kits"]},
        }
        fields.update(changes)
        with transaction.atomic(using=ROUTING_ALIAS):
            time_patch = (
                mock.patch("cya.routing.audit.timezone.now", return_value=recorded_at)
                if recorded_at is not None
                else nullcontext()
            )
            if outbox_id is None:
                id_patch = nullcontext()
            else:
                save_outbox = RoutingAuditOutbox.save

                def save_with_id(outbox, *args, **kwargs):
                    outbox.pk = outbox_id
                    return save_outbox(outbox, *args, **kwargs)

                id_patch = mock.patch.object(RoutingAuditOutbox, "save", new=save_with_id)
            with time_patch, id_patch:
                return record_change(**fields).event

    def agency_row(self, event_id):
        with use_agency(OTHER_AGENCY_ID, self.other_name):
            return AuditEvent.objects.filter(pk=event_id).first()

    def delivered(self, event):
        return RoutingAuditDelivery.objects.filter(outbox__event=event).count()

    def deliver(self, limit=200, alert_minutes=60, now=None):
        return deliver(limit=limit, alert_minutes=alert_minutes, now=now)


class DeliverTests(DeliveryCase):
    def test_a_pending_row_is_copied_and_then_recorded_as_delivered(self):
        event = self.record()
        result = self.deliver()
        self.assertEqual((result.delivered, result.present, result.mismatched), (1, 0, []))
        self.assertEqual(result.skipped, {})
        self.assertEqual(self.delivered(event), 1)
        row = self.agency_row(event.pk)
        self.assertEqual(row.organization_id, OTHER_AGENCY_ID)
        self.assertEqual((row.target_type, row.target_id), ("ORGANIZATION", OTHER_AGENCY_ID))
        self.assertEqual(row.service_identity, "routing-audit")
        self.assertEqual(row.job_key, f"routing-audit:{event.operation_id}")
        self.assertIsNone(row.actor_user_id)
        self.assertEqual(row.new_snapshot["values"]["actor"]["label"], "Pat")
        self.assertEqual(row.new_snapshot["values"]["state"], {"modules": ["kits"]})
        # The next run has nothing to do.
        again = self.deliver()
        self.assertEqual((again.delivered, again.present), (0, 0))
        self.assertEqual(self.delivered(event), 1)

    def test_a_row_already_in_the_agency_is_compared_and_recorded_once(self):
        """A run that wrote the agency row but failed before recording the delivery."""
        event = self.record()
        with use_agency(OTHER_AGENCY_ID, self.other_name):
            AuditEvent(**agency_audit_row(event)).save(force_insert=True)
        result = self.deliver()
        self.assertEqual((result.delivered, result.present), (0, 1))
        self.assertEqual(self.delivered(event), 1)

    def test_a_different_row_with_the_events_id_is_a_mismatch_and_not_delivered(self):
        event = self.record()
        forged = {**agency_audit_row(event), "action": "SOMETHING_ELSE"}
        with use_agency(OTHER_AGENCY_ID, self.other_name):
            AuditEvent(**forged).save(force_insert=True)
        result = self.deliver()
        self.assertEqual(result.mismatched, [(OTHER_AGENCY_ID, event.pk)])
        self.assertEqual(self.delivered(event), 0)
        self.assertEqual(self.agency_row(event.pk).action, "SOMETHING_ELSE")  # not overwritten
        with self.assertRaisesRegex(CommandError, "differ from their routing events"):
            call_command("deliver_routing_audit", stdout=io.StringIO())

    def test_a_backlogged_agency_takes_only_its_share_of_the_limit(self):
        """An agency whose backlog is older and at least the limit does not keep another agency
        waiting (Codex, PR #407): each gets an equal share of the run."""
        self.use_test_agency()
        backlog = [self.record(agency=TEST_AGENCY_ID) for _ in range(4)]
        event = self.record()
        result = self.deliver(limit=2)
        self.assertEqual(result.delivered, 2)
        self.assertEqual(self.delivered(event), 1)
        self.assertEqual([self.delivered(row) for row in backlog], [1, 0, 0, 0])

    def test_agencies_take_turns_when_they_outnumber_the_limit(self):
        """With limit 1 and an older backlog that keeps growing in one agency, the other agency is
        served in the next run, not never (Codex, PR #407): least recently served goes first."""
        self.use_test_agency()
        backlog = [self.record(agency=TEST_AGENCY_ID) for _ in range(2)]
        event = self.record()
        self.assertEqual(self.deliver(limit=1).delivered, 1)
        self.assertEqual(self.delivered(backlog[0]), 1)  # never served before; oldest row
        self.record(agency=TEST_AGENCY_ID)  # the backlog grows, and its next row is still older
        self.assertEqual(self.deliver(limit=1).delivered, 1)
        self.assertEqual(self.delivered(event), 1)
        self.assertEqual(self.delivered(backlog[1]), 0)
        self.assertEqual(self.deliver(limit=1).delivered, 1)
        self.assertEqual(self.delivered(backlog[1]), 1)

    def test_agency_scheduling_uses_oldest_pending_time_before_id(self):
        """An older outbox row wins across unserved agencies even when its id sorts later."""
        self.use_test_agency()
        first_at = timezone.now().replace(microsecond=123_000)
        second_at = first_at + timedelta(microseconds=500)
        uuidv7_ms = f"{int(first_at.timestamp() * 1000):012x}"
        uuidv7_prefix = f"{uuidv7_ms[:8]}-{uuidv7_ms[8:]}"
        first = self.record(
            agency=TEST_AGENCY_ID,
            recorded_at=first_at,
            outbox_id=f"{uuidv7_prefix}-7fff-bfff-ffffffffffff",
        )
        second = self.record(
            recorded_at=second_at,
            outbox_id=f"{uuidv7_prefix}-7000-8000-000000000001",
        )

        self.assertLess(second.outbox.pk, first.outbox.pk)
        self.assertEqual(self.deliver(limit=1).delivered, 1)
        self.assertEqual((self.delivered(first), self.delivered(second)), (1, 0))

    def use_test_agency(self):
        """Deliver to the test agency too. It is the "default" test database, whose append-only
        audit_event refuses the flush's DELETE, so its log is truncated after the test."""
        Organization.objects.create(id=TEST_AGENCY_ID, name="Agency A", station_zone="UTC")

        def empty_test_agency_log():
            with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
                cursor.execute("TRUNCATE TABLE audit_event")

        self.addCleanup(empty_test_agency_log)

    def test_rows_are_delivered_oldest_first_up_to_the_limit(self):
        first_at = timezone.now().replace(microsecond=123_000)
        second_at = first_at + timedelta(microseconds=500)
        uuidv7_ms = f"{int(first_at.timestamp() * 1000):012x}"
        uuidv7_prefix = f"{uuidv7_ms[:8]}-{uuidv7_ms[8:]}"
        # Both ids share the event millisecond; only their random UUIDv7 bits sort in reverse.
        first = self.record(
            recorded_at=first_at, outbox_id=f"{uuidv7_prefix}-7fff-bfff-ffffffffffff"
        )
        second = self.record(
            recorded_at=second_at, outbox_id=f"{uuidv7_prefix}-7000-8000-000000000001"
        )
        self.assertEqual(first.recorded_at, first_at)
        self.assertEqual(second.recorded_at, second_at)
        self.assertLess(first.outbox.created_at, second.outbox.created_at)
        self.assertLess(second.outbox.pk, first.outbox.pk)
        self.assertEqual(self.deliver(limit=1).delivered, 1)
        self.assertEqual((self.delivered(first), self.delivered(second)), (1, 0))
        self.assertEqual(self.deliver(limit=1).delivered, 1)
        self.assertEqual(self.delivered(second), 1)

    def test_a_snapshot_at_the_size_limit_is_accepted_by_the_agency(self):
        """record_change's size check measures what the agency's CHECK measures."""
        probe = self.record(new={"pad": ""})
        size = len(json.dumps(agency_audit_row(probe)["new_snapshot"]).encode())
        event = self.record(new={"pad": "x" * (AGENCY_SNAPSHOT_BYTES - size)})
        result = self.deliver()
        self.assertEqual(result.mismatched, [])
        self.assertEqual(self.delivered(event), 1)
        with (
            use_agency(OTHER_AGENCY_ID, self.other_name),
            connections[DEFAULT_DB_ALIAS].cursor() as cursor,
        ):
            cursor.execute(
                "SELECT OCTET_LENGTH(new_snapshot) FROM audit_event WHERE id = %s", [event.pk]
            )
            self.assertEqual(cursor.fetchone()[0], AGENCY_SNAPSHOT_BYTES)

    def test_a_refused_event_without_a_routing_target_is_delivered(self):
        event = self.record(
            target=None, outcome="DENIED", reason_code="NOT_ALLOWED", prior=None, new=None
        )
        self.deliver()
        row = self.agency_row(event.pk)
        self.assertEqual((row.outcome, row.reason_code), ("DENIED", "NOT_ALLOWED"))
        self.assertIsNone(row.prior_snapshot)
        self.assertIsNone(row.new_snapshot["values"]["target"])


class UnavailableAgencyTests(DeliveryCase):
    def setUp(self):
        super().setUp()
        Agency.objects.create(
            id=MISSING_AGENCY_ID,
            name="Agency C synthetic",
            database_name=database_name(MISSING_AGENCY_ID),
            applied_migrations=Agency.objects.get(pk=OTHER_AGENCY_ID).applied_migrations,
        )

    def test_an_unreachable_agency_is_skipped_and_the_others_still_deliver(self):
        lost = self.record(agency=MISSING_AGENCY_ID)
        event = self.record()
        result = self.deliver()
        self.assertEqual(result.delivered, 1)
        self.assertEqual(self.delivered(event), 1)
        self.assertEqual(self.delivered(lost), 0)
        self.assertIn(MISSING_AGENCY_ID, result.skipped)
        self.assertEqual(result.overdue, {})  # not yet past the threshold

    def test_an_unavailable_agencys_backlog_does_not_starve_the_others(self):
        """Its older rows do not use up the limit (Codex, PR #407)."""
        for _ in range(3):
            self.record(agency=MISSING_AGENCY_ID)
        event = self.record()
        result = self.deliver(limit=1)
        self.assertEqual(result.delivered, 1)
        self.assertEqual(self.delivered(event), 1)
        self.assertIn(MISSING_AGENCY_ID, result.skipped)

    def test_a_row_past_the_threshold_alerts_and_names_its_agency(self):
        past = timezone.now() - timedelta(minutes=90)
        with mock.patch("cya.routing.audit.timezone.now", return_value=past):
            self.record(agency=MISSING_AGENCY_ID)
        event = self.record()
        self.assertEqual(overdue(60), {MISSING_AGENCY_ID: 90})
        out = io.StringIO()
        with (
            override_settings(CYA_ROUTING_AUDIT_ALERT_MINUTES=60),
            self.assertRaisesRegex(CommandError, f"{MISSING_AGENCY_ID} \\(90 min\\)"),
        ):
            call_command("deliver_routing_audit", stdout=out)
        # The other agency was still delivered in that run.
        self.assertEqual(self.delivered(event), 1)
        self.assertIn("delivered=1", out.getvalue())
        with override_settings(CYA_ROUTING_AUDIT_ALERT_MINUTES=120):
            call_command("deliver_routing_audit", stdout=io.StringIO())

    def test_a_fenced_busy_or_behind_agency_is_skipped(self):
        event = self.record()
        schema.set_maintenance(OTHER_AGENCY_ID, True)
        self.assertEqual(self.deliver().skipped[OTHER_AGENCY_ID], "fenced")
        self.assertEqual(self.delivered(event), 0)
        schema.set_maintenance(OTHER_AGENCY_ID, False)

        holder = second_routing_connection()
        try:
            with holder.cursor() as cursor:
                cursor.execute(
                    "SELECT GET_LOCK(%s, 0)", [schema.lock_name("agency", OTHER_AGENCY_ID)]
                )
                self.assertEqual(cursor.fetchone()[0], 1)
            self.assertEqual(self.deliver().skipped[OTHER_AGENCY_ID], "busy")
        finally:
            holder.close()
        self.assertEqual(self.delivered(event), 0)

        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(applied_migrations=[])
        self.assertEqual(self.deliver().skipped[OTHER_AGENCY_ID], "behind")
        self.assertEqual(self.delivered(event), 0)

    def test_only_one_run_at_a_time(self):
        self.record()
        holder = second_routing_connection()
        try:
            with holder.cursor() as cursor:
                cursor.execute("SELECT GET_LOCK(%s, 0)", [schema.lock_name("routing-audit")])
            out = io.StringIO()
            call_command("deliver_routing_audit", stdout=out)
            self.assertIn("another delivery run is in progress", out.getvalue())
        finally:
            holder.close()
        self.assertFalse(RoutingAuditDelivery.objects.exists())

    def test_a_dry_run_reports_and_writes_nothing(self):
        self.record(agency=MISSING_AGENCY_ID)
        self.record()
        self.record()
        out = io.StringIO()
        call_command("deliver_routing_audit", "--dry-run", stdout=out)
        self.assertIn("pending=3", out.getvalue())
        self.assertIn(f"{OTHER_AGENCY_ID}=2", out.getvalue())
        self.assertFalse(RoutingAuditDelivery.objects.exists())


class ReconcileTests(DeliveryCase):
    def restore_earlier_copy(self):
        """Replace the agency database with a copy from before any delivery (a restore to T)."""
        connections[DEFAULT_DB_ALIAS].creation.clone_test_db(
            suffix=self.other_name, verbosity=0, keepdb=False
        )
        self.ensure_organization()

    def test_reconcile_rewrites_missing_rows_and_delivers_pending_ones(self):
        before = [self.record(), self.record()]
        self.assertEqual(self.deliver().delivered, 2)
        schema.set_maintenance(OTHER_AGENCY_ID, True)  # an operator's fence (MANUAL)
        pending = self.record()  # queued while fenced: not delivered
        self.restore_earlier_copy()
        for event in before:
            self.assertIsNone(self.agency_row(event.pk))

        result = reconcile(OTHER_AGENCY_ID)
        self.assertEqual(
            (result.present, result.rewritten, result.delivered, result.mismatched),
            (0, 2, 1, []),
        )
        for event in [*before, pending]:
            self.assertIsNotNone(self.agency_row(event.pk))
            self.assertEqual(self.delivered(event), 1)  # no second delivery record

        out = io.StringIO()
        call_command("deliver_routing_audit", "--reconcile-agency", OTHER_AGENCY_ID, stdout=out)
        self.assertIn("present=3 rewritten=0 delivered=0 mismatched=0", out.getvalue())

    def test_a_mismatch_is_reported_and_nothing_is_overwritten(self):
        event = self.record()
        self.deliver()
        schema.set_maintenance(OTHER_AGENCY_ID, True)
        self.restore_earlier_copy()
        with use_agency(OTHER_AGENCY_ID, self.other_name):
            AuditEvent(
                **{**agency_audit_row(event), "reason_code": "TAMPERED", "outcome": "FAILED"}
            ).save(force_insert=True)
        with self.assertRaisesRegex(CommandError, "nothing was overwritten"):
            call_command(
                "deliver_routing_audit", "--reconcile-agency", OTHER_AGENCY_ID, stdout=io.StringIO()
            )
        self.assertEqual(self.agency_row(event.pk).reason_code, "TAMPERED")

    def test_reconcile_needs_an_operators_fence(self):
        self.record()
        with self.assertRaisesRegex(NotReconcilable, "operator"):
            reconcile(OTHER_AGENCY_ID)  # unfenced
        schema.set_maintenance(OTHER_AGENCY_ID, True, schema.FENCE_RESTORE)
        with self.assertRaisesRegex(NotReconcilable, "operator"):
            reconcile(OTHER_AGENCY_ID)  # a restore may still be writing
        with self.assertRaisesRegex(CommandError, "no such agency"):
            call_command(
                "deliver_routing_audit",
                "--reconcile-agency",
                MISSING_AGENCY_ID,
                stdout=io.StringIO(),
            )
        schema.restore_done(OTHER_AGENCY_ID)
        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(applied_migrations=[])
        with self.assertRaisesRegex(NotReconcilable, "behind"):
            reconcile(OTHER_AGENCY_ID)
        self.assertFalse(RoutingAuditDelivery.objects.exists())


class AgencyMaintenanceAuditTests(DeliveryCase):
    def events(self):
        return list(RoutingAuditEvent.objects.order_by("recorded_at", "id"))

    def test_each_fence_change_is_an_operator_event_for_the_agency(self):
        call_command(
            "agency_maintenance",
            "--agency",
            OTHER_AGENCY_ID,
            "--on",
            "--restore",
            "--reason",
            "restore  drill",
            stdout=io.StringIO(),
        )
        call_command(
            "agency_maintenance",
            "--agency",
            OTHER_AGENCY_ID,
            "--restore-done",
            stdout=io.StringIO(),
        )
        call_command(
            "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--off", stdout=io.StringIO()
        )
        on, done, off = self.events()
        self.assertEqual(
            [event.action for event in (on, done, off)],
            ["AGENCY_MAINTENANCE_ON", "AGENCY_MAINTENANCE_RESTORE_DONE", "AGENCY_MAINTENANCE_OFF"],
        )
        for event in (on, done, off):
            self.assertEqual(event.actor_kind, "OPERATOR")
            self.assertEqual(event.agency_id, OTHER_AGENCY_ID)
            self.assertEqual((event.target_type, event.target_id), ("agency", OTHER_AGENCY_ID))
        self.assertRegex(
            on.actor_label, r"^agency_maintenance --on --restore by .+: restore drill$"
        )
        self.assertEqual(on.prior_snapshot, {"maintenance": False, "reason": ""})
        self.assertEqual(on.new_snapshot, {"maintenance": True, "reason": "RESTORE"})
        self.assertEqual(done.new_snapshot, {"maintenance": True, "reason": "MANUAL"})
        self.assertEqual(off.new_snapshot, {"maintenance": False, "reason": ""})
        self.assertEqual(RoutingAuditOutbox.objects.count(), 3)
        # With the fence down they reach the agency's own log.
        self.assertEqual(self.deliver().delivered, 3)
        self.assertEqual(self.agency_row(off.pk).action, "AGENCY_MAINTENANCE_OFF")

    def test_on_records_its_raise_once(self):
        # The raise under the lock leaves the first raise's fence as it is: no second event.
        call_command(
            "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--on", stdout=io.StringIO()
        )
        self.assertEqual([event.action for event in self.events()], ["AGENCY_MAINTENANCE_ON"])
        self.assertEqual(self.fence(), (True, "MANUAL"))

    def test_on_records_its_raise_again_after_a_concurrent_off(self):
        # Codex on PR #496: a concurrent --off may lower the fence between --on's first raise and
        # its raise under the lock. That raise is then a fence change of its own and is recorded,
        # so the audit trail ends with the fence on, as it is.
        from cya.routing.management.commands import agency_maintenance

        real = agency_maintenance.set_maintenance
        interleaved = []

        def off_after_the_first_raise(agency, on, *args, **kwargs):
            result = real(agency, on, *args, **kwargs)
            if on and not kwargs.get("locked") and not interleaved:
                interleaved.append(True)
                call_command(
                    "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--off", stdout=io.StringIO()
                )
                self.assertEqual(self.fence(), (False, ""))
            return result

        with mock.patch.object(agency_maintenance, "set_maintenance", off_after_the_first_raise):
            call_command(
                "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--on", stdout=io.StringIO()
            )
        self.assertEqual(interleaved, [True])
        self.assertEqual(self.fence(), (True, "MANUAL"))
        events = self.events()
        self.assertEqual(
            [event.action for event in events],
            ["AGENCY_MAINTENANCE_ON", "AGENCY_MAINTENANCE_OFF", "AGENCY_MAINTENANCE_ON"],
        )
        self.assertEqual(events[-1].prior_snapshot, {"maintenance": False, "reason": ""})
        self.assertEqual(events[-1].new_snapshot, {"maintenance": True, "reason": "MANUAL"})

    def fence(self):
        agency = Agency.objects.get(pk=OTHER_AGENCY_ID)
        return (agency.maintenance, agency.maintenance_reason)

    def test_a_refused_change_records_nothing(self):
        schema.set_maintenance(OTHER_AGENCY_ID, True, schema.FENCE_RESTORE)
        with self.assertRaisesRegex(CommandError, "held for a restore"):
            call_command(
                "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--off", stdout=io.StringIO()
            )
        with self.assertRaisesRegex(CommandError, "at most 120"):
            call_command(
                "agency_maintenance",
                "--agency",
                OTHER_AGENCY_ID,
                "--restore-done",
                "--reason",
                "x" * 121,
                stdout=io.StringIO(),
            )
        self.assertEqual(self.events(), [])
        self.assertEqual(Agency.objects.get(pk=OTHER_AGENCY_ID).maintenance_reason, "RESTORE")

    def test_a_failed_audit_leaves_the_fence_unchanged(self):
        with (
            mock.patch.object(RoutingAuditOutbox, "save", side_effect=RuntimeError("outbox")),
            self.assertRaises(RuntimeError),
        ):
            call_command(
                "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--on", stdout=io.StringIO()
            )
        self.assertFalse(Agency.objects.get(pk=OTHER_AGENCY_ID).maintenance)
        self.assertEqual(self.events(), [])
