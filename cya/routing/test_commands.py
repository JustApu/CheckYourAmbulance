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


class ForAgenciesTests(OtherAgencyDatabase, TransactionTestCase):
    def setUp(self):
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
        def behind():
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

    def test_migrate_agencies_brings_each_agency_up_to_date(self):
        out = io.StringIO()
        call_command("migrate_agencies", stdout=out, stderr=out)
        self.assertEqual(out.getvalue().count("== agency"), 2)
        for agency_id in (TEST_AGENCY_ID, OTHER_AGENCY_ID):
            with use_agency(agency_id):
                self.assertFalse(schema.schema_behind())

    def test_it_will_not_run_itself(self):
        with self.assertRaises(CommandError):
            call_command("for_agencies", "--all-agencies", "--", "migrate_agencies")
