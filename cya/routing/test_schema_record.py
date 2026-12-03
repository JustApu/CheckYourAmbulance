"""The TEN-11 schema check reads a recorded migration set from routing, not django_migrations.

Issue #392: the agency runtime login is never granted django_migrations, so the check compares
the code's migrations with the record the schema owner writes in the agency's routing row when
it lowers the fence (cya.routing.schema). The least-privilege end-to-end test, as the real
runtime logins, is in cya.routing.test_provisioning.
"""

import io
import json
from contextlib import contextmanager, redirect_stdout
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.migrations.recorder import MigrationRecorder
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings

from cya.accounts.models import Organization
from cya.live_updates import auth
from cya.routing import names, schema
from cya.routing.context import Selection, use_agency
from cya.routing.management.commands import for_agencies as for_agencies_command
from cya.routing.middleware import SESSION_AGENCY_KEY
from cya.routing.models import Agency
from cya.routing.tests import OTHER_AGENCY_ID, OtherAgencyDatabase, _session_cookie
from cya.testing.agency import TEST_AGENCY_ID

PROBE = "from cya.accounts.models import Organization; print('NAMES', Organization.objects.count())"
LATER_RELEASE = ["cya_routing", "9999_a_later_release"]


class SchemaBehindTests(SimpleTestCase):
    """The comparison alone: the code's migrations against a recorded set."""

    def test_the_code_migrations_come_from_the_files(self):
        code = schema.code_migrations()
        self.assertIn(("cya_routing", "0004_agency_applied_migrations"), code)
        self.assertIn(("cya_accounts", "0001_initial"), code)

    def test_a_record_with_every_code_migration_is_current(self):
        self.assertFalse(schema.schema_behind(schema.code_migrations()))

    def test_a_record_missing_any_code_migration_is_behind(self):
        code = schema.code_migrations()
        for missing in sorted(code)[:3] + sorted(code)[-3:]:
            with self.subTest(missing=missing):
                self.assertTrue(schema.schema_behind(code - {missing}))

    def test_no_record_is_behind(self):
        self.assertTrue(schema.schema_behind(None))
        self.assertTrue(schema.schema_behind(frozenset()))

    def test_recorded_migrations_the_code_lacks_do_not_make_it_behind(self):
        """A rollback release runs older code against a database migrated further."""
        self.assertFalse(schema.schema_behind(schema.code_migrations() | {tuple(LATER_RELEASE)}))

    def test_named_locks_are_namespaced_by_the_routing_database(self):
        """GET_LOCK names are server-wide: another deployment on the same server (a rehearsal, or a
        parallel test database) must not share an agency's lock."""
        from django.db import connections

        agency = "0" * 8 + "-0000-0000-0000-" + "0" * 12
        name = schema.lock_name("agency", agency)
        self.assertTrue(name.startswith("cya:") and name.endswith(":agency:" + agency))
        self.assertLessEqual(len(name), 64)
        with mock.patch.dict(connections["routing"].settings_dict, NAME="another_routing_db"):
            self.assertNotEqual(schema.lock_name("agency", agency), name)
            self.assertNotEqual(schema.lock_name("provision"), "cya:provision")

    def test_the_stored_record_is_parsed_or_refused(self):
        self.assertEqual(
            schema._parsed(json.dumps([["a", "0001"], ["b", "0002"]])),
            frozenset({("a", "0001"), ("b", "0002")}),
        )
        self.assertEqual(schema._parsed([["a", "0001"]]), frozenset({("a", "0001")}))
        for malformed in [None, "", "not json", "{}", "[1]", '[["a"]]', '[["a", 1]]', "7"]:
            with self.subTest(malformed=malformed):
                self.assertIsNone(schema._parsed(malformed))


@override_settings(CYA_MIGRATION_DRAIN_SECONDS=0, ALLOWED_HOSTS=["testserver"])
class SchemaRecordTests(OtherAgencyDatabase, TransactionTestCase):
    """The record through the request path, live-update callbacks and for_agencies."""

    def setUp(self):
        sleep = mock.patch.object(for_agencies_command.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        schema.forget()
        self.addCleanup(schema.forget)
        self.register_agencies()
        with use_agency(OTHER_AGENCY_ID):
            Organization.objects.create(name="Agency B organization", station_zone="UTC")

    def tearDown(self):
        with use_agency(OTHER_AGENCY_ID):
            Organization.objects.all().delete()
        super().tearDown()

    def record(self, value):
        """Store a record for the other agency as a new generation, as set_maintenance would."""
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        row.applied_migrations = value
        row.schema_generation += 1
        row.save(update_fields=["applied_migrations", "schema_generation"])

    def full_record(self):
        with use_agency(OTHER_AGENCY_ID):
            return schema.database_migrations()

    def status(self):
        client = Client()
        client.cookies["cya_session"] = _session_cookie({SESSION_AGENCY_KEY: OTHER_AGENCY_ID})
        return client.get("/manifest.webmanifest").status_code

    def socket_open(self):
        selection = Selection(OTHER_AGENCY_ID, names.database_name(OTHER_AGENCY_ID), routed=True)
        with auth._agency_work(selection) as open_:
            return open_

    def job(self):
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(io.StringIO()):
                call_command(
                    "for_agencies",
                    "--agency",
                    OTHER_AGENCY_ID,
                    "--",
                    "shell",
                    "-c",
                    PROBE,
                    stdout=out,
                    stderr=err,
                )
        except CommandError as error:
            return str(error)
        return None

    def assert_served(self):
        self.assertEqual(self.status(), 200)
        self.assertTrue(self.socket_open())
        self.assertIsNone(self.job())

    def assert_refused(self):
        self.assertEqual(self.status(), 503)
        self.assertFalse(self.socket_open())
        self.assertIn("SchemaBehind", self.job() or "")

    @contextmanager
    def django_migrations_unread(self):
        """Fail any read of django_migrations: the runtime login cannot see that table."""
        refuse = AssertionError("django_migrations was read")
        with (
            mock.patch.object(MigrationRecorder, "has_table", side_effect=refuse),
            mock.patch.object(MigrationRecorder, "applied_migrations", side_effect=refuse),
        ):
            yield

    def test_a_current_agency_is_served_without_reading_django_migrations(self):
        with self.django_migrations_unread():
            self.assert_served()

    def test_a_missing_record_is_refused_until_the_next_owner_migrate(self):
        self.record(None)
        self.assert_refused()
        call_command(
            "for_agencies",
            "--agency",
            OTHER_AGENCY_ID,
            "--",
            "migrate",
            "--noinput",
            stdout=io.StringIO(),
        )
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        self.assertFalse(row.maintenance)
        self.assertEqual(row.applied_migrations, self.full_record())
        with self.django_migrations_unread():
            self.assert_served()

    def test_a_record_lacking_a_code_migration_is_refused(self):
        record = self.full_record()
        self.record(
            [pair for pair in record if pair != ["cya_routing", "0004_agency_applied_migrations"]]
        )
        self.assert_refused()
        self.record(record[:-1])
        self.assert_refused()

    def test_a_record_from_a_later_release_is_served_by_this_one(self):
        self.record(self.full_record() + [LATER_RELEASE])
        self.assert_served()

    def test_a_malformed_record_is_refused(self):
        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(applied_migrations={"not": "a list"})
        self.assert_refused()

    def test_maintenance_refuses_even_with_a_current_record(self):
        self.assert_served()
        schema.set_maintenance(OTHER_AGENCY_ID, True)
        self.assertEqual(
            Agency.objects.get(pk=OTHER_AGENCY_ID).applied_migrations, self.full_record()
        )
        self.assertEqual(self.status(), 503)
        self.assertFalse(self.socket_open())
        self.assertIn("SchemaBehind", self.job() or "")

    def test_a_record_read_at_another_generation_is_not_used(self):
        generation = Agency.objects.get(pk=OTHER_AGENCY_ID).schema_generation
        self.assertIsNotNone(schema.recorded_migrations(OTHER_AGENCY_ID, generation))
        self.assertIsNone(schema.recorded_migrations(OTHER_AGENCY_ID, generation + 1))
        self.assertIsNone(schema.recorded_migrations(OTHER_AGENCY_ID, generation - 1))

    def test_migrate_writes_the_record_while_the_fence_is_up(self):
        self.record(None)
        before = Agency.objects.get(pk=OTHER_AGENCY_ID).schema_generation
        seen = []
        real_read = schema.database_migrations

        def migrate(*args, **kwargs):
            row = Agency.objects.get(pk=OTHER_AGENCY_ID)
            seen.append(("migrate", row.maintenance, row.applied_migrations))

        def read():
            row = Agency.objects.get(pk=OTHER_AGENCY_ID)
            seen.append(("read", row.maintenance, row.applied_migrations))
            return real_read()

        with (
            mock.patch.object(for_agencies_command, "call_command", side_effect=migrate),
            mock.patch.object(schema, "database_migrations", side_effect=read),
        ):
            call_command(
                "for_agencies", "--agency", OTHER_AGENCY_ID, "--", "migrate", stdout=io.StringIO()
            )
        self.assertEqual(seen, [("migrate", True, None), ("read", True, None)])
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        # One UPDATE stores the record and lowers the fence: two generations (raise, lower).
        self.assertEqual((row.maintenance, row.schema_generation), (False, before + 2))
        self.assertEqual(row.applied_migrations, self.full_record())

    def test_a_failed_migrate_leaves_the_fence_up_and_the_record_unchanged(self):
        self.record(None)

        def failing(*args, **kwargs):
            raise RuntimeError("synthetic migration failure")

        with mock.patch.object(for_agencies_command, "call_command", side_effect=failing):
            with self.assertRaises(CommandError):
                call_command(
                    "for_agencies",
                    "--agency",
                    OTHER_AGENCY_ID,
                    "--",
                    "migrate",
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                )
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        self.assertEqual(
            (row.maintenance, row.maintenance_reason, row.applied_migrations),
            (True, schema.FENCE_MIGRATE, None),
        )

    def test_lowering_the_fence_by_hand_records_the_database_as_it_is(self):
        """After a restore (agency_maintenance --on, restore, --off) the record is re-read."""
        call_command(
            "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--on", stdout=io.StringIO()
        )
        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(applied_migrations=None)
        call_command(
            "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--off", stdout=io.StringIO()
        )
        self.assertEqual(
            Agency.objects.get(pk=OTHER_AGENCY_ID).applied_migrations, self.full_record()
        )
        self.assert_served()

    def test_lowering_the_fence_by_hand_waits_for_a_running_migration(self):
        """Codex (PR #395): --off during a migration must not record a partial set or unfence.

        A migration holds the agency's lock from before its first operation until after it has
        recorded and unfenced. --off takes the same lock: it refuses on timeout, leaving the
        fence up and the record unchanged, or waits and reads only after the migration ended.
        """
        import threading

        from django.db import connections

        from cya.routing.management.commands import agency_maintenance

        self.record(None)
        entered, release = threading.Event(), threading.Event()
        events, errors = [], []

        def blocked_migrate(*args, **kwargs):
            entered.set()
            release.wait(30)
            events.append("migrate finished")

        def migration():
            try:
                call_command(
                    "for_agencies",
                    "--agency",
                    OTHER_AGENCY_ID,
                    "--",
                    "migrate",
                    stdout=io.StringIO(),
                )
            except Exception as error:  # reported below
                errors.append(error)
            finally:
                connections.close_all()

        def lower():
            try:
                call_command(
                    "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--off", stdout=io.StringIO()
                )
                events.append("off done")
            except Exception as error:  # reported below
                errors.append(error)
            finally:
                connections.close_all()

        real_read = schema.database_migrations

        def read():
            events.append("read")
            return real_read()

        with (
            mock.patch.object(for_agencies_command, "call_command", side_effect=blocked_migrate),
            mock.patch.object(schema, "database_migrations", side_effect=read),
        ):
            migrator, waiter = threading.Thread(target=migration), None
            migrator.start()
            try:
                self.assertTrue(entered.wait(30))
                # Refused while the migration holds the lock: nothing read, nothing changed.
                with mock.patch.object(agency_maintenance, "LOCK_TIMEOUT", 1):
                    with self.assertRaisesRegex(CommandError, "lock"):
                        call_command(
                            "agency_maintenance",
                            "--agency",
                            OTHER_AGENCY_ID,
                            "--off",
                            stdout=io.StringIO(),
                        )
                row = Agency.objects.get(pk=OTHER_AGENCY_ID)
                self.assertEqual((row.maintenance, row.applied_migrations), (True, None))
                self.assertEqual(events, [])
                self.assertEqual(self.status(), 503)
                # With a longer timeout it waits for the migration instead.
                waiter = threading.Thread(target=lower)
                waiter.start()
                waiter.join(2)
                self.assertTrue(waiter.is_alive(), "--off must wait for the migration")
                self.assertEqual(events, [])
                self.assertTrue(Agency.objects.get(pk=OTHER_AGENCY_ID).maintenance)
            finally:
                release.set()
                migrator.join(30)
                if waiter is not None:
                    waiter.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(events, ["migrate finished", "read", "read", "off done"])
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        self.assertEqual((row.maintenance, row.applied_migrations), (False, self.full_record()))

    def test_raising_the_fence_by_hand_waits_for_a_running_job(self):
        """Codex (PR #395): a successful --on means every wrapped job that passed the fence has
        ended, so a restore started after it never overlaps a job's writes."""
        import threading

        from django.db import connections

        from cya.routing.management.commands import agency_maintenance

        entered, release = threading.Event(), threading.Event()
        events, errors = [], []

        def blocked_job(*args, **kwargs):
            entered.set()
            release.wait(30)
            events.append("job finished")

        def job():
            try:
                call_command(
                    "for_agencies",
                    "--agency",
                    OTHER_AGENCY_ID,
                    "--",
                    "shell",
                    stdout=io.StringIO(),
                )
            except Exception as error:  # reported below
                errors.append(error)
            finally:
                connections.close_all()

        def raise_fence():
            try:
                call_command(
                    "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--on", stdout=io.StringIO()
                )
                events.append("on done")
            except Exception as error:  # reported below
                errors.append(error)
            finally:
                connections.close_all()

        before = Agency.objects.get(pk=OTHER_AGENCY_ID).schema_generation
        with mock.patch.object(for_agencies_command, "call_command", side_effect=blocked_job):
            worker, waiter = threading.Thread(target=job), None
            worker.start()
            try:
                self.assertTrue(entered.wait(30))
                # A short wait fails: the fence is up, but the command does not report success.
                with mock.patch.object(agency_maintenance, "LOCK_TIMEOUT", 1):
                    with self.assertRaisesRegex(CommandError, "do not start a restore"):
                        call_command(
                            "agency_maintenance",
                            "--agency",
                            OTHER_AGENCY_ID,
                            "--on",
                            stdout=io.StringIO(),
                        )
                self.assertTrue(Agency.objects.get(pk=OTHER_AGENCY_ID).maintenance)
                self.assertEqual(self.status(), 503)
                # A longer wait returns only after the job has ended.
                waiter = threading.Thread(target=raise_fence)
                waiter.start()
                waiter.join(2)
                self.assertTrue(waiter.is_alive(), "--on must wait for the running job")
                self.assertEqual(events, [])
            finally:
                release.set()
                worker.join(30)
                if waiter is not None:
                    waiter.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(events, ["job finished", "on done"])
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        self.assertTrue(row.maintenance)
        # The refused --on raised it once; the successful one raised it, then again under the
        # lock, so a concurrent --off could not have left it down.
        self.assertEqual(row.schema_generation, before + 3)

    def maintenance(self, *options):
        call_command(
            "agency_maintenance", "--agency", OTHER_AGENCY_ID, *options, stdout=io.StringIO()
        )

    def migrate(self, command="for_agencies"):
        """Run an owner migrate; return its output, or raise CommandError."""
        out = io.StringIO()
        argv = (
            []
            if command == "migrate_agencies"
            else ["--agency", OTHER_AGENCY_ID, "--", "migrate", "--noinput"]
        )
        call_command(command, *argv, stdout=out, stderr=io.StringIO())
        return out.getvalue()

    def fence(self):
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        return row.maintenance, row.maintenance_reason

    def test_a_restore_fence_refuses_every_migration_until_the_restore_is_released(self):
        """Codex review 6165184060 (PR #395): a restore holds no application lock, so while it
        owns the fence no migration may run at all, and none may lower the fence."""
        self.maintenance("--on", "--restore")
        self.assertEqual(self.fence(), (True, schema.FENCE_RESTORE))
        # The restore is writing. The routing record describes the database from before it.
        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(applied_migrations=None)
        before = Agency.objects.get(pk=OTHER_AGENCY_ID).schema_generation
        in_database = self.full_record()
        real = for_agencies_command.call_command
        with mock.patch.object(for_agencies_command, "call_command", wraps=real) as spy:
            with self.assertRaisesRegex(CommandError, "RestoreInProgress"):
                self.migrate()
            # Nothing ran: no migrate command, no change to the database's applied migrations,
            # and the fence row untouched (still the restore's, same generation, no record).
            spy.assert_not_called()
            # migrate_agencies refuses it too, naming only it, and still migrates the agency
            # it can (which it fences and unfences itself).
            with self.assertRaisesRegex(CommandError, "RestoreInProgress") as refused:
                self.migrate("migrate_agencies")
            self.assertIn(OTHER_AGENCY_ID, str(refused.exception))
            self.assertNotIn(TEST_AGENCY_ID, str(refused.exception))
            self.assertEqual(spy.call_count, 1)
        self.assertEqual(self.full_record(), in_database)
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        self.assertEqual(
            (row.maintenance, row.maintenance_reason, row.applied_migrations),
            (True, schema.FENCE_RESTORE, None),
        )
        self.assertEqual(row.schema_generation, before)
        self.assertFalse(Agency.objects.get(pk=TEST_AGENCY_ID).maintenance)
        self.assertEqual(self.status(), 503)
        self.assertFalse(self.socket_open())
        self.assertIn("SchemaBehind", self.job() or "")
        # The restore has exited: releasing it keeps the fence up, now the operator's.
        self.maintenance("--restore-done")
        self.assertEqual(self.fence(), (True, schema.FENCE_MANUAL))
        self.assertEqual(self.status(), 503)
        # The migration now runs, records, and leaves the operator's fence up.
        with mock.patch.object(for_agencies_command, "call_command", wraps=real) as spy:
            self.assertIn("stays on", self.migrate())
            spy.assert_called_once()
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        self.assertEqual(
            (row.maintenance, row.maintenance_reason, row.applied_migrations),
            (True, schema.FENCE_MANUAL, self.full_record()),
        )
        self.assertEqual(self.status(), 503)
        self.maintenance("--off")
        self.assertEqual(self.fence(), (False, ""))
        self.assert_served()

    def test_a_restore_that_claims_the_fence_while_a_migration_waits_stops_it(self):
        """The migration checks the holder again under the agency lock, before any operation."""

        def claimed_for_restore(seconds):
            schema.set_maintenance(OTHER_AGENCY_ID, True, schema.FENCE_RESTORE)

        with (
            mock.patch.object(for_agencies_command.time, "sleep", side_effect=claimed_for_restore),
            mock.patch.object(for_agencies_command, "call_command") as spy,
        ):
            with self.assertRaisesRegex(CommandError, "RestoreInProgress"):
                self.migrate()
            spy.assert_not_called()
        self.assertEqual(self.fence(), (True, schema.FENCE_RESTORE))
        self.assertEqual(self.status(), 503)

    def test_releasing_a_restore_needs_a_fence_held_for_one(self):
        for setup in [(), ("--on",)]:
            with self.subTest(setup=setup):
                if setup:
                    self.maintenance(*setup)
                state = self.fence()
                with self.assertRaisesRegex(CommandError, "not held for a restore"):
                    self.maintenance("--restore-done")
                self.assertEqual(self.fence(), state)
        with self.assertRaisesRegex(CommandError, "--restore goes with --on"):
            self.maintenance("--off", "--restore")

    def test_a_migration_under_an_operators_fence_records_but_leaves_it_up(self):
        self.maintenance("--on")
        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(applied_migrations=None)
        before = Agency.objects.get(pk=OTHER_AGENCY_ID).schema_generation
        self.assertIn("stays on", self.migrate())
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        # Kept up, then recorded with the fence left on: two new generations.
        self.assertEqual(
            (row.maintenance, row.maintenance_reason, row.applied_migrations),
            (True, schema.FENCE_MANUAL, self.full_record()),
        )
        self.assertEqual(row.schema_generation, before + 2)
        self.assertEqual(self.status(), 503)
        self.assertFalse(self.socket_open())
        self.assertIn("SchemaBehind", self.job() or "")
        # migrate_agencies leaves it fenced too, while it unfences an agency it fenced itself.
        self.migrate("migrate_agencies")
        rows = {str(r.pk): r.maintenance for r in Agency.objects.all()}
        self.assertEqual(rows, {TEST_AGENCY_ID: False, OTHER_AGENCY_ID: True})
        self.maintenance("--off")
        self.assert_served()

    def test_a_failed_migration_keeps_its_own_fence_and_a_retry_lowers_it(self):
        self.record(None)

        def failing(*args, **kwargs):
            raise RuntimeError("synthetic migration failure")

        with mock.patch.object(for_agencies_command, "call_command", side_effect=failing):
            with self.assertRaisesRegex(CommandError, "RuntimeError"):
                self.migrate()
        self.assertEqual(self.fence(), (True, schema.FENCE_MIGRATE))
        self.assertEqual(self.status(), 503)
        # The retry is a migration too, so it finishes what the failed one left.
        self.assertNotIn("stays on", self.migrate())
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        self.assertEqual(
            (row.maintenance, row.maintenance_reason, row.applied_migrations),
            (False, "", self.full_record()),
        )
        self.assert_served()

    def two_migrators(self, *, both_in_drain=False, first_fails=False, while_second_waits=None):
        """Run two migrations of the other agency at once (Codex, PR #395); the second starts while
        the first is in its drain (both_in_drain) or in its migration, and waits for the lock.

        Returns (events, errors). Each event is (migrator, "drain" or "operation", maintenance,
        holder, generation), read from the routing row as the drain starts or before the stand-in
        for the migration's operations runs; an operation also notes a request's status then.
        """
        import threading

        from django.db import connections

        events, errors = [], {}
        first_draining, go_first, first_locked = (threading.Event() for _ in range(3))
        first_in_operation, release_first, second_at_lock = (threading.Event() for _ in range(3))

        def who():
            return threading.current_thread().name

        def note(kind):
            row = Agency.objects.get(pk=OTHER_AGENCY_ID)
            event = (who(), kind, row.maintenance, row.maintenance_reason, row.schema_generation)
            if kind == "operation":
                event += (self.status(),)
            events.append(event)

        def operation(*args, **kwargs):
            note("operation")
            if who() == "first":
                first_in_operation.set()
                release_first.wait(30)
                if first_fails:
                    raise RuntimeError("synthetic migration failure")

        def drain(seconds):
            note("drain")
            if both_in_drain and who() == "first" and not first_draining.is_set():
                first_draining.set()
                go_first.wait(30)

        real_lock = schema.agency_lock

        @contextmanager
        def lock(agency_id, timeout):
            if who() == "second":
                second_at_lock.set()
                if both_in_drain:
                    # The first takes the lock before the second, as when its drain ends first.
                    first_locked.wait(30)
            with real_lock(agency_id, timeout):
                if who() == "first":
                    first_locked.set()
                yield

        def migration():
            try:
                self.migrate()
            except CommandError as error:
                errors[who()] = str(error)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=migration, name=name) for name in ("first", "second")]
        with (
            mock.patch.object(for_agencies_command, "call_command", side_effect=operation),
            mock.patch.object(for_agencies_command.time, "sleep", side_effect=drain),
            mock.patch.object(for_agencies_command, "agency_lock", side_effect=lock),
        ):
            threads[0].start()
            try:
                started = first_draining if both_in_drain else first_in_operation
                self.assertTrue(started.wait(30))
                threads[1].start()
                # The second has passed begin_migration and drained; it now waits for the lock.
                self.assertTrue(second_at_lock.wait(30))
                self.assertEqual(self.fence(), (True, schema.FENCE_MIGRATE))
                self.assertEqual(self.status(), 503)
                if while_second_waits:
                    while_second_waits()
            finally:
                go_first.set()
                release_first.set()
                for thread in threads:
                    if thread.ident is not None:
                        thread.join(30)
        return events, errors

    def assert_each_operation_ran_under_its_own_drained_fence(self, events):
        """No operation ran unless the migration's last drain began with the fence up, held by a
        migration, at the generation the operation still sees: nothing changed the fence between
        that drain and the operation, and requests were refused."""
        for index, event in enumerate(events):
            if event[1] != "operation":
                continue
            drains = [e for e in events[:index] if e[:2] == (event[0], "drain")]
            self.assertTrue(drains, events)
            self.assertEqual(drains[-1][2:], (True, schema.FENCE_MIGRATE, event[4]), events)
            self.assertEqual(event[2:], (True, schema.FENCE_MIGRATE, event[4], 503), events)

    def assert_agency_lock_free(self):
        from django.db import connections

        with connections["routing"].cursor() as cursor:
            cursor.execute("SELECT IS_FREE_LOCK(%s)", [schema.lock_name("agency", OTHER_AGENCY_ID)])
            self.assertEqual(cursor.fetchone()[0], 1)

    def assert_migrated_and_served(self):
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        self.assertEqual(
            (row.maintenance, row.maintenance_reason, row.applied_migrations),
            (False, "", self.full_record()),
        )
        self.assert_agency_lock_free()
        self.assert_served()

    def test_two_migrations_both_in_the_drain_each_run_only_under_their_own_drained_fence(self):
        """The second's begin_migration bumps the generation the first drained, so the first,
        holding the lock, raises and drains again; the second, after the first lowered the
        fence, raises it and drains again too."""
        events, errors = self.two_migrators(both_in_drain=True)
        self.assertEqual(errors, {})
        self.assertEqual(
            [event[:2] for event in events],
            [
                ("first", "drain"),
                ("second", "drain"),
                ("first", "drain"),
                ("first", "operation"),
                ("second", "drain"),
                ("second", "operation"),
            ],
        )
        self.assert_each_operation_ran_under_its_own_drained_fence(events)
        self.assert_migrated_and_served()

    def test_a_migration_queued_behind_another_raises_and_drains_again_before_any_operation(self):
        """The second begins while the first runs its operations under the lock. The first then
        lowers the fence; the second runs nothing until it has raised it and drained again."""
        events, errors = self.two_migrators()
        self.assertEqual(errors, {})
        self.assertEqual(
            [event[:2] for event in events],
            [
                ("first", "drain"),
                ("first", "operation"),
                ("second", "drain"),
                ("second", "drain"),
                ("second", "operation"),
            ],
        )
        self.assert_each_operation_ran_under_its_own_drained_fence(events)
        # The re-drain began after the first lowered the fence and the second raised it again.
        self.assertGreater(events[3][4], events[2][4] + 1)
        self.assert_migrated_and_served()

    def test_a_failed_migration_releases_the_lock_to_the_queued_one_under_a_held_fence(self):
        """The first fails: its fence stays up and the lock is released. The second's drained
        fence is still up at its generation, so it runs, records and lowers the fence."""
        events, errors = self.two_migrators(first_fails=True)
        self.assertEqual(list(errors), ["first"])
        self.assertIn("RuntimeError", errors["first"])
        self.assertEqual(
            [event[:2] for event in events],
            [
                ("first", "drain"),
                ("first", "operation"),
                ("second", "drain"),
                ("second", "operation"),
            ],
        )
        self.assert_each_operation_ran_under_its_own_drained_fence(events)
        self.assert_migrated_and_served()

    def test_a_restore_claiming_the_fence_stops_a_queued_migration_before_any_operation(self):
        """A restore raises its fence (agency_maintenance --on --restore) while the first migration
        runs and the second waits for the lock. The first records but leaves the restore's fence;
        the second refuses under the lock and runs nothing."""

        def restore_claims():
            schema.set_maintenance(OTHER_AGENCY_ID, True, schema.FENCE_RESTORE)

        events, errors = self.two_migrators(while_second_waits=restore_claims)
        self.assertEqual(list(errors), ["second"])
        self.assertIn("RestoreInProgress", errors["second"])
        self.assertEqual(
            [event[:2] for event in events],
            [("first", "drain"), ("first", "operation"), ("second", "drain")],
        )
        self.assert_each_operation_ran_under_its_own_drained_fence(events)
        row = Agency.objects.get(pk=OTHER_AGENCY_ID)
        self.assertEqual(
            (row.maintenance, row.maintenance_reason, row.applied_migrations),
            (True, schema.FENCE_RESTORE, self.full_record()),
        )
        self.assert_agency_lock_free()
        self.assertEqual(self.status(), 503)

    def test_only_the_ordered_handoff_lowers_a_restores_fence(self):
        """Codex (PR #395): cya-restore holds no application lock, so --off cannot tell it is still
        running. While a restore holds the fence, --off refuses and changes nothing, and --on
        leaves it the restore's; only --restore-done, then a migration, then --off serve it."""
        self.maintenance("--on", "--restore")
        # The restore is writing: the record describes the database from before it.
        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(applied_migrations=None)

        def unchanged():
            row = Agency.objects.get(pk=OTHER_AGENCY_ID)
            return row.maintenance, row.maintenance_reason, row.applied_migrations

        during = unchanged()
        self.assertEqual(during, (True, schema.FENCE_RESTORE, None))
        generation = Agency.objects.get(pk=OTHER_AGENCY_ID).schema_generation
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                with self.assertRaisesRegex(CommandError, "--restore-done"):
                    self.maintenance("--off")
                self.assertEqual(unchanged(), during)
                self.assertEqual(
                    Agency.objects.get(pk=OTHER_AGENCY_ID).schema_generation, generation
                )
                self.assertEqual(self.status(), 503)
                self.assertFalse(self.socket_open())
                self.assertIn("SchemaBehind", self.job() or "")
        with self.assertRaises(schema.RestoreInProgress):
            schema.set_maintenance(OTHER_AGENCY_ID, False)
        # An operator's --on during the restore does not take the fence from it.
        out = io.StringIO()
        call_command("agency_maintenance", "--agency", OTHER_AGENCY_ID, "--on", stdout=out)
        self.assertIn("for a restore", out.getvalue())
        self.assertEqual(unchanged(), during)
        with self.assertRaisesRegex(CommandError, "--restore-done"):
            self.maintenance("--off")
        with self.assertRaisesRegex(CommandError, "RestoreInProgress"):
            self.migrate()
        self.assertEqual(unchanged(), during)
        self.assertEqual(self.status(), 503)
        # The restore has exited: the ordered handoff.
        self.maintenance("--restore-done")
        self.assertEqual(self.fence(), (True, schema.FENCE_MANUAL))
        self.assertEqual(self.status(), 503)
        self.assertIn("stays on", self.migrate())
        self.assertEqual(unchanged(), (True, schema.FENCE_MANUAL, self.full_record()))
        self.assertEqual(self.status(), 503)
        self.maintenance("--off")
        self.assertEqual(unchanged(), (False, "", self.full_record()))
        self.assert_served()

    def test_a_restore_raised_over_a_running_migration_keeps_it_from_lowering_the_fence(self):
        """--on --restore while a migration holds the fence: the migration records but leaves the
        restore's fence, and --off still refuses it."""

        def operation(*args, **kwargs):
            # --on --restore's first raise, made before it waits for the migration's lock.
            schema.set_maintenance(OTHER_AGENCY_ID, True, schema.FENCE_RESTORE)

        with mock.patch.object(for_agencies_command, "call_command", side_effect=operation):
            self.assertIn("stays on", self.migrate())
        self.assertEqual(self.fence(), (True, schema.FENCE_RESTORE))
        with self.assertRaisesRegex(CommandError, "--restore-done"):
            self.maintenance("--off")
        self.assertEqual(self.fence(), (True, schema.FENCE_RESTORE))
        self.assertEqual(self.status(), 503)

    def test_a_login_that_cannot_read_django_migrations_cannot_lower_the_fence(self):
        call_command(
            "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--on", stdout=io.StringIO()
        )
        with mock.patch.object(MigrationRecorder, "has_table", return_value=False):
            with self.assertRaisesRegex(CommandError, "schema owner"):
                call_command(
                    "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--off", stdout=io.StringIO()
                )
        self.assertTrue(Agency.objects.get(pk=OTHER_AGENCY_ID).maintenance)
        self.assertEqual(self.status(), 503)
