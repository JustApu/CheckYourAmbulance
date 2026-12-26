"""Agency provisioning (SPEC 9.0.0 TEN-10; issue #364).

The database tests create databases, accounts and grants, so they need a disposable DBA
principal: CI opts in with CYA_DB_SECURITY_TESTS=1, as for cya.tests.test_audit_runtime_db.
"""

import contextlib
import copy
import io
import os
import secrets
import shutil
import tempfile
import uuid
from unittest import mock, skipUnless

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, DatabaseError, OperationalError, connections
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings

from cya.accounts.models import Organization, User
from cya.authorization.models import RoleGrant
from cya.routing import context, launch_gate, names, provisioning, schema, synthetic_copy
from cya.routing.context import ROUTING_ALIAS, Selection, physical_name, use_agency
from cya.routing.middleware import SESSION_AGENCY_KEY, AgencyMiddleware
from cya.routing.models import SYNTHETIC_NAME_PREFIX, Agency
from cya.routing.tests import RoutingAuditCleanup, delete_agency_for_test

HOST = "%"
# The class below replaces migrate with a schema clone; one test runs the real one.
REAL_MIGRATE = provisioning.migrate_database


class GrantDatabaseTests(SimpleTestCase):
    def test_wildcards_are_escaped_for_database_level_grants(self):
        self.assertEqual(provisioning.grant_database("test_cya%x"), "test\\_cya\\%x")

    def test_a_tenant_name_needs_no_escaping(self):
        name = names.database_name(uuid.uuid4())
        self.assertEqual(provisioning.grant_database(name), name)

    def test_unsafe_names_are_refused(self):
        for bad in ["", "a\\b", "a`b", None]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                provisioning.grant_database(bad)

    def test_runtime_account_name(self):
        agency_id = uuid.uuid4()
        self.assertEqual(provisioning.runtime_username(agency_id), "cyar" + agency_id.hex)


@override_settings(CYA_DATABASE_ROLE="schema_owner")
class RequestTests(SimpleTestCase):
    def request(self, **changes):
        values = dict(
            name="Example Agency",
            time_zone="America/New_York",
            runtime_host="localhost",
            admin_email="admin@agency.example",
            modules=("vehicle_checks",),
        )
        values.update(changes)
        return provisioning.Request(**values)

    def test_a_valid_request_passes(self):
        self.assertEqual(provisioning.check_request(self.request(name=" Example ")), "Example")

    def test_refusals(self):
        cases = {
            "role": (self.request(), {"CYA_DATABASE_ROLE": "runtime"}),
            "empty name": (self.request(name="  "), {}),
            "long name": (self.request(name="x" * 201), {}),
            "zone": (self.request(time_zone="Mars/Base"), {}),
            "host": (self.request(runtime_host="local'host"), {}),
            "admin email": (self.request(admin_email="not-an-address"), {}),
            "unmarked synthetic": (self.request(synthetic=True), {}),
            "marked production": (self.request(name=SYNTHETIC_NAME_PREFIX + " A"), {}),
        }
        for label, (request, overrides) in cases.items():
            with (
                self.subTest(label),
                override_settings(**overrides),
                self.assertRaises(provisioning.ProvisioningRefused),
            ):
                provisioning.check_request(request)


def _clone_schema(the_plan, stdout=None):
    """Stand-in for migrate: load the test agency's migrated schema into the new database."""
    creation = connections[DEFAULT_DB_ALIAS].creation
    creation._clone_db(connections.settings[DEFAULT_DB_ALIAS]["NAME"], the_plan.physical_name)


class UndoTests(SimpleTestCase):
    """The undo list on its own: no database (issue #489)."""

    def test_both_failures_carry_the_undo_errors_and_correlation_id(self):
        errors = [("database", "OperationalError", 2013)]
        for failure in (provisioning.ProvisioningFailed, synthetic_copy.CopyFailed):
            with self.subTest(failure=failure.__name__):
                error = failure("grants", OSError(), ["database"], errors, "the-id")
                self.assertEqual(error.leftovers, ["database"])
                self.assertEqual(error.undo_errors, errors)
                self.assertEqual(error.correlation_id, "the-id")

    def test_a_failed_undo_is_retried_and_logged_without_its_text(self):
        undo = provisioning._Undo()
        undo.push("database", lambda: None)
        attempts = {"runtime account": 0, "credentials file": 0}

        def refused():
            attempts["runtime account"] += 1
            raise OperationalError(1205, "secret-name and SQL text")

        def refused_once():
            attempts["credentials file"] += 1
            if attempts["credentials file"] == 1:
                raise OSError("secret path")

        undo.push("runtime account", refused)
        undo.push("credentials file", refused_once)
        with (
            mock.patch.object(provisioning, "UNDO_RETRY_DELAY", 0),
            self.assertLogs("cya.routing.provisioning", "ERROR") as logged,
        ):
            self.assertEqual(undo.run(), ["runtime account"])
        self.assertEqual(attempts, {"runtime account": 2, "credentials file": 2})
        self.assertEqual(undo.errors, [("runtime account", "OperationalError", 1205)])
        self.assertEqual(len(logged.output), 3)
        self.assertIn("credentials file, attempt 1 of 2 (OSError)", logged.output[0])
        self.assertIn(
            "runtime account, attempt 2 of 2 (OperationalError, code 1205)", logged.output[2]
        )
        for line in logged.output:
            self.assertIn(undo.correlation_id, line)
            self.assertNotIn("secret", line)


@skipUnless(os.environ.get("CYA_DB_SECURITY_TESTS") == "1", "requires disposable DBA principal")
class ProvisioningTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", "routing"}

    def setUp(self):
        self.directory = tempfile.mkdtemp()
        # As root, the directory is root's and the service user must be able to traverse it,
        # as in production; otherwise it is this user's own.
        os.chmod(self.directory, 0o711 if os.geteuid() == 0 else 0o700)
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        settings = override_settings(
            CYA_DATABASE_ROLE="schema_owner", CYA_AGENCY_CREDENTIALS_DIR=self.directory
        )
        settings.enable()
        self.addCleanup(settings.disable)
        clone = mock.patch.object(provisioning, "migrate_database", _clone_schema)
        clone.start()
        self.addCleanup(clone.stop)
        self.agency_id = str(uuid.uuid4())
        self.name = names.database_name(self.agency_id)
        self.physical = physical_name(self.name)
        self.user = provisioning.runtime_username(self.agency_id)
        self.addCleanup(self.remove_everything)

    def owner(self):
        """The service user to name, and whether this process can read the file back itself.

        As root the file belongs to another user; provisioning still proves that user can read
        it (test_root_proves_the_service_user_can_read_the_credentials).
        """
        if os.geteuid() == 0:
            return "nobody", False
        return None, True

    def request(self, **changes):
        service_user, _readable = self.owner()
        values = dict(
            name="Example Agency",
            time_zone="America/New_York",
            runtime_host=HOST,
            admin_email="admin@agency.example",
            service_user=service_user,
            modules=("vehicle_checks",),
        )
        values.update(changes)
        return provisioning.Request(**values)

    def provision(self, **changes):
        return provisioning.provision(self.request(**changes), agency_id=self.agency_id)

    def sql(self, statement, params=None, alias="routing"):
        with connections[alias].cursor() as cursor:
            cursor.execute(statement, params)
            return cursor.fetchall() if cursor.description else None

    def database_exists(self, name):
        rows = self.sql(
            "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s", [name]
        )
        return rows[0][0] == 1

    def account_exists(self):
        return self.sql("SELECT COUNT(*) FROM mysql.user WHERE User = %s", [self.user])[0][0] > 0

    def remove_everything(self):
        self.sql(f"DROP DATABASE IF EXISTS `{self.physical}`")
        self.sql("DROP USER IF EXISTS %s@%s", [self.user, HOST])
        delete_agency_for_test(self.agency_id)

    def leftovers(self):
        """What a failed run left behind, by name."""
        found = {
            "database": self.database_exists(self.physical),
            "runtime account": self.account_exists(),
            "credentials file": os.path.lexists(os.path.join(self.directory, self.name + ".env")),
            "routing entry": Agency.objects.filter(pk=self.agency_id).exists(),
        }
        return [label for label, present in found.items() if present]

    def remove_leftovers(self):
        self.sql(f"DROP DATABASE IF EXISTS `{self.physical}`")
        self.sql("DROP USER IF EXISTS %s@%s", [self.user, HOST])
        path = os.path.join(self.directory, self.name + ".env")
        if os.path.lexists(path):
            os.unlink(path)
        delete_agency_for_test(self.agency_id)

    def assert_nothing_left(self):
        self.assertFalse(self.database_exists(self.physical))
        self.assertFalse(self.account_exists())
        self.assertFalse(os.path.lexists(os.path.join(self.directory, self.name + ".env")))
        self.assertFalse(Agency.objects.filter(pk=self.agency_id).exists())

    def runtime_cursor_settings(self, password):
        return provisioning._runtime_connection(
            provisioning.Plan(self.agency_id, self.name, self.physical, self.user, "", 0, 0),
            password,
        )

    def password(self):
        path = os.path.join(self.directory, self.name + ".env")
        with open(path, encoding="ascii") as handle:
            return dict(line.strip().split("=", 1) for line in handle)["CYA_DB_PASSWORD"]

    # The whole path.

    def test_provisioning_with_real_migrations_serves_the_agency_as_its_runtime_login(self):
        with mock.patch.object(provisioning, "migrate_database", REAL_MIGRATE):
            the_plan = self.provision()
        agency = Agency.objects.get(pk=self.agency_id)
        self.assertEqual(
            (agency.state, agency.database_name, agency.synthetic, agency.maintenance),
            (Agency.ACTIVE, self.name, False, False),
        )
        # The routing entry carries the organization's zone, for the console in every state (#484).
        self.assertEqual(agency.station_zone, self.request().time_zone)
        self.assertEqual(the_plan.runtime_user, self.user)
        status = os.lstat(the_plan.credentials_path)
        self.assertEqual(status.st_mode & 0o777, 0o600)
        charset = self.sql(
            "SELECT DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME "
            "FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s",
            [self.physical],
        )
        self.assertEqual(list(charset), [("utf8mb4", "utf8mb4_unicode_ci")])
        with use_agency(self.agency_id):
            administrator = User.objects.get()
            roles = set(
                RoleGrant.objects.filter(user_id=administrator.pk).values_list("role", flat=True)
            )
        # Unbound until its first verified sign-in (#365), so it cannot sign in yet.
        self.assertEqual(administrator.email, "admin@agency.example")
        self.assertIsNone(administrator.idp_issuer)
        self.assertIsNone(administrator.idp_subject)
        self.assertIn("ADMINISTRATOR", roles)
        _service_user, readable = self.owner()
        if not readable:
            return
        with (
            override_settings(CYA_DATABASE_ROLE="runtime"),
            mock.patch.object(context, "_test_shared_credentials", False),
            use_agency(self.agency_id),
        ):
            organization = Organization.objects.get()
            with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
                cursor.execute("SELECT CURRENT_USER()")
                current = cursor.fetchone()[0]
        self.assertEqual(organization.pk, self.agency_id)
        self.assertEqual(organization.station_zone, "America/New_York")
        self.assertEqual(current.rpartition("@")[0], self.user)

    def test_a_new_agency_starts_with_the_grants_of_its_maintenance_modules(self):
        """SPEC 19.0.0 MAZ-2: also when the module is chosen at setup, not only later."""
        from cya.maintenance.models import MaintenanceGrant

        with mock.patch.object(
            provisioning,
            "SUBSCRIBABLE_MODULES",
            provisioning.SUBSCRIBABLE_MODULES | {"vehicle_maintenance"},
        ):
            self.provision(modules=("vehicle_checks", "vehicle_maintenance"))
        with use_agency(self.agency_id):
            grants = set(MaintenanceGrant.objects.values_list("module", "effect"))
        self.assertEqual(grants, {("vehicle_maintenance", "ALLOW")})

    # Issue #392: TEN-11 as the least-privilege runtime logins.

    def routing_login(self):
        """A routing runtime login with its grants (ROUTING_RUNTIME_PRIVILEGES)."""
        login, password = "cya_test_" + uuid.uuid4().hex[:16], secrets.token_hex(24)
        self.sql("CREATE USER %s@%s IDENTIFIED BY %s", [login, HOST, password])
        self.addCleanup(self.sql, "DROP USER IF EXISTS %s@%s", [login, HOST])
        call_command(
            "audit_runtime_grants", "--routing", user=login, host=HOST, stdout=io.StringIO()
        )
        return login, password

    @contextlib.contextmanager
    def runtime_only(self, login, password):
        """Only the runtime logins work: both aliases connect as the routing login, the agency
        connection as the agency's own login (from its credentials file), in the runtime role,
        and any use of the privileged test connections fails the test."""
        privileged = {alias: connections[alias] for alias in (ROUTING_ALIAS, DEFAULT_DB_ALIAS)}
        agency_password = self.password()

        def credentials(name):
            # As root the file belongs to the service user, so the reader (which requires the
            # file to be the process's own) would refuse it; the login is the same either way.
            self.assertEqual(name, self.name)
            return self.user, agency_password

        with contextlib.ExitStack() as stack:
            stack.enter_context(override_settings(CYA_DATABASE_ROLE="runtime"))
            stack.enter_context(mock.patch.object(context, "_test_shared_credentials", False))
            if os.geteuid() == 0:
                stack.enter_context(mock.patch.object(context, "runtime_credentials", credentials))
            for alias, wrapper in privileged.items():
                config = copy.deepcopy(wrapper.settings_dict)
                config.update(USER=login, PASSWORD=password)
                connections[alias] = wrapper.__class__(config, alias=alias)
                stack.callback(self.restore_connection, alias, wrapper)
                stack.enter_context(
                    mock.patch.object(
                        wrapper, "cursor", side_effect=AssertionError("privileged connection used")
                    )
                )
            yield

    def restore_connection(self, alias, wrapper):
        connections[alias].close()
        connections[alias] = wrapper

    def test_the_agency_is_served_and_checked_through_its_runtime_logins_only(self):
        """Request path, live-update callback and for_agencies, with no privileged connection:
        served when current, refused when behind or in maintenance (TEN-11)."""
        from cya.live_updates.auth import _agency_work

        self.provision()
        self.addCleanup(schema.forget)
        grants = [row[0] for row in self.sql("SHOW GRANTS FOR %s@%s", [self.user, HOST])]
        self.assertFalse([line for line in grants if "django_migrations" in line])
        login, password = self.routing_login()
        selection = Selection(self.agency_id, self.name, routed=True)
        seen = []

        def view(request):
            organization = Organization.objects.get()
            with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
                cursor.execute("SELECT CURRENT_USER()")
                seen.append((organization.pk, cursor.fetchone()[0].rpartition("@")[0]))
            return HttpResponse("ok")

        def exercise():
            schema.forget()
            request = RequestFactory().get("/")
            request.session = {SESSION_AGENCY_KEY: self.agency_id}
            with self.runtime_only(login, password):
                status = AgencyMiddleware(view)(request).status_code
                with _agency_work(selection) as open_:
                    socket = open_ and Organization.objects.get().pk == self.agency_id
                try:
                    call_command(
                        "for_agencies",
                        "--agency",
                        self.agency_id,
                        "--",
                        "verify_audit_runtime",
                        stdout=io.StringIO(),
                        stderr=io.StringIO(),
                    )
                    job = None
                except CommandError as error:
                    job = str(error)
            return status, socket, job

        self.assertEqual(exercise(), (200, True, None))
        self.assertEqual(seen, [(self.agency_id, self.user)])

        # Behind: the record lacks a migration this code has.
        recorded = Agency.objects.get(pk=self.agency_id).applied_migrations
        Agency.objects.filter(pk=self.agency_id).update(applied_migrations=recorded[:-1])
        status, socket, job = exercise()
        self.assertEqual((status, socket), (503, False))
        self.assertIn("SchemaBehind", job)

        # No record at all (an agency migrated before #392).
        Agency.objects.filter(pk=self.agency_id).update(applied_migrations=None)
        status, socket, job = exercise()
        self.assertEqual((status, socket), (503, False))
        self.assertIn("SchemaBehind", job)

        # Lowering the fence as the schema owner records the database again; then maintenance.
        schema.set_maintenance(self.agency_id, True)
        schema.set_maintenance(self.agency_id, False)
        self.assertEqual(exercise(), (200, True, None))
        schema.set_maintenance(self.agency_id, True)
        status, socket, job = exercise()
        self.assertEqual((status, socket), (503, False))
        self.assertIn("SchemaBehind", job)
        self.assertEqual(len(seen), 2)

    # TEN-10: the sibling-database negative control.

    def test_the_runtime_account_cannot_reach_a_sibling_the_unescaped_name_would_match(self):
        self.assertIn("_", self.physical, "the control needs a name with a wildcard character")
        sibling = self.physical.replace("_", "x", 1)
        self.sql(f"CREATE DATABASE `{sibling}`")
        self.addCleanup(self.sql, f"DROP DATABASE IF EXISTS `{sibling}`")
        self.sql(f"CREATE TABLE `{sibling}`.`probe` (id INT)")
        the_plan = self.provision()
        password = self.password()
        account = f"'{self.user}'@'{HOST}'"

        def visible():
            wrapper = self.runtime_cursor_settings(password)
            try:
                with wrapper.cursor() as cursor:
                    cursor.execute("SHOW DATABASES")
                    return {row[0] for row in cursor.fetchall()}
            finally:
                wrapper.close()

        self.assertNotIn(sibling, visible())
        wrapper = self.runtime_cursor_settings(password)
        try:
            with self.assertRaises(DatabaseError) as caught, wrapper.cursor() as cursor:
                cursor.execute(f"SELECT * FROM `{sibling}`.`probe`")
            self.assertIn(caught.exception.args[0], (1044, 1142))
        finally:
            wrapper.close()
        # The control is real: an unescaped database-level grant does reach the sibling, and
        # the provisioning check refuses it. The escaped grant does not.
        self.sql(f"GRANT SELECT ON `{self.physical}`.* TO {account}")
        try:
            self.assertIn(sibling, visible())
            with self.assertRaises(provisioning.RuntimeReachesOtherDatabase):
                provisioning.check_effective_access(the_plan, password, set())
        finally:
            self.sql(f"REVOKE SELECT ON `{self.physical}`.* FROM {account}")
        escaped = provisioning.grant_database(self.physical)
        self.sql(f"GRANT SELECT ON `{escaped}`.* TO {account}")
        try:
            self.assertNotIn(sibling, visible())
        finally:
            self.sql(f"REVOKE SELECT ON `{escaped}`.* FROM {account}")

    # Any privilege outside the agency database refuses the provisioning and removes it all.

    def test_extra_privileges_refuse_and_leave_nothing(self):
        routing = connections["routing"].settings_dict["NAME"]
        prefix = provisioning.grant_database(self.physical[:-1])
        role = "cya_test_role_" + uuid.uuid4().hex[:12]
        self.addCleanup(self.sql, f"DROP ROLE IF EXISTS `{role}`")
        cases = {
            "another database": ([f"GRANT SELECT ON `{routing}`.* TO {{account}}"], []),
            "a wildcard database grant": ([f"GRANT SELECT ON `{prefix}%`.* TO {{account}}"], []),
            "a global grant": (["GRANT SELECT ON *.* TO {account}"], []),
            "a role": (
                [
                    f"CREATE ROLE `{role}`",
                    f"GRANT SELECT ON `{routing}`.* TO `{role}`",
                    f"GRANT `{role}` TO {{account}}",
                ],
                [f"DROP ROLE IF EXISTS `{role}`"],
            ),
            "the PUBLIC role": (
                [f"GRANT SELECT ON `{routing}`.* TO PUBLIC"],
                [f"REVOKE SELECT ON `{routing}`.* FROM PUBLIC"],
            ),
        }
        real_grants = provisioning.grant_runtime_privileges
        for label, (extra, undo) in cases.items():
            with self.subTest(label):

                def with_extra(the_plan, host, extra=extra):
                    present = real_grants(the_plan, host)
                    account = f"'{the_plan.runtime_user}'@'{host}'"
                    for statement in extra:
                        self.sql(statement.format(account=account))
                    return present

                try:
                    with (
                        mock.patch.object(provisioning, "grant_runtime_privileges", with_extra),
                        self.assertRaises(provisioning.ProvisioningFailed) as caught,
                    ):
                        self.provision()
                finally:
                    for statement in undo:
                        self.sql(statement)
                self.assertIsInstance(
                    caught.exception.cause, provisioning.RuntimeReachesOtherDatabase
                )
                self.assertIn("check", caught.exception.step)
                self.assertEqual(caught.exception.leftovers, [])
                self.assert_nothing_left()

    # A failure at any step leaves nothing.

    def test_a_failure_at_each_step_leaves_nothing(self):
        steps = [
            "create_database",
            "migrate_database",
            "write_organization",
            "create_runtime_account",
            "grant_runtime_privileges",
            "check_declared_grants",
            "check_effective_access",
            "write_credentials",
            "register_agency",
        ]
        # Problems are collected as plain text and asserted once, so a failure names its step and
        # why the undo failed, and the parallel runner can always report it (issue #489).
        problems = []
        for step in steps:
            original = getattr(provisioning, step)
            # The routing entry commits in its own transaction as the last step, so its failure
            # is injected before it; every other step fails after doing its work.
            before = step == "register_agency"

            def failing(*args, original=original, before=before, **kwargs):
                if not before:
                    original(*args, **kwargs)
                raise RuntimeError("injected")

            with mock.patch.object(provisioning, step, failing):
                try:
                    self.provision()
                except provisioning.ProvisioningFailed as error:
                    caught = error
                else:
                    problems.append(f"{step}: provisioning did not fail")
                    continue
            if not isinstance(caught.cause, RuntimeError):
                problems.append(f"{step}: failed with {type(caught.cause).__name__}")
            if caught.leftovers or caught.undo_errors:
                problems.append(f"{step}: undo left {caught.leftovers}: {caught.undo_errors}")
            left = self.leftovers()
            if left:
                problems.append(f"{step}: still present afterwards: {left}")
                self.remove_leftovers()
        self.assertEqual(problems, [])

    def test_the_undo_does_not_depend_on_the_shared_routing_connection(self):
        """A failed step that leaves the routing connection dead still gets its cleanup."""

        def breaking(the_plan, *args, **kwargs):
            # Close the socket under Django, as a dropped connection would.
            connections[ROUTING_ALIAS].connection.close()
            raise RuntimeError("injected")

        try:
            with (
                mock.patch.object(provisioning, "write_organization", breaking),
                self.assertRaises(provisioning.ProvisioningFailed) as caught,
            ):
                self.provision()
        finally:
            # Its socket is already gone, so closing it reports an error; Django forgets the
            # connection either way, and the next query opens a new one.
            with contextlib.suppress(DatabaseError):
                connections[ROUTING_ALIAS].close()
        self.assertEqual(caught.exception.leftovers, [])
        self.assertEqual(caught.exception.undo_errors, [])
        self.assert_nothing_left()

    def test_an_existing_database_is_never_adopted_or_dropped(self):
        self.sql(f"CREATE DATABASE `{self.physical}`")
        with self.assertRaises(provisioning.ProvisioningFailed) as caught:
            self.provision()
        self.assertEqual(caught.exception.step, "create database")
        self.assertTrue(self.database_exists(self.physical))
        self.assertFalse(self.account_exists())
        self.assertFalse(Agency.objects.filter(pk=self.agency_id).exists())

    def test_an_existing_runtime_account_is_never_adopted_or_dropped(self):
        self.sql("CREATE USER %s@%s IDENTIFIED BY %s", [self.user, HOST, uuid.uuid4().hex])
        with self.assertRaises(provisioning.ProvisioningFailed) as caught:
            self.provision()
        self.assertEqual(caught.exception.step, "runtime account")
        self.assertTrue(self.account_exists())
        self.assertFalse(self.database_exists(self.physical))
        self.assertFalse(Agency.objects.filter(pk=self.agency_id).exists())

    # The service user must be able to read the credentials file back.

    def test_a_file_that_does_not_read_back_refuses_and_leaves_nothing(self):
        # The application's reader sees a different password from the one provisioning wrote.
        # (As root it runs in a forked child, which inherits this patch.)
        real_reader = context.runtime_credentials

        def wrong_password(name):
            user, password = real_reader(name)
            return user, password + "x"

        with (
            mock.patch.object(context, "runtime_credentials", wrong_password),
            self.assertRaises(provisioning.ProvisioningFailed) as caught,
        ):
            self.provision()
        self.assertEqual(caught.exception.step, "credentials file")
        self.assertIsInstance(caught.exception.cause, provisioning.ProvisioningRefused)
        self.assertEqual(caught.exception.leftovers, [])
        self.assert_nothing_left()

    @skipUnless(os.geteuid() == 0, "needs root to write a file for another service user")
    def test_root_proves_the_service_user_can_read_the_credentials(self):
        # The file is right (nobody's, 0600), but nobody cannot traverse a 0700 root directory,
        # so the application would be refused at runtime. Provisioning must refuse now instead.
        os.chmod(self.directory, 0o700)
        with self.assertRaises(provisioning.ProvisioningFailed) as caught:
            self.provision()
        self.assertEqual(caught.exception.step, "credentials file")
        self.assertIsInstance(caught.exception.cause, provisioning.ProvisioningRefused)
        self.assertEqual(caught.exception.leftovers, [])
        self.assert_nothing_left()
        # Once the "nobody" user can traverse the directory, the same run succeeds; the check
        # accepts the right password and refuses a wrong one.
        os.chmod(self.directory, 0o711)
        the_plan = self.provision()
        self.assertTrue(provisioning._reads_back(the_plan, self.password()))
        self.assertFalse(provisioning._reads_back(the_plan, self.password() + "x"))
        self.assertEqual(os.lstat(the_plan.credentials_path).st_uid, the_plan.owner_uid)

    # The launch gate (#372).

    def existing_agency(self, *, synthetic=False, state=Agency.ACTIVE):
        agency_id = uuid.uuid4()
        prefix = SYNTHETIC_NAME_PREFIX + " " if synthetic else ""
        return Agency.objects.create(
            id=str(agency_id),
            name=prefix + "Existing",
            state=state,
            database_name=names.database_name(agency_id),
            synthetic=synthetic,
        )

    def test_the_gate_has_passed(self):
        # The owner confirmed on 2026-12-10 that a second agency may be enabled (#372).
        self.assertIs(launch_gate.MULTI_AGENCY_GATE_PASSED, True)

    def test_a_second_production_agency_is_refused_while_the_gate_is_closed(self):
        self.existing_agency(state=Agency.SUSPENDED)
        with mock.patch.object(launch_gate, "MULTI_AGENCY_GATE_PASSED", False):
            with self.assertRaisesRegex(provisioning.ProvisioningRefused, "#372"):
                self.provision()
        self.assert_nothing_left()

    def test_synthetic_and_closed_agencies_do_not_count(self):
        self.existing_agency(synthetic=True)
        self.existing_agency(state=Agency.CLOSED)
        with mock.patch.object(launch_gate, "MULTI_AGENCY_GATE_PASSED", False):
            self.provision()
        self.assertTrue(Agency.objects.filter(pk=self.agency_id, synthetic=False).exists())

    def test_a_synthetic_agency_is_allowed_beside_a_production_one(self):
        self.existing_agency()
        with mock.patch.object(launch_gate, "MULTI_AGENCY_GATE_PASSED", False):
            self.provision(name=SYNTHETIC_NAME_PREFIX + " (copy)", synthetic=True)
        self.assertTrue(Agency.objects.get(pk=self.agency_id).synthetic)

    def test_an_open_gate_allows_a_second_production_agency(self):
        self.existing_agency()
        self.provision()
        self.assertTrue(Agency.objects.filter(pk=self.agency_id).exists())

    # The command.

    def test_dry_run_writes_nothing(self):
        out = io.StringIO()
        before = set(row[0] for row in self.sql("SHOW DATABASES"))
        service_user, _readable = self.owner()
        options = {"service_user": service_user} if service_user else {}
        call_command(
            "provision_agency",
            name="Example Agency",
            time_zone="UTC",
            runtime_host=HOST,
            admin_email="admin@agency.example",
            modules=["vehicle_checks"],
            dry_run=True,
            stdout=out,
            **options,
        )
        self.assertIn("Dry run", out.getvalue())
        self.assertEqual(set(row[0] for row in self.sql("SHOW DATABASES")), before)
        self.assertFalse(Agency.objects.exists())
        self.assertEqual(os.listdir(self.directory), [])

    def test_the_command_reports_a_refusal_without_details(self):
        self.existing_agency()
        service_user, _readable = self.owner()
        options = {"service_user": service_user} if service_user else {}
        closed = mock.patch.object(launch_gate, "MULTI_AGENCY_GATE_PASSED", False)
        with closed, self.assertRaisesRegex(CommandError, "Refused: .*#372.*Nothing was created"):
            call_command(
                "provision_agency",
                name="Example Agency",
                time_zone="UTC",
                runtime_host=HOST,
                admin_email="admin@agency.example",
                modules=["vehicle_checks"],
                stdout=io.StringIO(),
                **options,
            )
