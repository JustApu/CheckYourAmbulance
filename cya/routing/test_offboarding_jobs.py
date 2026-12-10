"""The offboarding job: warnings, the drop and the backup-deletion receipt (SPEC 14.0.0 TEN-14,
AC-44 (3) to (8); issue #335, part C).

The SMTP transport is a stub (CYA_MAIL_RELAY_TRANSPORT) and the agency's Administrators are
patched in, so no agency database is read for them. The drop drops a real database: each test
that drops creates the agency's own (empty) test database first, named as the test runner names
another agency's database. The marker upload runs a stub program that records its arguments.
"""

import json
import os
import stat
import tempfile
import threading
import uuid
from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest import mock

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.notifications.relay import SendFailure, encrypt_password
from cya.routing import audit_delivery, offboarding, offboarding_jobs, schema
from cya.routing.context import ROUTING_ALIAS, Selection, physical_name
from cya.routing.management.commands.for_agencies import selected_agencies
from cya.routing.middleware import AgencyUnavailable, agency_request
from cya.routing.models import (
    Agency,
    AgencyDrop,
    AgencyDropConfirmed,
    AgencyOffboardingEnd,
    AgencyOffboardingNotice,
    AgencyOffboardingWarning,
    AppendOnly,
    BackupDeletionCheck,
    BackupDeletionReceipt,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    RoutingAuditUndeliverable,
    ServerRelay,
)
from cya.routing.test_domains import make_admin, make_agency
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.agency import TEST_SELECTION
from cya.view_as.context import OffboardingContext, _Frame, audit_pending_refusals

KEY = Fernet.generate_key().decode()
STUB = "cya.routing.test_offboarding_jobs.StubTransport"
REASON = "The agency's subscription ended on 2026-12-31."
AGENCY_ADMINS = ["chief@agency.example.test", "deputy@agency.example.test"]
DAY = timedelta(days=1)
BUCKET_ID = "4a48fe8875c6214145260818"
STORE_PREFIX = "prod/"


def rfc3339(instant):
    return instant.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def minute_up(instant):
    """The instant as a warning shows it: to the minute, rounded up, never earlier."""
    if instant.second or instant.microsecond:
        instant = instant.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return instant.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


class StubTransport:
    """Records each message; addresses in `fail` raise that address's code."""

    sent = []
    fail = {}

    def send(self, relay, password, recipients, subject, body, headers=None):
        (address,) = recipients
        if address in StubTransport.fail:
            raise SendFailure(StubTransport.fail[address])
        StubTransport.sent.append({"to": address, "subject": subject, "body": body})


JOB_SETTINGS = override_settings(
    CYA_MAIL_RELAY_KEY=KEY,
    CYA_MAIL_RELAY_TRANSPORT=STUB,
    CYA_BACKUP_BUCKET_ID=BUCKET_ID,
    CYA_BACKUP_STORE_PREFIX=STORE_PREFIX,
)


class JobEnvironment:
    """Mixin: what the offboarding job needs to run in a test (a stub relay, a stub uploader and a
    backup-state directory). The class also needs JOB_SETTINGS. Shared with the lifecycle
    scenario (test_lifecycle_scenario, issue #500), which starts its offboarding later."""

    def set_up_job_environment(self):
        StubTransport.sent = []
        StubTransport.fail = {}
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
        patcher = mock.patch.object(
            offboarding_jobs, "agency_administrator_addresses", return_value=AGENCY_ADMINS
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.upload_dir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.upload_dir, True))
        self.uploads = os.path.join(self.upload_dir, "uploads")
        self.uploader = os.path.join(self.upload_dir, "upload")
        self.write_uploader(0)
        self.backup_state = os.path.join(self.upload_dir, "backup-state")
        state = override_settings(CYA_BACKUP_STATE=self.backup_state)
        state.enable()
        self.addCleanup(state.disable)

    def write_uploader(self, status):
        with open(self.uploader, "w") as handle:
            handle.write(
                "#!/bin/sh\n"
                f'[ -f "$1" ] && [ ! -s "$1" ] && echo "$2" >> "{self.uploads}"\n'
                f"exit {status}\n"
            )
        os.chmod(self.uploader, stat.S_IRWXU)

    def uploaded(self):
        if not os.path.exists(self.uploads):
            return []
        with open(self.uploads) as handle:
            return handle.read().split()

    def run_job(self, now):
        with override_settings(CYA_BACKUP_UPLOAD_COMMAND=[self.uploader]):
            return offboarding_jobs.run(now=now)

    def recipients(self):
        return sorted({*AGENCY_ADMINS, self.admin.email})

    def warnings(self):
        return sorted(
            AgencyOffboardingWarning.objects.using(ROUTING_ALIAS)
            .filter(offboarding=self.row)
            .values_list("days", flat=True)
        )

    def events(self, action):
        return list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action=action)
            .order_by("recorded_at", "id")
        )

    def state(self):
        return Agency.objects.using(ROUTING_ALIAS).get(pk=self.agency.pk).state

    def create_database(self):
        physical = physical_name(self.agency.database_name)
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(f"CREATE DATABASE `{physical}`")
        self.addCleanup(self.drop_physical, physical)
        return physical

    def drop_physical(self, physical):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS `{physical}`")

    def exists(self, physical):
        return offboarding_jobs._database_exists(physical)

    def send_all_warnings(self):
        """Every warning, the 1-day one exactly 24 hours before the due instant."""
        self.run_job(self.due - DAY)
        self.assertEqual(self.warnings(), [1, 7, 14, 30])


@JOB_SETTINGS
class JobCase(JobEnvironment, RoutingAuditCleanup, TransactionTestCase):
    """An agency whose offboarding started 100 days ago: its drop is due."""

    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()
        self.agency = make_agency()
        self.set_up_job_environment()
        self.started = timezone.now().replace(microsecond=0) - timedelta(days=100)
        self.row = offboarding.start_offboarding(
            str(self.agency.pk),
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            reason=REASON,
            now=self.started,
        )
        self.due = self.row.drop_due_at


class WarningTests(JobCase):
    def test_each_warning_is_sent_once_when_its_time_comes(self):
        self.assertEqual(self.run_job(self.due - 31 * DAY).warnings_sent, 0)
        result = self.run_job(self.due - 30 * DAY)
        self.assertEqual((result.warnings_sent, result.alerts), (1, []))
        self.assertEqual(self.warnings(), [30])
        self.assertEqual(sorted(m["to"] for m in StubTransport.sent), self.recipients())
        self.assertIn("in 30 days", StubTransport.sent[0]["subject"])
        self.assertIn(self.agency.name, StubTransport.sent[0]["subject"])
        self.assertEqual(self.run_job(self.due - 29 * DAY).warnings_sent, 0)
        self.assertEqual(len(StubTransport.sent), 3)
        for days in (14, 7, 1):
            self.run_job(self.due - days * DAY)
        self.assertEqual(self.warnings(), [1, 7, 14, 30])
        self.assertEqual(len(StubTransport.sent), 12)
        self.assertIn("in 1 day", StubTransport.sent[-1]["subject"])
        (event,) = self.events(offboarding_jobs.WARNING_SENT)[:1]
        self.assertEqual(event.agency_id, str(self.agency.pk))
        self.assertEqual(event.new_snapshot["days"], 30)
        self.assertEqual(event.new_snapshot["recipients"], 3)

    def test_a_missed_warning_is_sent_at_the_next_run(self):
        result = self.run_job(self.due - 6 * DAY)
        self.assertEqual(result.warnings_sent, 3)
        self.assertEqual(self.warnings(), [7, 14, 30])

    def test_a_failed_send_is_retried_only_for_the_recipients_not_reached(self):
        StubTransport.fail = {AGENCY_ADMINS[1]: "DEFERRED"}
        result = self.run_job(self.due - 30 * DAY)
        self.assertEqual(result.warnings_sent, 0)
        self.assertEqual(len(result.alerts), 1)
        self.assertIn("DEFERRED", result.alerts[0])
        self.assertEqual(self.warnings(), [])
        (failed,) = self.events(offboarding_jobs.WARNING_FAILED)
        self.assertEqual(failed.outcome, "FAILED")
        self.assertEqual(failed.new_snapshot["sent"], 2)
        StubTransport.fail = {}
        self.assertEqual(self.run_job(self.due - 30 * DAY + timedelta(hours=1)).alerts, [])
        self.assertEqual(self.warnings(), [30])
        self.assertEqual(
            sorted(m["to"] for m in StubTransport.sent), self.recipients()
        )  # each once

    def test_a_permanent_refusal_counts_as_sent_and_alerts(self):
        StubTransport.fail = {AGENCY_ADMINS[0]: "REJECTED"}
        result = self.run_job(self.due - 30 * DAY)
        self.assertEqual(self.warnings(), [30])
        self.assertEqual(len(result.alerts), 1)
        self.assertIn("refused by 1 recipient", result.alerts[0])
        (warning,) = AgencyOffboardingWarning.objects.using(ROUTING_ALIAS).all()
        self.assertEqual((warning.recipients, warning.refused), (3, 1))

    def test_without_the_server_relay_nothing_is_sent_and_the_run_alerts(self):
        ServerRelay.objects.using(ROUTING_ALIAS).all().delete()
        result = self.run_job(self.due - 30 * DAY)
        self.assertEqual(self.warnings(), [])
        self.assertIn("SERVER_RELAY_NOT_SET", result.alerts[0])
        self.assertEqual(StubTransport.sent, [])

    def test_no_address_is_stored_in_the_routing_database(self):
        self.run_job(self.due - 30 * DAY)
        for notice in AgencyOffboardingNotice.objects.using(ROUTING_ALIAS).all():
            self.assertRegex(notice.recipient_digest, r"^[0-9a-f]{64}$")
        for event in RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(
            action__startswith="AGENCY_OFFBOARDING_WARNING"
        ):
            self.assertNotIn("@", json.dumps(event.new_snapshot))

    def test_a_cancelled_agency_gets_no_more_warnings(self):
        self.run_job(self.due - 30 * DAY)
        offboarding.cancel_offboarding(
            str(self.agency.pk), actor_id=str(self.admin.pk), operation_id=new_id(), reason=REASON
        )
        self.run_job(self.due - 14 * DAY)
        self.assertEqual(self.warnings(), [30])


class DropTests(JobCase):
    def test_the_drop_waits_24_hours_after_the_1_day_warning(self):
        self.run_job(self.due - 7 * DAY)
        self.run_job(self.due - timedelta(hours=2))  # the 1-day warning, late
        result = self.run_job(self.due + timedelta(hours=1))
        self.assertEqual(result.dropped, 0)
        self.assertIn("24 hours have not passed", result.waiting[0])
        self.assertTrue(result.alerts)
        self.assertFalse(AgencyDrop.objects.using(ROUTING_ALIAS).exists())

    def test_the_24_hours_count_from_when_the_last_recipient_was_warned(self):
        # Each send takes 3 hours: the late 1-day warning reaches its last recipient 9 hours
        # after the run began, and the drop waits 24 hours from then.
        self.create_database()
        self.run_job(self.due - 7 * DAY)
        ticks = [0.0]
        real_send = StubTransport.send
        send_started = []  # each recipient's send instant, in clock seconds after the run began

        def slow_send(transport, *args, **kwargs):
            send_started.append(ticks[0])
            ticks[0] += 3 * 3600
            return real_send(transport, *args, **kwargs)

        late = self.due - timedelta(hours=2)
        StubTransport.sent = []
        with (
            mock.patch.object(offboarding_jobs, "_clock", lambda: ticks[0]),
            mock.patch.object(StubTransport, "send", slow_send),
        ):
            self.run_job(late)
        warning = AgencyOffboardingWarning.objects.using(ROUTING_ALIAS).get(
            offboarding=self.row, days=1
        )
        last = late + timedelta(hours=3 * len(self.recipients()))
        self.assertEqual(warning.sent_at, last)
        attempts = AgencyOffboardingNotice.objects.using(ROUTING_ALIAS).filter(
            offboarding=self.row, days=1
        )
        self.assertEqual(max(a.attempted_at for a in attempts), last)
        # Each email names a deletion time at least 24 hours after its own send instant, and no
        # earlier than the due instant (#465). A later recipient's time is later.
        self.assertEqual(len(StubTransport.sent), len(self.recipients()))
        self.assertEqual(len(send_started), len(self.recipients()))
        shown_times = []
        for message, seconds in zip(StubTransport.sent, send_started, strict=True):
            send_instant = late + timedelta(seconds=seconds)
            shown = minute_up(max(self.due, send_instant + DAY))
            self.assertIn(f"no earlier than {shown} (UTC)", message["body"])
            self.assertIn("at least 24 hours after this warning was sent to you", message["body"])
            stated = datetime.strptime(shown, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            self.assertGreaterEqual(stated, send_instant + DAY)
            self.assertGreaterEqual(stated, self.due)
            self.assertLessEqual(stated, last + DAY)  # the drop cannot come sooner
            shown_times.append(stated)
        self.assertEqual(shown_times, sorted(set(shown_times)))
        # Not the run-start bound: the last recipient's time is hours past it.
        self.assertGreaterEqual(shown_times[-1], late + DAY + timedelta(hours=3))
        result = self.run_job(last + DAY - timedelta(minutes=1))
        self.assertEqual(result.dropped, 0)
        self.assertIn("24 hours have not passed", result.waiting[0])
        self.assertEqual(self.run_job(last + DAY).dropped, 1)

    def test_a_warning_on_time_names_the_due_instant(self):
        self.run_job(self.due - 30 * DAY)
        shown = minute_up(self.due)
        for message in StubTransport.sent:
            self.assertIn(f"no earlier than {shown} (UTC)", message["body"])

    def test_the_drop_begins_only_once_the_agency_lock_is_free(self):
        """Work holding the agency's lock (a job, a migration, audit delivery) finishes first."""
        self.create_database()
        self.send_all_warnings()
        other = connections.create_connection(ROUTING_ALIAS)
        self.addCleanup(other.close)
        name = schema.lock_name("agency", str(self.agency.pk))
        with other.cursor() as cursor:
            cursor.execute("SELECT GET_LOCK(%s, 0)", [name])
            self.assertEqual(cursor.fetchone()[0], 1)
        with mock.patch.object(offboarding_jobs, "AGENCY_LOCK_TIMEOUT", 1):
            result = self.run_job(self.due + timedelta(minutes=5))
        self.assertIn("the drop waits for the agency's lock", " ".join(result.alerts))
        self.assertFalse(AgencyDrop.objects.using(ROUTING_ALIAS).exists())
        with other.cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [name])
        self.assertEqual(self.run_job(self.due + timedelta(minutes=10)).dropped, 1)

    def test_the_drop_begins_only_once_no_full_backup_of_the_agency_runs(self):
        """A backup holding the barrier uploads before the drop begins (Codex on #463)."""
        import fcntl

        self.create_database()
        self.send_all_warnings()
        directory = os.path.join(self.backup_state, "agency")
        os.makedirs(directory, mode=0o700)
        # cya-backup-full's hold on the barrier: flock on the same file, another open file.
        path = os.path.join(directory, f"{self.agency.database_name}.lock")
        backup = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, backup)
        fcntl.flock(backup, fcntl.LOCK_EX)
        result = self.run_job(self.due + timedelta(minutes=5))
        alerts = " ".join(result.alerts)
        self.assertIn("the drop waits for the agency's full backup to finish", alerts)
        self.assertFalse(AgencyDrop.objects.using(ROUTING_ALIAS).exists())
        self.assertEqual(self.state(), Agency.OFFBOARDING)
        fcntl.flock(backup, fcntl.LOCK_UN)
        self.assertEqual(self.run_job(self.due + timedelta(minutes=65)).dropped, 1)

    def test_the_drop_begins_drops_uploads_the_marker_and_closes(self):
        physical = self.create_database()
        self.send_all_warnings()
        result = self.run_job(self.due + timedelta(minutes=5))
        self.assertEqual((result.dropped, result.alerts), (1, []))
        self.assertFalse(self.exists(physical))
        drop = AgencyDrop.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(drop.dropped_at, self.due + timedelta(minutes=5))
        self.assertEqual(drop.database_name, self.agency.database_name)
        stamp = drop.dropped_at.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        self.assertEqual(self.uploaded(), [f"removed/{self.agency.database_name}--{stamp}"])
        self.assertEqual(self.state(), Agency.CLOSED)
        self.assertTrue(AgencyDropConfirmed.objects.using(ROUTING_ALIAS).filter(drop=drop).exists())
        end = AgencyOffboardingEnd.objects.using(ROUTING_ALIAS).get(offboarding=self.row)
        self.assertEqual(end.outcome, AgencyOffboardingEnd.DROPPED)
        (begun,) = self.events(offboarding_jobs.DROP_BEGUN)
        (done,) = self.events(offboarding_jobs.DROP_DONE)
        self.assertLess((begun.recorded_at, str(begun.id)), (done.recorded_at, str(done.id)))
        self.assertEqual(begun.new_snapshot["marker"], self.uploaded()[0])
        self.assertIsNone(done.agency_id)

    def test_undelivered_copies_are_recorded_undeliverable(self):
        self.create_database()
        self.send_all_warnings()
        pending = RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(agency_id=self.agency.pk)
        self.assertTrue(pending.exists())
        self.run_job(self.due + DAY)
        self.assertEqual(
            RoutingAuditUndeliverable.objects.using(ROUTING_ALIAS).count(), pending.count()
        )
        self.assertEqual(audit_delivery.pending(str(self.agency.pk), 100), [])
        self.assertEqual(audit_delivery.overdue(0, timezone.now() + 400 * DAY), {})

    def refusal_frame(self):
        """An offboarding Administrator's request with one refusal queued for the audit log."""
        context = OffboardingContext(new_id(), str(self.agency.pk), str(self.row.pk))
        return _Frame(context=context, pending_refusals=["NOT_PERMITTED"])

    def pending_copies(self):
        return RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(
            agency_id=self.agency.pk, delivery__isnull=True, undeliverable__isnull=True
        )

    def test_a_refusal_written_after_the_drop_leaves_no_copy_pending(self):
        self.create_database()
        self.send_all_warnings()
        self.run_job(self.due + timedelta(minutes=5))
        frame = self.refusal_frame()
        audit_pending_refusals(frame)
        self.assertFalse(frame.audit_failed)
        (denied,) = self.events("OFFBOARDING_DENIED")
        self.assertIsNone(denied.agency_id)
        self.assertFalse(self.pending_copies().exists())
        self.assertEqual(audit_delivery.pending(str(self.agency.pk), 100), [])

    def test_a_refusal_written_while_the_drop_begins_is_recorded_undeliverable(self):
        self.create_database()
        self.send_all_warnings()
        offboarding_jobs.begin_drop(
            str(self.agency.pk), str(self.row.pk), self.due + timedelta(minutes=5)
        )
        audit_pending_refusals(self.refusal_frame())
        (denied,) = self.events("OFFBOARDING_DENIED")
        self.assertEqual(str(denied.agency_id), str(self.agency.pk))
        self.assertTrue(self.pending_copies().exists())
        self.run_job(self.due + timedelta(minutes=10))
        self.assertEqual(self.state(), Agency.CLOSED)
        self.assertFalse(self.pending_copies().exists())

    def test_a_refusal_meeting_the_finishing_drop_waits_and_leaves_no_copy_pending(self):
        # The refusal is written on its own connection after finish_drop has locked the agency
        # and read its undelivered copies: it waits for the drop to commit, then finds the
        # agency CLOSED and keeps its event in the routing log only.
        self.create_database()
        self.send_all_warnings()
        frame = self.refusal_frame()
        real_record = offboarding_jobs._record
        writer = []

        def write_refusal():
            try:
                audit_pending_refusals(frame)
            finally:
                connections[ROUTING_ALIAS].close()

        def record(action, *args, **kwargs):
            if action == offboarding_jobs.DROP_DONE:
                thread = threading.Thread(target=write_refusal)
                thread.start()
                thread.join(1)
                # Still waiting on the agency's row lock, which the drop holds.
                self.assertTrue(thread.is_alive())
                writer.append(thread)
            return real_record(action, *args, **kwargs)

        with mock.patch.object(offboarding_jobs, "_record", record):
            self.run_job(self.due + timedelta(minutes=5))
        (thread,) = writer
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.state(), Agency.CLOSED)
        self.assertFalse(frame.audit_failed)
        (denied,) = self.events("OFFBOARDING_DENIED")
        self.assertIsNone(denied.agency_id)
        self.assertFalse(self.pending_copies().exists())

    def test_a_failed_upload_resumes_with_the_first_instant(self):
        physical = self.create_database()
        self.send_all_warnings()
        self.write_uploader(1)
        first = self.run_job(self.due + DAY)
        self.assertEqual(first.dropped, 0)
        self.assertIn("marker upload failed", first.alerts[0])
        self.assertFalse(self.exists(physical))  # dropped before the upload
        self.assertEqual(self.state(), Agency.OFFBOARDING)
        self.write_uploader(0)
        second = self.run_job(self.due + 2 * DAY)
        self.assertEqual((second.dropped, second.alerts), (1, []))
        drop = AgencyDrop.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(drop.dropped_at, self.due + DAY)
        self.assertEqual(len(self.events(offboarding_jobs.DROP_BEGUN)), 1)
        self.assertEqual(self.state(), Agency.CLOSED)

    def test_a_run_after_the_drop_is_done_changes_nothing(self):
        self.create_database()
        self.send_all_warnings()
        self.run_job(self.due + DAY)
        count = RoutingAuditEvent.objects.using(ROUTING_ALIAS).count()
        result = self.run_job(self.due + 2 * DAY)
        self.assertEqual((result.dropped, result.alerts), (0, []))
        self.assertEqual(RoutingAuditEvent.objects.using(ROUTING_ALIAS).count(), count)
        self.assertEqual(len(self.uploaded()), 1)

    def test_cancelling_is_refused_once_the_drop_has_begun(self):
        self.send_all_warnings()
        self.write_uploader(1)
        self.run_job(self.due + DAY)
        with self.assertRaises(offboarding.OffboardingRefused) as caught:
            offboarding.cancel_offboarding(
                str(self.agency.pk),
                actor_id=str(self.admin.pk),
                operation_id=new_id(),
                reason=REASON,
            )
        self.assertEqual(caught.exception.args[0], "drop_begun")
        with self.assertRaises(DatabaseError):
            AgencyOffboardingEnd(
                offboarding=self.row,
                outcome=AgencyOffboardingEnd.CANCELLED,
                administrator=self.admin,
                reason=REASON,
                ended_at=timezone.now(),
                operation_id=new_id(),
            ).save(using=ROUTING_ALIAS)

    def test_the_agency_cannot_close_or_end_dropped_without_a_drop(self):
        with self.assertRaises(DatabaseError):
            with connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute(
                    "UPDATE routing_agency SET state = 'CLOSED' WHERE id = %s",
                    [str(self.agency.pk)],
                )
        with self.assertRaises(DatabaseError):
            AgencyOffboardingEnd(
                offboarding=self.row,
                outcome=AgencyOffboardingEnd.DROPPED,
                ended_at=timezone.now(),
                operation_id=new_id(),
            ).save(using=ROUTING_ALIAS)

    def test_a_drop_record_with_a_different_name_is_refused(self):
        self.send_all_warnings()
        self.write_uploader(1)
        self.run_job(self.due + DAY)
        other = "cyaa" + uuid.uuid4().hex
        Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk).update(database_name=other)
        self.write_uploader(0)
        result = self.run_job(self.due + 2 * DAY)
        self.assertIn("the database name changed", result.alerts[0])
        self.assertEqual(self.state(), Agency.OFFBOARDING)

    def test_the_test_agency_database_is_never_dropped(self):
        drop = AgencyDrop(database_name=TEST_SELECTION.database_name)
        with self.assertRaises(offboarding_jobs.DropRefused):
            offboarding_jobs.drop_database(drop)

    def test_a_drop_more_than_30_days_late_alerts_every_run(self):
        self.run_job(self.due + 31 * DAY)  # sends every warning, then waits
        result = self.run_job(self.due + 31 * DAY + timedelta(hours=1))
        self.assertTrue(any("more than 30 days late" in line for line in result.alerts))

    def test_jobs_and_migrations_skip_an_agency_once_its_drop_has_begun(self):
        self.assertIn(self.agency, selected_agencies(None, True, True))
        self.send_all_warnings()
        self.write_uploader(1)
        self.run_job(self.due + DAY)
        self.assertNotIn(self.agency, selected_agencies(None, True, True))

    def test_records_are_append_only(self):
        self.send_all_warnings()
        warning = AgencyOffboardingWarning.objects.using(ROUTING_ALIAS).first()
        with self.assertRaises(AppendOnly):
            warning.save(using=ROUTING_ALIAS)
        with self.assertRaises(DatabaseError):
            with connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute("DELETE FROM routing_agency_offboarding_warning")


class DropBegunTests(JobCase):
    """Once the drop-begun record is committed, nothing selected earlier reaches the database."""

    def setUp(self):
        super().setUp()
        self.create_database()
        self.send_all_warnings()
        # Selected while the drop was not yet due, as a request would have been.
        self.selection = Selection(
            str(self.agency.pk),
            self.agency.database_name,
            routed=True,
            offboarding_id=str(self.row.pk),
        )
        self.drop = offboarding_jobs.begin_drop(
            str(self.agency.pk), str(self.row.pk), self.due + timedelta(minutes=5)
        )

    def test_a_request_lease_finds_no_agency(self):
        self.assertTrue(schema.drop_begun(self.agency.pk))
        with schema.request_lease(str(self.agency.pk)) as live:
            self.assertIsNone(live)

    def test_a_request_selected_before_the_drop_is_refused(self):
        with self.assertRaises(AgencyUnavailable):
            with agency_request(self.selection):
                self.fail("the request ran")

    def test_a_job_selected_before_the_drop_skips_the_agency(self):
        agency = Agency.objects.using(ROUTING_ALIAS).get(pk=self.agency.pk)
        target = "cya.routing.management.commands.for_agencies"
        out = StringIO()
        with (
            mock.patch(f"{target}.selected_agencies", return_value=[agency]),
            mock.patch(f"{target}.call_command") as inner,
        ):
            call_command("for_agencies", "--agency", str(agency.pk), "--", "check", stdout=out)
        inner.assert_not_called()
        self.assertIn("skipped, its drop has begun", out.getvalue())

    def test_audit_delivery_selected_before_the_drop_skips_the_agency(self):
        pending = [(str(self.agency.pk), self.agency.database_name)]
        with mock.patch.object(audit_delivery, "agencies_with_pending", return_value=pending):
            result = audit_delivery.deliver(limit=10, alert_minutes=60)
        self.assertEqual(result.skipped, {str(self.agency.pk): "dropping"})
        self.assertEqual(result.delivered + result.present, 0)

    def test_a_dropped_end_and_closing_need_the_confirmed_drop(self):
        end = AgencyOffboardingEnd(
            offboarding=self.row,
            outcome=AgencyOffboardingEnd.DROPPED,
            administrator=None,
            reason="",
            ended_at=self.due + DAY,
            operation_id=new_id(),
        )
        with self.assertRaises(DatabaseError):
            end.save(using=ROUTING_ALIAS)
        with self.assertRaises(DatabaseError):
            Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk).update(
                state=Agency.CLOSED
            )
        self.assertFalse(AgencyDropConfirmed.objects.using(ROUTING_ALIAS).exists())
        self.assertEqual(self.state(), Agency.OFFBOARDING)


class ReceiptTests(JobCase):
    def setUp(self):
        super().setUp()
        self.create_database()
        self.send_all_warnings()
        self.run_job(self.due + DAY)
        self.drop = AgencyDrop.objects.using(ROUTING_ALIAS).get()
        self.files = tempfile.mkdtemp()

    def receipt(self, **changes):
        instant = self.drop.dropped_at.astimezone(UTC)
        name = self.agency.database_name
        document = {
            "schema": "cya.backup-deletion-receipt/2",
            "receipt_id": str(uuid.uuid4()),
            "bucket_id": BUCKET_ID,
            "store_prefix": STORE_PREFIX,
            "database": name,
            "marker": offboarding_jobs.marker_name(self.drop),
            "drop_instant": instant.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "started_at": rfc3339(self.drop.dropped_at + DAY),
            "finished_at": rfc3339(self.drop.dropped_at + DAY + timedelta(minutes=5)),
            "operator": "custodian host",
            "deleted": [
                {
                    "name": f"daily/full-{name}-20270101T023000Z.sql.gz.gpg",
                    "file_id": "4_z_synthetic_1",
                    "size": 1024,
                    "reconciled": False,
                }
            ],
            "uncertain": [],
            "remaining": [],
            "complete": True,
            "overflow": {"uncertain": 0, "remaining": 0},
        }
        document.update(changes)
        return document

    def record(self, document):
        return offboarding_jobs.record_receipt(
            json.dumps(document).encode(), operator_label="Operator A"
        )

    def refused(self, code, document):
        with self.assertRaises(offboarding_jobs.ReceiptRefused) as caught:
            self.record(document)
        self.assertEqual(caught.exception.args[0], code)

    def test_a_complete_receipt_is_recorded_and_the_31_day_check_confirms_it(self):
        early = self.run_job(self.drop.dropped_at + 30 * DAY)
        self.assertEqual(early.alerts, [])
        row, created = self.record(self.receipt())
        self.assertTrue(created and row.complete)
        self.assertEqual(row.deleted, 1)
        result = self.run_job(self.drop.dropped_at + 31 * DAY)
        self.assertEqual((result.checked, result.alerts), (1, []))
        check = BackupDeletionCheck.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(check.receipt, row)
        self.assertEqual(self.run_job(self.drop.dropped_at + 32 * DAY).checked, 0)

    def test_a_receipt_finished_on_day_30_is_on_time(self):
        finished = self.drop.dropped_at + 30 * DAY
        self.record(self.receipt(finished_at=rfc3339(finished)))
        result = self.run_job(self.drop.dropped_at + 31 * DAY)
        self.assertEqual((result.checked, result.alerts), (1, []))
        self.assertFalse(BackupDeletionCheck.objects.using(ROUTING_ALIAS).get().late)

    def test_a_receipt_finished_after_day_30_is_recorded_late_and_alerts(self):
        finished = self.drop.dropped_at + 30 * DAY + timedelta(microseconds=1)
        row, created = self.record(self.receipt(finished_at=rfc3339(finished)))
        self.assertTrue(created and row.complete)
        result = self.run_job(self.drop.dropped_at + 31 * DAY)
        self.assertEqual(result.checked, 1)
        self.assertIn("more than 30 days after the drop", result.alerts[0])
        check = BackupDeletionCheck.objects.using(ROUTING_ALIAS).get()
        self.assertTrue(check.late)
        (event,) = self.events(offboarding_jobs.CHECK_RECORDED)
        self.assertTrue(event.new_snapshot["late"])

    def test_an_on_time_receipt_is_preferred_to_a_late_one(self):
        late = self.drop.dropped_at + 30 * DAY + timedelta(seconds=1)
        self.record(self.receipt(finished_at=rfc3339(late)))
        on_time, _ = self.record(self.receipt())
        result = self.run_job(self.drop.dropped_at + 31 * DAY)
        self.assertEqual(result.alerts, [])
        self.assertEqual(BackupDeletionCheck.objects.using(ROUTING_ALIAS).get().receipt, on_time)

    def test_a_receipt_of_another_store_is_refused(self):
        self.refused("store_mismatch", self.receipt(bucket_id="4a48fe8875c6214145260819"))
        self.refused("store_mismatch", self.receipt(store_prefix="rehearsal-335/"))
        with override_settings(CYA_BACKUP_BUCKET_ID=""):
            self.refused("store_not_configured", self.receipt())
        with override_settings(CYA_BACKUP_STORE_PREFIX=""):
            self.refused("store_not_configured", self.receipt())
        self.assertFalse(BackupDeletionReceipt.objects.using(ROUTING_ALIAS).exists())

    def test_without_a_complete_receipt_the_check_alerts_every_run(self):
        result = self.run_job(self.drop.dropped_at + 31 * DAY)
        self.assertIn("no complete backup-deletion receipt", result.alerts[0])
        partial = self.receipt(
            complete=False, remaining=[f"monthly/full-{self.agency.database_name}-x.gpg"]
        )
        row, _ = self.record(partial)
        self.assertFalse(row.complete)
        again = self.run_job(self.drop.dropped_at + 32 * DAY)
        self.assertIn("no complete backup-deletion receipt", again.alerts[0])
        self.assertFalse(BackupDeletionCheck.objects.using(ROUTING_ALIAS).exists())

    def test_the_same_receipt_again_changes_nothing_and_a_different_one_is_refused(self):
        document = self.receipt()
        self.record(document)
        row, created = self.record(document)
        self.assertFalse(created)
        self.assertEqual(BackupDeletionReceipt.objects.using(ROUTING_ALIAS).count(), 1)
        self.refused("receipt_id_conflict", {**document, "operator": "someone else"})

    def test_a_receipt_must_match_the_drop(self):
        self.refused("marker_mismatch", self.receipt(marker="removed/x"))
        self.refused(
            "drop_instant_mismatch", self.receipt(drop_instant="2027-01-01T00:00:00.000000Z")
        )
        other = "cyaa" + uuid.uuid4().hex
        self.refused(
            "no_drop_for_database",
            self.receipt(database=other, deleted=[], remaining=[]),
        )

    def test_the_schema_is_checked_strictly(self):
        self.refused("unknown_schema", self.receipt(schema="cya.backup-deletion-receipt/1"))
        self.refused("invalid_keys", {**self.receipt(), "extra": 1})
        document = self.receipt()
        del document["overflow"]
        self.refused("invalid_keys", document)
        self.refused(
            "complete_with_open_items", self.receipt(overflow={"uncertain": 0, "remaining": 2})
        )
        self.refused(
            "complete_with_open_items",
            self.receipt(
                uncertain=[
                    {
                        "name": f"daily/full-{self.agency.database_name}-y.gpg",
                        "file_id": None,
                        "error": "timeout",
                    }
                ]
            ),
        )
        self.refused(
            "invalid_backup_name",
            self.receipt(remaining=[f"binlog/full-{self.agency.database_name}-z"], complete=False),
        )
        self.refused("invalid_bucket_id", self.receipt(bucket_id="no-dashes"))
        self.refused("invalid_store_prefix", self.receipt(store_prefix="/abs/"))
        self.refused("invalid_operator", self.receipt(operator="a/b"))
        self.refused("invalid_count", self.receipt(overflow={"uncertain": -1, "remaining": 0}))
        self.refused("invalid_instant", self.receipt(finished_at="2027-04-01T10:05:00Z"))
        with self.assertRaises(offboarding_jobs.ReceiptRefused):
            offboarding_jobs.record_receipt(b"x" * (256 * 1024 + 1), operator_label="A")

    def test_the_command_records_a_receipt_file(self):
        path = os.path.join(self.files, "receipt.json")
        with open(path, "w") as handle:
            json.dump(self.receipt(), handle)
        out = StringIO()
        call_command("record_backup_deletion", receipt=path, operator="Operator A", stdout=out)
        self.assertIn("recorded: complete, deleted=1", out.getvalue())
        with open(path, "w") as handle:
            json.dump(self.receipt(schema="other"), handle)
        with self.assertRaises(CommandError):
            call_command("record_backup_deletion", receipt=path, operator="Operator A")
