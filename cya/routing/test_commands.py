"""The for_agencies wrapper, migrate_agencies and the TEN-11 schema check (issue #363, part 2)."""

import contextlib
import io
import uuid
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TransactionTestCase, override_settings

from cya.accounts.models import Organization
from cya.routing import names, schema
from cya.routing.context import selected, use_agency
from cya.routing.management.commands import for_agencies as for_agencies_command
from cya.routing.middleware import SESSION_AGENCY_KEY
from cya.routing.models import Agency
from cya.routing.tests import OTHER_AGENCY_ID, OtherAgencyDatabase, _session_cookie
from cya.testing.agency import TEST_AGENCY_ID

PROBE = (
    "from cya.accounts.models import Organization; "
    "print('NAMES', sorted(Organization.objects.values_list('name', flat=True)))"
)


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        try:
            call_command("for_agencies", *argv, stdout=out, stderr=err)
            error = None
        except CommandError as raised:
            error = raised
    return printed.getvalue(), out.getvalue() + err.getvalue(), error


@override_settings(CYA_MIGRATION_DRAIN_SECONDS=0)
class ForAgenciesTests(OtherAgencyDatabase, TransactionTestCase):
    def setUp(self):
        # Patched on the imported module: a dotted path would need the module imported already,
        # which a fresh parallel worker has not done.
        sleep = mock.patch.object(for_agencies_command.time, "sleep")
        self.sleeps = sleep.start()
        self.addCleanup(sleep.stop)
        schema.forget()
        self.addCleanup(schema.forget)
        self.register_agencies()
        Organization.objects.create(name="Agency A organization", station_zone="UTC")
        with use_agency(OTHER_AGENCY_ID):
            Organization.objects.create(name="Agency B organization", station_zone="UTC")

    def tearDown(self):
        with use_agency(OTHER_AGENCY_ID):
            Organization.objects.all().delete()
        super().tearDown()

    def test_each_agency_runs_in_its_own_database(self):
        printed, _log, error = run("--all-agencies", "--", "shell", "-c", PROBE)
        self.assertIsNone(error)
        lines = [line for line in printed.splitlines() if line.startswith("NAMES")]
        self.assertEqual(
            lines,
            ["NAMES ['Agency A organization']", "NAMES ['Agency B organization']"],
        )
        self.assertEqual(selected().agency_id, TEST_AGENCY_ID)

    def test_one_agency_and_the_agency_placeholder(self):
        printed, _log, error = run(
            "--agency", OTHER_AGENCY_ID, "--", "shell", "-c", "print('ID', '{agency}')"
        )
        self.assertIsNone(error)
        self.assertIn(f"ID {OTHER_AGENCY_ID}", printed)
        self.assertNotIn(TEST_AGENCY_ID, printed)

    def test_suspended_and_closed_agencies_are_filtered(self):
        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(state=Agency.SUSPENDED)
        printed, _log, _error = run("--all-agencies", "--", "shell", "-c", PROBE)
        self.assertEqual(printed.count("NAMES"), 1)
        printed, _log, _error = run(
            "--all-agencies", "--include-suspended", "--", "shell", "-c", PROBE
        )
        self.assertEqual(printed.count("NAMES"), 2)
        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(state=Agency.CLOSED)
        printed, _log, _error = run(
            "--all-agencies", "--include-suspended", "--", "shell", "-c", PROBE
        )
        self.assertEqual(printed.count("NAMES"), 1)
        with self.assertRaises(CommandError):
            call_command("for_agencies", "--agency", OTHER_AGENCY_ID, "--", "shell")

    def test_one_failing_agency_does_not_stop_the_others(self):
        missing = str(uuid.uuid4())
        Agency.objects.create(
            id=missing, name="No database synthetic", database_name=names.database_name(missing)
        )
        printed, log, error = run("--all-agencies", "--", "shell", "-c", PROBE)
        self.assertEqual(printed.count("NAMES"), 2)
        self.assertIsNotNone(error)
        self.assertIn(missing, str(error))
        self.assertIn("failed", log)

    def test_a_behind_agency_is_skipped_and_refused_while_the_other_works(self):
        def behind(recorded):
            return selected().agency_id == OTHER_AGENCY_ID

        with mock.patch("cya.routing.schema.schema_behind", side_effect=behind):
            printed, _log, error = run("--all-agencies", "--", "shell", "-c", PROBE)
            self.assertEqual(printed.count("NAMES"), 1)
            self.assertIn("Agency A organization", printed)
            self.assertIn("SchemaBehind", str(error))

            with override_settings(ALLOWED_HOSTS=["testserver"]):
                for agency_id, expected in ((OTHER_AGENCY_ID, 503), (TEST_AGENCY_ID, 200)):
                    client = Client()
                    cookie = _session_cookie({SESSION_AGENCY_KEY: agency_id})
                    client.cookies["cya_session"] = cookie
                    response = client.get("/manifest.webmanifest")
                    self.assertEqual(response.status_code, expected, agency_id)

    def test_the_fence_is_on_while_migrating_and_off_only_after_success(self):
        from cya.routing.management.commands import for_agencies

        seen = []
        real_call = for_agencies.call_command

        def watching(name, *argv, **kwargs):
            seen.append(Agency.objects.get(pk=selected().agency_id).maintenance)
            if selected().agency_id == OTHER_AGENCY_ID:
                raise RuntimeError("synthetic migration failure")
            return real_call(name, *argv, **kwargs)

        before = dict(Agency.objects.values_list("pk", "schema_generation"))
        with mock.patch.object(for_agencies, "call_command", side_effect=watching):
            _printed, _log, error = run("--all-agencies", "--", "migrate", "--noinput")
        self.assertEqual(seen, [True, True])  # every worker sees the fence during the run
        self.assertIsNotNone(error)
        rows = {str(r.pk): r for r in Agency.objects.all()}
        self.assertFalse(rows[TEST_AGENCY_ID].maintenance)  # succeeded: fence off
        self.assertTrue(rows[OTHER_AGENCY_ID].maintenance)  # failed: fence stays on
        self.assertEqual(rows[TEST_AGENCY_ID].schema_generation, before[TEST_AGENCY_ID] + 2)
        self.assertEqual(rows[OTHER_AGENCY_ID].schema_generation, before[OTHER_AGENCY_ID] + 1)

    def test_migrate_waits_for_the_drain_period_after_fencing(self):
        from cya.routing.management.commands import for_agencies

        order = []
        self.sleeps.side_effect = lambda seconds: order.append(("sleep", seconds))

        def migrate(*args, **kwargs):
            order.append(("migrate", Agency.objects.get(pk=selected().agency_id).maintenance))

        with (
            override_settings(CYA_MIGRATION_DRAIN_SECONDS=7, CYA_LIVE_AUTH_RECHECK_SECONDS=60),
            mock.patch.object(for_agencies, "call_command", side_effect=migrate),
        ):
            run("--agency", OTHER_AGENCY_ID, "--", "migrate", "--noinput")
        # The drain is at least one socket reauthorization interval plus a margin.
        self.assertEqual(order, [("sleep", 65), ("migrate", True)])

    def test_the_drain_cannot_be_configured_away(self):
        with override_settings(CYA_MIGRATION_DRAIN_SECONDS=0, CYA_LIVE_AUTH_RECHECK_SECONDS=300):
            self.assertEqual(schema.drain_seconds(), 305)

    def test_a_job_does_not_run_while_the_agency_lock_is_held(self):
        import threading

        from django.db import connections

        from cya.routing.management.commands import for_agencies

        held, release = threading.Event(), threading.Event()

        def holder():
            try:
                with schema.agency_lock(OTHER_AGENCY_ID, 5):
                    held.set()
                    release.wait(30)
            finally:
                connections.close_all()

        thread = threading.Thread(target=holder)
        thread.start()
        try:
            self.assertTrue(held.wait(30))
            with mock.patch.object(for_agencies, "JOB_LOCK_TIMEOUT", 1):
                printed, _log, error = run("--all-agencies", "--", "shell", "-c", PROBE)
            self.assertEqual(printed.count("NAMES"), 1)  # agency A ran; B waited, then gave up
            self.assertIn("AgencyBusy", str(error))
        finally:
            release.set()
            thread.join(30)

    def test_requests_are_refused_while_fenced_and_served_after(self):
        with override_settings(ALLOWED_HOSTS=["testserver"]):

            def status():
                client = Client()
                client.cookies["cya_session"] = _session_cookie(
                    {SESSION_AGENCY_KEY: OTHER_AGENCY_ID}
                )
                return client.get("/manifest.webmanifest").status_code

            self.assertEqual(status(), 200)  # current, and now cached for this generation
            call_command(
                "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--on", stdout=io.StringIO()
            )
            self.assertEqual(status(), 503)  # the cached pass does not outlive the fence
            call_command(
                "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--off", stdout=io.StringIO()
            )
            self.assertEqual(status(), 200)
            printed, _log, error = run("--agency", OTHER_AGENCY_ID, "--", "shell", "-c", PROBE)
            self.assertIsNone(error)
            self.assertIn("Agency B organization", printed)

    def test_live_update_callbacks_refuse_a_fenced_agency(self):
        from asgiref.sync import async_to_sync

        from cya.live_updates.auth import socket_access, socket_access_still_valid
        from cya.routing.context import Selection

        agency = Selection(OTHER_AGENCY_ID, names.database_name(OTHER_AGENCY_ID), routed=True)
        call_command(
            "agency_maintenance", "--agency", OTHER_AGENCY_ID, "--on", stdout=io.StringIO()
        )
        self.assertIsNone(async_to_sync(socket_access)(agency, {}, str(uuid.uuid4())))
        self.assertFalse(
            async_to_sync(socket_access_still_valid)(
                agency, str(uuid.uuid4()), OTHER_AGENCY_ID, str(uuid.uuid4()), 0
            )
        )

    def test_live_update_callbacks_refuse_a_missing_or_behind_agency(self):
        from asgiref.sync import async_to_sync

        from cya.live_updates import auth
        from cya.routing.context import Selection

        agency = Selection(OTHER_AGENCY_ID, names.database_name(OTHER_AGENCY_ID), routed=True)
        args = (agency, str(uuid.uuid4()), OTHER_AGENCY_ID, str(uuid.uuid4()), "s")
        with mock.patch.object(auth, "_session_participant", return_value=True) as work:
            self.assertTrue(async_to_sync(auth.session_participant)(*args))
            self.assertEqual(work.call_count, 1)
            # The agency's database is behind this release's migrations.
            schema.forget()
            with mock.patch.object(schema, "schema_behind", return_value=True):
                self.assertFalse(async_to_sync(auth.session_participant)(*args))
            # The routing row is gone after the socket was selected.
            gone = Selection(str(uuid.uuid4()), names.database_name(OTHER_AGENCY_ID), routed=True)
            self.assertFalse(async_to_sync(auth.session_participant)(gone, *args[1:]))
            self.assertEqual(work.call_count, 1)  # no agency query ran for either refusal

    def test_raising_the_fence_waits_for_a_request_already_running(self):
        """A request paused inside its view holds its lease; the fence (and so any migration)
        waits until it finishes, and a request after that is refused."""
        import threading

        from django.db import connections

        from cya.routing import test_urls_lease
        from cya.routing.tests import mark_test_routes

        mark_test_routes(self, "test-lease-slow")
        test_urls_lease.ENTERED.clear()
        test_urls_lease.RELEASE.clear()
        test_urls_lease.FENCED.clear()
        test_urls_lease.SEEN.clear()
        results, fenced_at = {}, {}

        def request():
            try:
                client = Client()
                client.cookies["cya_session"] = _session_cookie(
                    {SESSION_AGENCY_KEY: OTHER_AGENCY_ID}
                )
                with override_settings(
                    ROOT_URLCONF="cya.routing.test_urls_lease", ALLOWED_HOSTS=["testserver"]
                ):
                    results["status"] = client.get("/slow/").status_code
            finally:
                connections.close_all()

        def fence():
            try:
                schema.set_maintenance(OTHER_AGENCY_ID, True)
                fenced_at["done"] = True
                test_urls_lease.FENCED.set()
            finally:
                connections.close_all()

        worker = threading.Thread(target=request)
        worker.start()
        self.assertTrue(test_urls_lease.ENTERED.wait(30))
        fencer = threading.Thread(target=fence)
        fencer.start()
        fencer.join(2)
        self.assertTrue(fencer.is_alive(), "the fence must wait for the running request")
        test_urls_lease.RELEASE.set()
        worker.join(30)
        fencer.join(30)
        self.assertEqual(results["status"], 200)
        # The view finished before the fence went up. (Checked inside the view: after the
        # response returns, the lease is gone and the fence may land at once.)
        self.assertIs(test_urls_lease.SEEN["fenced_during_view"], False)
        self.assertTrue(fenced_at.get("done"))
        with override_settings(ALLOWED_HOSTS=["testserver"]):
            client = Client()
            client.cookies["cya_session"] = _session_cookie({SESSION_AGENCY_KEY: OTHER_AGENCY_ID})
            self.assertEqual(client.get("/manifest.webmanifest").status_code, 503)

    def test_raising_the_fence_waits_for_a_live_update_callback_already_running(self):
        """A socket callback paused inside its agency database work holds the lease; the fence
        waits until it finishes, and the next callback is refused."""
        import threading

        from asgiref.sync import async_to_sync
        from django.db import connections

        from cya.live_updates import auth
        from cya.routing.context import Selection

        agency = Selection(OTHER_AGENCY_ID, names.database_name(OTHER_AGENCY_ID), routed=True)
        entered, release = threading.Event(), threading.Event()
        results, fenced_at = {}, {}

        def paused(*args):
            entered.set()
            release.wait(30)
            results["finished"] = len(fenced_at)
            return True

        def callback():
            try:
                results["open"] = async_to_sync(auth.session_participant)(
                    agency, str(uuid.uuid4()), OTHER_AGENCY_ID, str(uuid.uuid4()), "s"
                )
            finally:
                connections.close_all()

        def fence():
            try:
                schema.set_maintenance(OTHER_AGENCY_ID, True)
                fenced_at["done"] = True
            finally:
                connections.close_all()

        with mock.patch.object(auth, "_session_participant", side_effect=paused):
            worker = threading.Thread(target=callback)
            worker.start()
            self.assertTrue(entered.wait(30))
            fencer = threading.Thread(target=fence)
            fencer.start()
            fencer.join(2)
            self.assertTrue(fencer.is_alive(), "the fence must wait for the running callback")
            release.set()
            worker.join(30)
            fencer.join(30)
            self.assertTrue(results["open"])
            self.assertEqual(results["finished"], 0)  # the callback ended before the fence
            self.assertTrue(fenced_at.get("done"))
            self.assertFalse(
                async_to_sync(auth.session_participant)(
                    agency, str(uuid.uuid4()), OTHER_AGENCY_ID, str(uuid.uuid4()), "s"
                )
            )

    def test_migrate_agencies_brings_each_agency_up_to_date(self):
        # Agencies migrated before issue #392 have no record, so each is refused until migrated.
        Agency.objects.update(applied_migrations=None)
        out = io.StringIO()
        call_command("migrate_agencies", stdout=out, stderr=out)
        self.assertEqual(out.getvalue().count("== agency"), 2)
        for agency_id in (TEST_AGENCY_ID, OTHER_AGENCY_ID):
            row = Agency.objects.get(pk=agency_id)
            with use_agency(agency_id):
                self.assertEqual(row.applied_migrations, schema.database_migrations())
            recorded = schema.recorded_migrations(agency_id, row.schema_generation)
            self.assertFalse(schema.schema_behind(recorded))

    def test_it_will_not_run_itself(self):
        with self.assertRaises(CommandError):
            call_command("for_agencies", "--all-agencies", "--", "migrate_agencies")
