"""The routing database in the runtime role (SPEC 9.0.0 §17.9, §17.7 item 1; issue #371).

The application's routing login holds SELECT on routing_agency and nothing else. The database
tests create disposable accounts and grants, so they need a disposable DBA principal: CI opts in
with CYA_DB_SECURITY_TESTS=1, as for cya.tests.test_audit_runtime_db.
"""

import copy
import io
import os
import secrets
import uuid
from contextlib import contextmanager
from unittest import skipUnless

from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, OperationalError, connections
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings

from cya.core.runtime_grants import is_routing_database, routing_grant_statements
from cya.routing import names, schema
from cya.routing.context import ROUTING_ALIAS, no_agency
from cya.routing.middleware import SESSION_AGENCY_KEY, AgencyMiddleware
from cya.routing.models import Agency
from tools.audit_grants import quote_sql_string
from tools.audit_runtime_verify import check_runtime_connection

HOST = "%"


class RoutingGrantStatementTests(SimpleTestCase):
    databases = {"default", "routing"}

    def test_the_routing_login_gets_select_on_routing_agency_only(self):
        self.assertEqual(
            routing_grant_statements(database="cya_routing", user="cya_web", host="localhost"),
            ["GRANT SELECT ON `cya_routing`.`routing_agency` TO 'cya_web'@'localhost'"],
        )

    def test_only_the_routing_alias_database_is_the_routing_database(self):
        self.assertTrue(is_routing_database(connections[ROUTING_ALIAS].settings_dict["NAME"]))
        self.assertFalse(is_routing_database(connections[DEFAULT_DB_ALIAS].settings_dict["NAME"]))
        self.assertFalse(is_routing_database(""))
        self.assertFalse(is_routing_database(None))


@skipUnless(os.environ.get("CYA_DB_SECURITY_TESTS") == "1", "requires disposable DBA principal")
class RoutingRuntimeLoginTests(TransactionTestCase):
    databases = {"default", "routing"}

    def setUp(self):
        self.owner = connections[ROUTING_ALIAS]
        self.database = self.owner.settings_dict["NAME"]
        self.agency_database = connections[DEFAULT_DB_ALIAS].settings_dict["NAME"]
        self.username = "cya_test_" + uuid.uuid4().hex[:16]
        self.password = secrets.token_hex(24)
        self.account = quote_sql_string(self.username) + "@" + quote_sql_string(HOST)
        self.sql("CREATE USER %s@%s IDENTIFIED BY %s", [self.username, HOST, self.password])
        self.addCleanup(self.sql, f"DROP USER IF EXISTS {self.account}")
        self.agency_id = str(uuid.uuid4())
        Agency.objects.create(
            id=self.agency_id,
            name="Routing runtime synthetic",
            database_name=names.database_name(self.agency_id),
        )
        self.addCleanup(Agency.objects.filter(pk=self.agency_id).delete)
        self.addCleanup(schema.forget)

    def sql(self, statement, params=None):
        with self.owner.cursor() as cursor:
            cursor.execute(statement, params)
            return cursor.fetchall() if cursor.description else None

    def grant(self, statement):
        self.sql(statement.format(db=self.database, account=self.account))

    def grants(self):
        return sorted(row[0] for row in self.sql("SHOW GRANTS FOR %s@%s", [self.username, HOST]))

    def wrapper(self, alias=ROUTING_ALIAS):
        """A new routing connection as the disposable login (not yet connected)."""
        config = copy.deepcopy(self.owner.settings_dict)
        config.update(USER=self.username, PASSWORD=self.password)
        wrapper = self.owner.__class__(config, alias=alias)
        self.addCleanup(wrapper.close)
        return wrapper

    @contextmanager
    def routing_as_runtime(self):
        """The "routing" alias connects as the disposable login, in the runtime role."""
        wrapper = self.wrapper()
        connections[ROUTING_ALIAS] = wrapper
        try:
            with override_settings(CYA_DATABASE_ROLE="runtime"):
                yield wrapper
        finally:
            wrapper.close()
            connections[ROUTING_ALIAS] = self.owner

    def assert_refused(self):
        wrapper = self.wrapper()
        with override_settings(CYA_DATABASE_ROLE="runtime"):
            with self.assertRaisesRegex(ImproperlyConfigured, "runtime privileges are unsafe"):
                wrapper.ensure_connection()
        # verify_session_settings closed it, so nothing unchecked is reused.
        self.assertIsNone(wrapper.connection)

    # The accepted login.

    def test_the_installed_grant_passes_the_runtime_check_on_connect(self):
        call_command(
            "audit_runtime_grants", "--routing", user=self.username, host=HOST, stdout=io.StringIO()
        )
        granted = [line for line in self.grants() if not line.startswith("GRANT USAGE ON *.* ")]
        self.assertEqual(
            granted,
            [f"GRANT SELECT ON `{self.database}`.`routing_agency` TO `{self.username}`@`{HOST}`"],
        )
        with self.routing_as_runtime() as wrapper:
            wrapper.ensure_connection()  # runs verify_session_settings in the runtime role
            with wrapper.cursor() as cursor:
                cursor.execute("SELECT CURRENT_USER()")
                self.assertEqual(cursor.fetchone()[0].rpartition("@")[0], self.username)
            # With no agency selected, "default" is the routing database too, and the read-only
            # verify_audit_runtime command applies the routing rules to it.
            previous = connections[DEFAULT_DB_ALIAS]
            connections[DEFAULT_DB_ALIAS] = self.wrapper(alias=DEFAULT_DB_ALIAS)
            try:
                call_command("verify_audit_runtime", stdout=io.StringIO())
            finally:
                connections[DEFAULT_DB_ALIAS].close()
                connections[DEFAULT_DB_ALIAS] = previous

    def test_the_request_lease_needs_only_select(self):
        self.grant("GRANT SELECT ON `{db}`.`routing_agency` TO {account}")
        with self.routing_as_runtime():
            with schema.request_lease(self.agency_id) as live:
                self.assertEqual(live, (False, 0))
            self.assertEqual(schema.fence_of(self.agency_id), (False, 0))

    def test_the_middleware_serves_a_request_through_the_routing_login(self):
        """The #371 blocker: every request failed before the middleware could read the agency."""
        self.grant("GRANT SELECT ON `{db}`.`routing_agency` TO {account}")
        # The agency's own database and login are provisioning's tests; here the schema check of
        # the agency database is already cached, so the request touches only the routing database.
        schema._current.add((self.agency_id, 0))
        seen = []

        def view(request):
            seen.append(request.cya_agency_id)
            return HttpResponse("ok")

        request = RequestFactory().get("/")
        request.session = {SESSION_AGENCY_KEY: self.agency_id}
        with self.routing_as_runtime() as wrapper, no_agency():
            response = AgencyMiddleware(view)(request)
            self.assertIsNotNone(wrapper.connection, "the routing login was not used")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen, [self.agency_id])

    # Refused logins: each fails when it connects, in the runtime role.

    def test_the_agency_rules_alone_would_refuse_the_routing_login(self):
        self.grant("GRANT SELECT ON `{db}`.`routing_agency` TO {account}")
        wrapper = self.wrapper()
        with override_settings(CYA_DATABASE_ROLE="schema_owner"), wrapper.cursor() as cursor:
            with self.assertRaisesRegex(ValueError, "unclassified runtime table privilege"):
                check_runtime_connection(database=self.database, cursor=cursor)
            check_runtime_connection(database=self.database, cursor=cursor, routing=True)

    def test_a_login_without_the_routing_grant_is_refused(self):
        # MariaDB refuses the connection itself (1044: no privilege on the database it names);
        # the verifier's own "missing" refusal is covered offline (tests/test_audit_runtime_verify).
        wrapper = self.wrapper()
        with override_settings(CYA_DATABASE_ROLE="runtime"):
            with self.assertRaises(OperationalError) as caught:
                wrapper.ensure_connection()
        self.assertEqual(caught.exception.args[0], 1044)
        self.assertIsNone(wrapper.connection)

    def test_extra_routing_privileges_are_refused(self):
        extras = [
            "GRANT SELECT, UPDATE ON `{db}`.`routing_agency` TO {account}",
            "GRANT SELECT ON `{db}`.`django_migrations` TO {account}",
            "GRANT SELECT ON `{db}`.* TO {account}",
            "GRANT SELECT ON `{db}`.`routing_agency` TO {account} WITH GRANT OPTION",
        ]
        for extra in extras:
            with self.subTest(extra=extra):
                self.sql(f"REVOKE ALL PRIVILEGES, GRANT OPTION FROM {self.account}")
                self.grant("GRANT SELECT ON `{db}`.`routing_agency` TO {account}")
                self.grant(extra)
                self.assert_refused()

    def test_a_grant_on_an_agency_database_is_refused(self):
        self.grant("GRANT SELECT ON `{db}`.`routing_agency` TO {account}")
        self.sql(f"GRANT SELECT ON `{self.agency_database}`.`organization` TO {self.account}")
        self.assert_refused()

    def test_a_role_is_refused(self):
        role = "cya_test_role_" + uuid.uuid4().hex[:12]
        self.sql(f"CREATE ROLE {quote_sql_string(role)}")
        self.addCleanup(self.sql, f"DROP ROLE IF EXISTS {quote_sql_string(role)}")
        self.grant("GRANT SELECT ON `{db}`.`routing_agency` TO {account}")
        self.sql(f"GRANT {quote_sql_string(role)} TO {self.account}")
        self.assert_refused()

    # Installing the grant.

    def test_dry_run_prints_the_grant_and_changes_nothing(self):
        before = self.grants()
        out = io.StringIO()
        call_command(
            "audit_runtime_grants",
            "--routing",
            "--dry-run",
            user=self.username,
            host=HOST,
            stdout=out,
        )
        self.assertIn(f"GRANT SELECT ON `{self.database}`.`routing_agency`", out.getvalue())
        self.assertEqual(self.grants(), before)

    def test_installing_twice_changes_nothing_more(self):
        for _ in range(2):
            call_command(
                "audit_runtime_grants",
                "--routing",
                user=self.username,
                host=HOST,
                stdout=io.StringIO(),
            )
        self.assertEqual(len(self.grants()), 2)

    def test_installing_refuses_an_account_with_other_powers_and_grants_nothing(self):
        self.sql(f"GRANT SELECT ON `{self.agency_database}`.`organization` TO {self.account}")
        before = self.grants()
        with self.assertRaises(CommandError):
            call_command(
                "audit_runtime_grants",
                "--routing",
                user=self.username,
                host=HOST,
                stdout=io.StringIO(),
            )
        self.assertEqual(self.grants(), before)

    def test_installing_refuses_a_missing_account(self):
        with self.assertRaises(CommandError):
            call_command(
                "audit_runtime_grants",
                "--routing",
                user="cya_test_missing_" + uuid.uuid4().hex[:8],
                host=HOST,
                stdout=io.StringIO(),
            )

    def test_without_an_agency_or_routing_the_command_refuses(self):
        with no_agency(), self.assertRaisesRegex(CommandError, "No agency is selected"):
            call_command(
                "audit_runtime_grants",
                user=self.username,
                host=HOST,
                dry_run=True,
                stdout=io.StringIO(),
            )
