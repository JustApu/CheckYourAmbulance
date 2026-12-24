"""Copying the synthetic database into a marked synthetic test agency (SPEC 10.0.0 TEN-12; #371).

The database tests create databases, accounts and grants, so they need a disposable DBA
principal: CI opts in with CYA_DB_SECURITY_TESTS=1, as for cya.routing.test_provisioning.
"""

import io
import os
import re
import shutil
import tempfile
import uuid
from unittest import mock, skipUnless

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, connections
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from cya.accounts.models import Organization
from cya.routing import context, names, provisioning, synthetic_copy
from cya.routing.context import physical_name, use_agency
from cya.routing.models import SYNTHETIC_NAME_PREFIX, Agency
from cya.routing.tests import RoutingAuditCleanup, delete_agency_for_test

HOST = "%"
NAME = SYNTHETIC_NAME_PREFIX + " (shared test data)"


@override_settings(CYA_DATABASE_ROLE="schema_owner")
class CopyRequestTests(SimpleTestCase):
    def request(self, **changes):
        values = dict(
            source="cya",
            source_organization=str(uuid.uuid4()),
            name=NAME,
            runtime_host="localhost",
        )
        values.update(changes)
        return synthetic_copy.Request(**values)

    def test_a_valid_request_passes(self):
        with mock.patch.object(synthetic_copy, "_source_name", return_value="cya"):
            self.assertEqual(synthetic_copy.check_request(self.request(name=f" {NAME} ")), NAME)

    def test_refusals(self):
        cases = {
            "role": (self.request(), {"CYA_DATABASE_ROLE": "runtime"}),
            "empty name": (self.request(name="  "), {}),
            "long name": (self.request(name=SYNTHETIC_NAME_PREFIX + "x" * 200), {}),
            "unmarked name": (self.request(name="Example Agency"), {}),
            "host": (self.request(runtime_host="local'host"), {}),
            "quoted source": (self.request(source="cya`x"), {}),
            "wildcard source": (self.request(source="cya%"), {}),
            "empty source": (self.request(source=""), {}),
            "agency source": (self.request(source=names.database_name(uuid.uuid4())), {}),
            "no designated organization": (self.request(source_organization=""), {}),
            "designated organization not a UUID": (self.request(source_organization="cya"), {}),
        }
        for label, (request, overrides) in cases.items():
            with (
                self.subTest(label),
                override_settings(**overrides),
                self.assertRaises(synthetic_copy.CopyRefused),
            ):
                synthetic_copy.check_request(request)

    def test_the_comparison_names_counts_not_contents(self):
        expected = {"a": (1, 10), "b": (2, 20)}
        synthetic_copy.compare(expected, dict(expected), "same")
        cases = {
            "the table sets differ": {"a": (1, 10)},
            "row counts differ in 1 table": {"a": (1, 10), "b": (3, 20)},
            "checksums differ in 1 table": {"a": (1, 11), "b": (2, 20)},
        }
        for message, found in cases.items():
            with (
                self.subTest(message),
                self.assertRaisesRegex(synthetic_copy.CopyMismatch, message),
            ):
                synthetic_copy.compare(expected, found, "copy")

    def test_a_missing_client_is_refused(self):
        with (
            mock.patch.object(synthetic_copy.shutil, "which", return_value=None),
            self.assertRaises(synthetic_copy.CopyRefused),
        ):
            synthetic_copy._client(synthetic_copy.DUMP_CLIENTS)

    def test_the_password_never_reaches_the_command_line(self):
        fake = {"NAME": "x", "USER": "owner", "PASSWORD": "pw-secret", "HOST": "h", "PORT": "1"}
        fake["OPTIONS"] = {}
        with mock.patch.dict(synthetic_copy.connections.settings, {"routing": fake}):
            args, env = synthetic_copy._client_command("/usr/bin/mariadb-dump", "cya")
        self.assertEqual(args[0], "/usr/bin/mariadb-dump")
        self.assertEqual(args[-1], "cya")
        self.assertFalse([arg for arg in args if "pw-secret" in arg])
        self.assertEqual(env["MYSQL_PWD"], "pw-secret")


@skipUnless(os.environ.get("CYA_DB_SECURITY_TESTS") == "1", "requires disposable DBA principal")
class SyntheticCopyTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", "routing"}

    def setUp(self):
        self.directory = tempfile.mkdtemp()
        os.chmod(self.directory, 0o711 if os.geteuid() == 0 else 0o700)
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        settings = override_settings(
            CYA_DATABASE_ROLE="schema_owner", CYA_AGENCY_CREDENTIALS_DIR=self.directory
        )
        settings.enable()
        self.addCleanup(settings.disable)
        self.base = connections.settings[DEFAULT_DB_ALIAS]["NAME"]
        self.source = f"{self.base}_synsrc"
        self.agency_id = str(uuid.uuid4())
        self.name = names.database_name(self.agency_id)
        self.copy_physical = physical_name(self.name)
        self.user = provisioning.runtime_username(self.agency_id)
        self.old_login = "cya_test_old_" + uuid.uuid4().hex[:12]
        self.addCleanup(self.remove_everything)
        self.make_source()

    # The source: the test agency's migrated schema with one organization and its data, cloned
    # under a name that is neither routing nor an agency's, as the previous release's database.

    def make_source(self):
        # Rows go into the clone only: the test agency's database must stay flushable, and its
        # severity revisions are immutable.
        self.sql(f"DROP DATABASE IF EXISTS `{self.source}`")
        self.sql(
            f"CREATE DATABASE `{self.source}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
        connections[DEFAULT_DB_ALIAS].creation._clone_db(self.base, self.source)
        self.sql(f"DELETE FROM `{self.source}`.`organization`")
        self.sql(
            f"INSERT INTO `{self.source}`.`organization` (id, name, station_zone, active) "
            "VALUES (%s, 'Synthetic Fleet', 'America/New_York', 1)",
            [self.agency_id],
        )
        # The previous release's runtime account, which the copy must leave unchanged.
        self.sql("CREATE USER %s@%s IDENTIFIED BY %s", [self.old_login, HOST, uuid.uuid4().hex])
        self.sql(
            f"GRANT SELECT, INSERT ON `{self.source}`.`organization` TO %s@%s",
            [
                self.old_login,
                HOST,
            ],
        )

    def sql(self, statement, params=None):
        with connections["routing"].cursor() as cursor:
            cursor.execute(statement, params)
            return cursor.fetchall() if cursor.description else None

    def grants(self, user):
        return sorted(row[0] for row in self.sql("SHOW GRANTS FOR %s@%s", [user, HOST]))

    def database_exists(self, name):
        rows = self.sql(
            "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s", [name]
        )
        return rows[0][0] == 1

    def account_exists(self):
        return self.sql("SELECT COUNT(*) FROM mysql.user WHERE User = %s", [self.user])[0][0] > 0

    def remove_everything(self):
        delete_agency_for_test(self.agency_id)
        self.sql(f"DROP DATABASE IF EXISTS `{self.copy_physical}`")
        self.sql(f"DROP DATABASE IF EXISTS `{self.source}`")
        self.sql("DROP USER IF EXISTS %s@%s", [self.user, HOST])
        self.sql("DROP USER IF EXISTS %s@%s", [self.old_login, HOST])

    def assert_nothing_left(self, before, old_grants):
        self.assertFalse(self.database_exists(self.copy_physical))
        self.assertFalse(self.account_exists())
        self.assertFalse(os.path.lexists(os.path.join(self.directory, self.name + ".env")))
        self.assertFalse(Agency.objects.filter(pk=self.agency_id).exists())
        synthetic_copy.compare(before, synthetic_copy.snapshot(self.source), "source")
        self.assertEqual(self.grants(self.old_login), old_grants)

    def service_user(self):
        return "nobody" if os.geteuid() == 0 else None

    def request(self, **changes):
        values = dict(
            source=self.source,
            source_organization=self.agency_id,
            name=NAME,
            runtime_host=HOST,
            service_user=self.service_user(),
        )
        values.update(changes)
        return synthetic_copy.Request(**values)

    def run_command(self, *extra):
        out = io.StringIO()
        arguments = ["--source", self.source, "--source-organization", self.agency_id]
        arguments += ["--name", NAME, "--runtime-host", HOST]
        if self.service_user():
            arguments += ["--service-user", self.service_user()]
        call_command("copy_synthetic_database", *arguments, *extra, stdout=out)
        return out.getvalue()

    # The whole path.

    def test_the_copy_is_a_verified_marked_agency_with_its_own_runtime_login(self):
        before = synthetic_copy.snapshot(self.source)
        old_grants = self.grants(self.old_login)
        output = self.run_command()
        self.assertIn(f"Copied into synthetic agency {self.agency_id}", output)

        agency = Agency.objects.get(pk=self.agency_id)
        self.assertEqual(
            (agency.name, agency.state, agency.database_name, agency.synthetic, agency.maintenance),
            (NAME, Agency.ACTIVE, self.name, True, False),
        )
        self.assertTrue(agency.applied_migrations)
        # The routing entry carries the source organization's zone (TIME-5, #484).
        self.assertEqual(agency.station_zone, "America/New_York")
        # The copy holds what the source holds; the source and its account are unchanged.
        synthetic_copy.compare(before, synthetic_copy.snapshot(self.copy_physical), "copy")
        synthetic_copy.compare(before, synthetic_copy.snapshot(self.source), "source")
        self.assertEqual(self.grants(self.old_login), old_grants)
        # The new account's grants name the copy only, literally, at table level (TEN-10).
        for line in self.grants(self.user):
            target = re.search(r" ON (\S+) TO ", line).group(1)
            self.assertTrue(
                target == "*.*"
                and line.startswith("GRANT USAGE ON")
                or target.startswith(f"`{self.copy_physical}`."),
                line,
            )
        status = os.lstat(os.path.join(self.directory, self.name + ".env"))
        self.assertEqual(status.st_mode & 0o777, 0o600)
        with use_agency(self.agency_id):
            organization = Organization.objects.get()
        self.assertEqual((organization.pk, organization.name), (self.agency_id, "Synthetic Fleet"))
        if os.geteuid() == 0:
            return  # the file belongs to the service user; provisioning tests cover reading it
        out = io.StringIO()
        with (
            override_settings(CYA_DATABASE_ROLE="runtime"),
            mock.patch.object(context, "_test_shared_credentials", False),
            use_agency(self.agency_id),
        ):
            call_command("verify_audit_runtime", stdout=out)
            with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
                cursor.execute("SELECT CURRENT_USER()")
                current = cursor.fetchone()[0]
        self.assertIn("Runtime privileges verified", out.getvalue())
        self.assertEqual(current.rpartition("@")[0], self.user)

    def test_dry_run_writes_nothing(self):
        before = synthetic_copy.snapshot(self.source)
        old_grants = self.grants(self.old_login)
        output = self.run_command("--dry-run")
        self.assertIn(f"database {self.name} as synthetic agency {self.agency_id}", output)
        self.assertIn(f"{len(before)} tables", output)
        self.assert_nothing_left(before, old_grants)

    def test_a_second_run_reports_done_and_changes_nothing(self):
        self.run_command()
        after_first = synthetic_copy.snapshot(self.copy_physical)
        grants = self.grants(self.user)
        for extra in ([], ["--dry-run"]):
            with self.subTest(extra=extra):
                self.assertIn("Already done", self.run_command(*extra))
        synthetic_copy.compare(after_first, synthetic_copy.snapshot(self.copy_physical), "copy")
        self.assertEqual(self.grants(self.user), grants)

    # Any failure stops the copy, removes what it created and leaves the source unchanged.

    def test_a_failure_at_each_step_leaves_nothing_and_the_source_unchanged(self):
        before = synthetic_copy.snapshot(self.source)
        old_grants = self.grants(self.old_login)
        steps = [
            (provisioning, "create_database"),
            (synthetic_copy, "dump_and_load"),
            (provisioning, "migrate_database"),
            (synthetic_copy, "check_organization"),
            (provisioning, "create_runtime_account"),
            (provisioning, "grant_runtime_privileges"),
            (provisioning, "check_declared_grants"),
            (provisioning, "check_effective_access"),
            (synthetic_copy, "verify_audit_schema"),
            (synthetic_copy, "verify_projection"),
            (provisioning, "write_credentials"),
            (provisioning, "register_agency"),
        ]
        for module, step in steps:
            with self.subTest(step):
                original = getattr(module, step)
                # The routing entry commits in its own transaction, so its failure comes first.
                first = step == "register_agency"

                def failing(*args, original=original, first=first, **kwargs):
                    if not first:
                        original(*args, **kwargs)
                    raise CommandError("injected")

                with (
                    mock.patch.object(module, step, failing),
                    self.assertRaises(synthetic_copy.CopyFailed) as caught,
                ):
                    synthetic_copy.copy(self.request())
                self.assertEqual(caught.exception.leftovers, [])
                self.assert_nothing_left(before, old_grants)

    def test_a_copy_that_differs_from_the_source_stops(self):
        before = synthetic_copy.snapshot(self.source)
        old_grants = self.grants(self.old_login)
        original = synthetic_copy.dump_and_load

        def altered(source, the_plan):
            original(source, the_plan)
            self.sql(f"UPDATE `{the_plan.physical_name}`.`organization` SET name = 'changed'")

        with (
            mock.patch.object(synthetic_copy, "dump_and_load", altered),
            self.assertRaises(synthetic_copy.CopyFailed) as caught,
        ):
            synthetic_copy.copy(self.request())
        self.assertEqual(caught.exception.step, "copy comparison")
        self.assertIsInstance(caught.exception.cause, synthetic_copy.CopyMismatch)
        self.assert_nothing_left(before, old_grants)

    def test_a_copy_whose_organization_is_not_the_agency_stops(self):
        """TEN-3: agency sign-in (#365) binds users in the organization with the agency's id."""
        before = synthetic_copy.snapshot(self.source)
        old_grants = self.grants(self.old_login)
        original = provisioning.migrate_database

        def renumbered(the_plan, stdout=None):
            # An organization id cannot change (guarded), so a second organization stands in for
            # a copy that is not exactly the agency's.
            original(the_plan, stdout)
            self.sql(
                f"INSERT INTO `{the_plan.physical_name}`.`organization` "
                "(id, name, station_zone, active) VALUES (%s, 'Other', 'UTC', 1)",
                [str(uuid.uuid4())],
            )

        with (
            mock.patch.object(provisioning, "migrate_database", renumbered),
            self.assertRaises(synthetic_copy.CopyFailed) as caught,
        ):
            synthetic_copy.copy(self.request())
        self.assertEqual(caught.exception.step, "organization check")
        self.assertIsInstance(caught.exception.cause, synthetic_copy.OrganizationMismatch)
        self.assert_nothing_left(before, old_grants)

    def test_a_write_to_the_source_during_the_copy_stops_it(self):
        old_grants = self.grants(self.old_login)
        original = synthetic_copy.verify_projection

        def written(the_plan, stdout=None):
            original(the_plan, stdout)
            self.sql(f"UPDATE `{self.source}`.`organization` SET name = 'written'")

        with (
            mock.patch.object(synthetic_copy, "verify_projection", written),
            self.assertRaises(synthetic_copy.CopyFailed) as caught,
        ):
            synthetic_copy.copy(self.request())
        self.assertEqual(caught.exception.step, "source unchanged")
        self.assertIsInstance(caught.exception.cause, synthetic_copy.CopyMismatch)
        self.assert_nothing_left(synthetic_copy.snapshot(self.source), old_grants)

    def test_a_failing_dump_stops_the_copy(self):
        before = synthetic_copy.snapshot(self.source)
        old_grants = self.grants(self.old_login)
        with (
            mock.patch.object(synthetic_copy, "DUMP_OPTIONS", ("--no-such-option",)),
            self.assertRaises(synthetic_copy.CopyFailed) as caught,
        ):
            synthetic_copy.copy(self.request())
        self.assertEqual(caught.exception.step, "dump and load")
        self.assertIsInstance(caught.exception.cause, synthetic_copy.ClientFailed)
        self.assert_nothing_left(before, old_grants)

    # Refused before anything is written.

    def test_refused_sources_and_states(self):
        before = synthetic_copy.snapshot(self.source)
        old_grants = self.grants(self.old_login)
        routing = connections.settings["routing"]["NAME"]
        for label, source in {
            "routing database": routing,
            "the test agency's database": self.base,
            "missing": f"{self.base}_nosuchdb",
        }.items():
            with self.subTest(label), self.assertRaises(synthetic_copy.CopyRefused):
                synthetic_copy.check_ready(self.request(source=source))
        # Leftovers of an earlier run are never adopted or dropped.
        self.sql(f"CREATE DATABASE `{self.copy_physical}`")
        with self.assertRaisesRegex(synthetic_copy.CopyRefused, "left by an earlier run"):
            synthetic_copy.copy(self.request())
        self.assertTrue(self.database_exists(self.copy_physical))
        self.sql(f"DROP DATABASE `{self.copy_physical}`")
        path = os.path.join(self.directory, self.name + ".env")
        open(path, "w").close()
        with self.assertRaisesRegex(synthetic_copy.CopyRefused, "credentials file"):
            synthetic_copy.copy(self.request())
        os.unlink(path)
        # A routing entry with the organization's id that is not this copy.
        Agency.objects.create(
            id=self.agency_id, name="Example Agency", database_name=self.name, synthetic=False
        )
        with self.assertRaisesRegex(synthetic_copy.CopyRefused, "another routing entry"):
            synthetic_copy.copy(self.request())
        Agency.objects.filter(pk=self.agency_id).delete()
        # A source whose organization is not the owner-designated one: nothing is copied, even
        # though the source is otherwise acceptable.
        with self.assertRaisesRegex(synthetic_copy.CopyRefused, "owner-designated"):
            synthetic_copy.copy(self.request(source_organization=str(uuid.uuid4())))
        with self.assertRaisesRegex(synthetic_copy.CopyRefused, "owner-designated"):
            synthetic_copy.check_ready(self.request(source_organization=str(uuid.uuid4())))
        # A source with two organizations.
        self.sql(
            f"INSERT INTO `{self.source}`.`organization` (id, name, station_zone, active) "
            "VALUES (%s, 'Second', 'UTC', 1)",
            [str(uuid.uuid4())],
        )
        with self.assertRaisesRegex(synthetic_copy.CopyRefused, "exactly one organization"):
            synthetic_copy.copy(self.request())
        self.sql(f"DELETE FROM `{self.source}`.`organization` WHERE name = 'Second'")
        # A source last migrated part way along the chain before the reset (issue #720): its
        # copy's migrate would refuse it, so the copy is refused before anything is written.
        self.sql(
            f"INSERT INTO `{self.source}`.`django_migrations` (app, name, applied) "
            "VALUES ('cya_inventory', '0068_backdating_window_rules', NOW())"
        )
        with self.assertRaisesRegex(synthetic_copy.CopyRefused, "does not record every migration"):
            synthetic_copy.check_ready(self.request())
        self.sql(
            f"DELETE FROM `{self.source}`.`django_migrations` "
            "WHERE name = '0068_backdating_window_rules'"
        )
        self.assert_nothing_left(before, old_grants)

    def test_the_command_reports_a_refusal_without_details(self):
        with self.assertRaisesRegex(CommandError, "^Refused: .*the source is unchanged"):
            call_command(
                "copy_synthetic_database",
                "--source",
                self.source,
                "--source-organization",
                self.agency_id,
                "--name",
                "Example Agency",
                "--runtime-host",
                HOST,
                stdout=io.StringIO(),
            )
