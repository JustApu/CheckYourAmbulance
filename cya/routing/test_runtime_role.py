"""The routing database in the runtime role (SPEC 9.0.0 §17.9, §17.7 item 1; issue #371).

The application's routing login holds SELECT on routing_agency and UPDATE on its state column
(offboarding, SPEC 14.0.0 TEN-14; issue #335), and SELECT and INSERT on the
append-only routing audit tables (routing_audit_event, routing_audit_outbox and
routing_audit_delivery; issue #368), plus SELECT, INSERT and UPDATE on system-administrator
entries through the audited TEN-8 lifecycle services. The database
tests create disposable accounts and grants, so they need a disposable DBA principal: CI opts in
with CYA_DB_SECURITY_TESTS=1, as for cya.tests.test_audit_runtime_db.
"""

import copy
import io
import os
import secrets
import uuid
from contextlib import contextmanager
from unittest import mock, skipUnless

from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, OperationalError, connections, transaction
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings

from cya.core.runtime_grants import (
    check_runtime_privileges,
    grant_statements,
    routing_grant_statements,
)
from cya.routing import context, names, schema
from cya.routing.context import (
    AGENCY,
    ROUTING,
    ROUTING_ALIAS,
    UnidentifiedDatabase,
    database_kind,
    no_agency,
    use_agency,
)
from cya.routing.middleware import SESSION_AGENCY_KEY, AgencyMiddleware
from cya.routing.models import Agency
from tools.audit_grants import quote_sql_string
from tools.audit_runtime_verify import ROUTING_RUNTIME_PRIVILEGES, check_runtime_connection

HOST = "%"


class RoutingGrantStatementTests(SimpleTestCase):
    databases = {"default", "routing"}

    def test_the_routing_login_gets_only_its_listed_privileges(self):
        self.assertEqual(
            routing_grant_statements(database="cya_routing", user="cya_web", host="localhost"),
            [
                "GRANT SELECT ON `cya_routing`.`routing_agency` TO 'cya_web'@'localhost'",
                "GRANT DELETE, INSERT, SELECT, UPDATE ON `cya_routing`.`routing_agency_domain` "
                "TO 'cya_web'@'localhost'",
                "GRANT SELECT ON `cya_routing`.`routing_agency_drop` TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_agency_module_change` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_agency_offboarding` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_agency_offboarding_end` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_audit_delivery` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_audit_event` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_audit_outbox` "
                "TO 'cya_web'@'localhost'",
                "GRANT SELECT ON `cya_routing`.`routing_audit_undeliverable` "
                "TO 'cya_web'@'localhost'",
                "GRANT SELECT, UPDATE ON `cya_routing`.`routing_contact_retention` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT, UPDATE ON `cya_routing`.`routing_contact_ticket` "
                "TO 'cya_web'@'localhost'",
                "GRANT DELETE, INSERT, SELECT ON `cya_routing`.`routing_contact_ticket_entry` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_photo_purge` "
                "TO 'cya_web'@'localhost'",
                "GRANT SELECT ON `cya_routing`.`routing_photo_purge_archive_deletion` "
                "TO 'cya_web'@'localhost'",
                "GRANT SELECT ON `cya_routing`.`routing_provisioning_approval` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT, UPDATE ON `cya_routing`.`routing_provisioning_request` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT, UPDATE ON `cya_routing`"
                ".`routing_server_relay` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT, UPDATE ON `cya_routing`.`routing_system_administrator` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_troubleshoot_access` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_troubleshoot_end` "
                "TO 'cya_web'@'localhost'",
                "GRANT INSERT, SELECT ON `cya_routing`.`routing_troubleshoot_request` "
                "TO 'cya_web'@'localhost'",
            ],
        )

    def test_an_agency_runtime_account_cannot_be_granted_as_the_routing_login(self):
        with self.assertRaises(ValueError):
            routing_grant_statements(database="cya_routing", user=AGENCY_LOGIN, host="localhost")

    def test_a_malformed_database_name_is_refused(self):
        """Codex review 4779426187: the configured name never reaches SQL unvalidated."""
        for database in MALFORMED_NAMES:
            with self.subTest(database=database), self.assertRaises(ValueError):
                routing_grant_statements(database=database, user="cya_web", host="localhost")

    def test_the_agency_helper_refuses_a_malformed_database_name_before_reading(self):
        cursor = mock.Mock()
        for database in MALFORMED_NAMES:
            with self.subTest(database=database), self.assertRaises(ValueError):
                grant_statements(cursor, database=database, user="cya_web", host="localhost")
        cursor.execute.assert_not_called()


MALFORMED_NAMES = (
    "cya`routing",
    "cya_routing`.`x` TO 'a'@'%' -- ",
    "cya-routing",
    "cya routing",
    "1cya",
    "",
    None,
)

AGENCY_LOGIN = "cyar" + "0123456789abcdef" * 2
AGENCY_DB = "cyaa" + "0123456789abcdef" * 2
AGENCY_ID = "01234567-89ab-cdef-0123-456789abcdef"  # its TEN-4 name is AGENCY_DB


class DatabaseKindTests(SimpleTestCase):
    """The one routing-or-agency decision (cya.routing.context.database_kind), per alias."""

    @contextmanager
    def mapping(self, *, routing, default, test_runner, configured="cya_routing"):
        with (
            mock.patch.dict(connections.settings[ROUTING_ALIAS], {"NAME": routing}),
            mock.patch.dict(connections.settings[DEFAULT_DB_ALIAS], {"NAME": default}),
            mock.patch.object(
                context, "_test_physical_name", context._test_physical_name if test_runner else None
            ),
            override_settings(CYA_ROUTING_DB_NAME=configured),
        ):
            yield

    def assert_kinds(self, cases):
        for (alias, name), expected in cases.items():
            with self.subTest(alias=alias, name=name):
                if expected is None:
                    with self.assertRaises(UnidentifiedDatabase):
                        database_kind(alias, name)
                else:
                    self.assertEqual(database_kind(alias, name), expected)

    def test_deployment_mapping(self):
        with self.mapping(routing="cya_routing", default="cya_routing", test_runner=False):
            self.assert_kinds(
                {
                    (ROUTING_ALIAS, "cya_routing"): ROUTING,
                    # "default" with no agency selected, and after use_agency switched it.
                    (DEFAULT_DB_ALIAS, "cya_routing"): ROUTING,
                    (DEFAULT_DB_ALIAS, AGENCY_DB): AGENCY,
                    # Wrong alias/database combinations and unknown names fail closed.
                    (ROUTING_ALIAS, AGENCY_DB): None,
                    (ROUTING_ALIAS, "cya"): None,
                    (DEFAULT_DB_ALIAS, "cya"): None,
                    (DEFAULT_DB_ALIAS, "cya_routing_1"): None,
                    (DEFAULT_DB_ALIAS, AGENCY_DB.upper()): None,
                    (DEFAULT_DB_ALIAS, f"test_cya_{AGENCY_DB}"): None,
                    (DEFAULT_DB_ALIAS, ""): None,
                    (DEFAULT_DB_ALIAS, None): None,
                    ("other", "cya_routing"): None,
                    ("other", AGENCY_DB): None,
                    ("other", "mysql"): None,
                }
            )

    def test_a_routing_alias_that_is_not_the_configured_routing_database_fails_closed(self):
        with self.mapping(routing="cya_other", default="cya_other", test_runner=False):
            self.assert_kinds(
                {(ROUTING_ALIAS, "cya_other"): None, (DEFAULT_DB_ALIAS, AGENCY_DB): None}
            )
        with self.mapping(
            routing=AGENCY_DB, default=AGENCY_DB, test_runner=False, configured=AGENCY_DB
        ):
            self.assert_kinds({(ROUTING_ALIAS, AGENCY_DB): None})

    def test_explicit_test_names(self):
        with self.mapping(routing="test_cya_x_routing", default="test_cya_x", test_runner=True):
            self.assert_kinds(
                {
                    (ROUTING_ALIAS, "test_cya_x_routing"): ROUTING,
                    (DEFAULT_DB_ALIAS, "test_cya_x_routing"): ROUTING,
                    (DEFAULT_DB_ALIAS, "test_cya_x"): AGENCY,
                    (DEFAULT_DB_ALIAS, f"test_cya_x_{AGENCY_DB}"): AGENCY,
                    (ROUTING_ALIAS, "test_cya_x"): None,
                    (DEFAULT_DB_ALIAS, "cya_routing"): None,
                    (DEFAULT_DB_ALIAS, AGENCY_DB): None,
                    (DEFAULT_DB_ALIAS, "test_cya_x_other"): None,
                }
            )

    def test_parallel_worker_clones(self):
        with self.mapping(routing="test_cya_x_routing_3", default="test_cya_x_3", test_runner=True):
            self.assert_kinds(
                {
                    (ROUTING_ALIAS, "test_cya_x_routing_3"): ROUTING,
                    (DEFAULT_DB_ALIAS, "test_cya_x_routing_3"): ROUTING,
                    (DEFAULT_DB_ALIAS, "test_cya_x_3"): AGENCY,
                    (DEFAULT_DB_ALIAS, f"test_cya_x_3_{AGENCY_DB}"): AGENCY,
                    # Another worker's clones, or the unsuffixed originals, are not this worker's.
                    (ROUTING_ALIAS, "test_cya_x_routing"): None,
                    (DEFAULT_DB_ALIAS, "test_cya_x_routing_2"): None,
                    (DEFAULT_DB_ALIAS, "test_cya_x_2"): None,
                    (DEFAULT_DB_ALIAS, "test_cya_x"): None,
                }
            )

    def test_default_follows_use_agency_and_is_restored(self):
        def kind():
            return database_kind(
                DEFAULT_DB_ALIAS, connections[DEFAULT_DB_ALIAS].settings_dict["NAME"]
            )

        self.assertEqual(kind(), AGENCY)  # the test runner's agency
        with no_agency():
            self.assertEqual(kind(), ROUTING)
            with use_agency(AGENCY_ID):
                self.assertEqual(kind(), AGENCY)
            self.assertEqual(kind(), ROUTING)
        self.assertEqual(kind(), AGENCY)

    def test_the_live_runner_mapping(self):
        routing = connections.settings[ROUTING_ALIAS]["NAME"]
        default = connections.settings[DEFAULT_DB_ALIAS]["NAME"]
        self.assert_kinds(
            {
                (ROUTING_ALIAS, routing): ROUTING,
                (DEFAULT_DB_ALIAS, routing): ROUTING,
                (DEFAULT_DB_ALIAS, default): AGENCY,
                (DEFAULT_DB_ALIAS, context.physical_name(AGENCY_DB)): AGENCY,
                (ROUTING_ALIAS, default): None,
            }
        )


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

    def grant_routing(self):
        """Every privilege the routing login must hold (ROUTING_RUNTIME_PRIVILEGES)."""
        self.grant("GRANT SELECT ON `{db}`.`routing_agency` TO {account}")
        for table in (
            "routing_audit_event",
            "routing_audit_outbox",
            "routing_audit_delivery",
            "routing_troubleshoot_access",
            "routing_troubleshoot_end",
            "routing_troubleshoot_request",
            "routing_agency_offboarding",
            "routing_agency_offboarding_end",
        ):
            self.grant(f"GRANT SELECT, INSERT ON `{{db}}`.`{table}` TO {{account}}")
        self.grant(
            "GRANT SELECT, INSERT, UPDATE ON `{db}`.`routing_system_administrator` TO {account}"
        )
        self.grant(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON `{db}`.`routing_agency_domain` TO {account}"
        )
        self.grant("GRANT SELECT, INSERT, UPDATE ON `{db}`.`routing_server_relay` TO {account}")
        self.grant("GRANT SELECT, INSERT, UPDATE ON `{db}`.`routing_contact_ticket` TO {account}")
        self.grant(
            "GRANT SELECT, INSERT, DELETE ON `{db}`.`routing_contact_ticket_entry` TO {account}"
        )
        self.grant("GRANT SELECT, UPDATE ON `{db}`.`routing_contact_retention` TO {account}")
        self.grant(
            "GRANT SELECT, INSERT, UPDATE ON `{db}`.`routing_provisioning_request` TO {account}"
        )
        self.grant("GRANT SELECT, INSERT ON `{db}`.`routing_agency_module_change` TO {account}")
        self.grant("GRANT SELECT, INSERT ON `{db}`.`routing_photo_purge` TO {account}")
        self.grant("GRANT SELECT ON `{db}`.`routing_photo_purge_archive_deletion` TO {account}")
        for table in (
            "routing_agency_drop",
            "routing_audit_undeliverable",
            "routing_provisioning_approval",
        ):
            self.grant(f"GRANT SELECT ON `{{db}}`.`{table}` TO {{account}}")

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
        # SHOW GRANTS order is MariaDB's; the test compares the sorted lines.
        self.assertEqual(
            granted,
            sorted(
                [
                    f"GRANT SELECT ON `{self.database}`.`routing_agency` "
                    f"TO `{self.username}`@`{HOST}`",
                    *(
                        f"GRANT SELECT, INSERT ON `{self.database}`.`{table}` "
                        f"TO `{self.username}`@`{HOST}`"
                        for table in (
                            "routing_agency_offboarding",
                            "routing_agency_offboarding_end",
                            "routing_audit_delivery",
                            "routing_audit_event",
                            "routing_audit_outbox",
                            "routing_troubleshoot_access",
                            "routing_troubleshoot_end",
                            "routing_troubleshoot_request",
                        )
                    ),
                    f"GRANT SELECT, INSERT, DELETE ON `{self.database}`"
                    ".`routing_contact_ticket_entry` "
                    f"TO `{self.username}`@`{HOST}`",
                    *(
                        f"GRANT SELECT ON `{self.database}`.`{table}` TO `{self.username}`@`{HOST}`"
                        for table in ("routing_agency_drop", "routing_audit_undeliverable")
                    ),
                    f"GRANT SELECT, INSERT, UPDATE ON `{self.database}`.`routing_contact_ticket` "
                    f"TO `{self.username}`@`{HOST}`",
                    f"GRANT SELECT, INSERT, UPDATE ON `{self.database}`"
                    ".`routing_server_relay` "
                    f"TO `{self.username}`@`{HOST}`",
                    f"GRANT SELECT, INSERT, UPDATE ON `{self.database}`.`routing_system_administrator` "
                    f"TO `{self.username}`@`{HOST}`",
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON `{self.database}`"
                    ".`routing_agency_domain` "
                    f"TO `{self.username}`@`{HOST}`",
                    f"GRANT SELECT, UPDATE ON `{self.database}`.`routing_contact_retention` "
                    f"TO `{self.username}`@`{HOST}`",
                    f"GRANT SELECT, INSERT, UPDATE ON `{self.database}`"
                    ".`routing_provisioning_request` "
                    f"TO `{self.username}`@`{HOST}`",
                    f"GRANT SELECT ON `{self.database}`.`routing_provisioning_approval` "
                    f"TO `{self.username}`@`{HOST}`",
                    f"GRANT SELECT, INSERT ON `{self.database}`"
                    ".`routing_agency_module_change` "
                    f"TO `{self.username}`@`{HOST}`",
                    f"GRANT SELECT, INSERT ON `{self.database}`.`routing_photo_purge` "
                    f"TO `{self.username}`@`{HOST}`",
                    f"GRANT SELECT ON `{self.database}`.`routing_photo_purge_archive_deletion` "
                    f"TO `{self.username}`@`{HOST}`",
                ]
            ),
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

    def test_runtime_cannot_approve_a_provisioning_request(self):
        # SPEC 15.3.0: the web application's login reads approvals but never records one, so a
        # request it forges (with a forged audit event) still never runs.
        self.grant_routing()
        with self.routing_as_runtime() as wrapper:
            with wrapper.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) FROM routing_provisioning_approval")
                for statement in (
                    "INSERT INTO routing_provisioning_approval "
                    "(id, request_id, operation_id, approved_at) "
                    "VALUES (UUID(), UUID(), UUID(), UTC_TIMESTAMP())",
                    "UPDATE routing_provisioning_approval SET approved_at = UTC_TIMESTAMP()",
                    "DELETE FROM routing_provisioning_approval",
                ):
                    with self.subTest(statement=statement.split()[0]):
                        with self.assertRaises(OperationalError):
                            cursor.execute(statement)

    def test_runtime_cannot_forge_the_provisioning_jobs_transitions(self):
        # Codex, PR #499 review 6255396771: the runtime login can record an operator's FINISH
        # event and UPDATE an approved, running request, but the trigger also needs the job's own
        # record of the change, on which the runtime login holds nothing.
        from django.db import DatabaseError
        from django.utils import timezone

        from cya.routing import provisioning_job, provisioning_requests
        from cya.routing.audit import RoutingActor, record_change
        from cya.routing.models import ProvisioningRequest
        from cya.routing.test_domains import make_admin
        from cya.routing.tests import truncate_routing_audit

        admin = make_admin()
        self.addCleanup(truncate_routing_audit)
        row = provisioning_requests.submit(
            actor_id=str(admin.pk),
            operation_id=str(uuid.uuid4()),
            name="Synthetic test agency forged finish",
            time_zone="America/New_York",
            admin_email="admin@agency.example",
            synthetic=True,
            modules=["vehicle_checks"],
        )
        provisioning_job.approve(row.pk, label="Ops: test")
        provisioning_job.change_state(row.pk, "QUEUED", "RUNNING", runtime_host="localhost")
        self.grant_routing()
        with self.routing_as_runtime() as wrapper:
            operation_id = str(uuid.uuid4())

            def apply():
                ProvisioningRequest.objects.using(ROUTING_ALIAS).filter(pk=row.pk).update(
                    state="DONE", change_operation_id=operation_id, state_changed_at=timezone.now()
                )

            with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
                record_change(
                    operation_id=operation_id,
                    actor=RoutingActor.operator(provisioning_job.JOB_LABEL),
                    action=provisioning_job.FINISH_ACTION,
                    target=("provisioning_request", str(row.pk)),
                    prior=None,
                    new={"state": "DONE"},
                    apply=apply,
                    outcome="DONE",
                )
            with wrapper.cursor() as cursor:
                for statement in (
                    "INSERT INTO routing_provisioning_job_change "
                    "(id, request_id, operation_id, recorded_at) "
                    "VALUES (UUID(), UUID(), UUID(), UTC_TIMESTAMP())",
                    "SELECT COUNT(*) FROM routing_provisioning_job_change",
                ):
                    with self.subTest(statement=statement.split()[0]):
                        with self.assertRaises(OperationalError):
                            cursor.execute(statement)
        self.assertEqual(ProvisioningRequest.objects.get(pk=row.pk).state, "RUNNING")

    def test_runtime_can_change_admin_rows_but_cannot_delete_them(self):
        administrator_id = str(uuid.uuid4())
        email = f"runtime-{uuid.uuid4().hex}@system.example.test"

        def cleanup():
            with self.owner.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM routing_system_administrator WHERE id = %s", [administrator_id]
                )

        self.addCleanup(cleanup)
        self.grant_routing()
        with self.routing_as_runtime() as wrapper:
            with wrapper.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO routing_system_administrator (id, email, active, created_at) "
                    "VALUES (%s, %s, TRUE, UTC_TIMESTAMP())",
                    [administrator_id, email],
                )
                cursor.execute(
                    "UPDATE routing_system_administrator SET active = FALSE, "
                    "deactivated_at = UTC_TIMESTAMP() WHERE id = %s",
                    [administrator_id],
                )
                with self.assertRaises(OperationalError):
                    cursor.execute(
                        "DELETE FROM routing_system_administrator WHERE id = %s",
                        [administrator_id],
                    )

    def test_runtime_cannot_confirm_a_drop(self):
        """Only the schema owner confirms a drop, which a DROPPED end and CLOSED require (TEN-14)."""
        self.grant_routing()
        with self.routing_as_runtime() as wrapper:
            with wrapper.cursor() as cursor:
                with self.assertRaises(OperationalError):
                    cursor.execute(
                        "INSERT INTO routing_agency_drop_confirmed (id, drop_id, confirmed_at) "
                        "VALUES (%s, %s, UTC_TIMESTAMP())",
                        [str(uuid.uuid4()), str(uuid.uuid4())],
                    )

    def test_runtime_cannot_insert_a_module_change_without_its_event(self):
        """No source, MIGRATION included, skips the insert trigger's audit event (Codex,
        PR #544): the runtime INSERT grant cannot fabricate a subscription."""
        self.grant_routing()
        with self.routing_as_runtime() as wrapper:
            with wrapper.cursor() as cursor:
                for source in ("MIGRATION", "PROVISIONING", "CONSOLE"):
                    with self.subTest(source=source), self.assertRaises(OperationalError):
                        cursor.execute(
                            "INSERT INTO routing_agency_module_change "
                            "(id, agency_id, module, subscribed, source, reason, recorded_at) "
                            "VALUES (%s, %s, 'inventory', 1, %s, 'forged', UTC_TIMESTAMP(6))",
                            [uuid.uuid4().hex, uuid.UUID(self.agency_id).hex, source],
                        )
                cursor.execute(
                    "SELECT COUNT(*) FROM routing_agency_module_change WHERE agency_id = %s",
                    [uuid.UUID(self.agency_id).hex],
                )
                self.assertEqual(cursor.fetchone()[0], 0)

    def test_runtime_cannot_change_an_agency_state_directly(self):
        """Only offboarding records move the state, through their triggers (Codex, PR #460)."""
        self.grant_routing()
        with self.routing_as_runtime() as wrapper:
            with wrapper.cursor() as cursor:
                for state in ("SUSPENDED", "CLOSED", "OFFBOARDING", "ACTIVE"):
                    with self.subTest(state=state), self.assertRaises(OperationalError):
                        cursor.execute(
                            "UPDATE routing_agency SET state = %s WHERE id = %s",
                            [state, self.agency_id],
                        )
        self.assertEqual(Agency.objects.get(pk=self.agency_id).state, Agency.ACTIVE)

    def test_runtime_starts_and_cancels_offboarding_through_the_records(self):
        from cya.routing import offboarding
        from cya.routing.test_domains import make_admin
        from cya.routing.tests import truncate_routing_audit

        admin = make_admin()
        # Cleanups run last-in first-out: the append-only rows go before the agency row and the
        # flush, both of which they would otherwise block.
        self.addCleanup(truncate_routing_audit)
        self.grant_routing()
        with self.routing_as_runtime():
            offboarding.start_offboarding(
                self.agency_id,
                actor_id=str(admin.pk),
                operation_id=str(uuid.uuid4()),
                reason="The agency's subscription ended on 2026-12-31.",
            )
            self.assertEqual(Agency.objects.get(pk=self.agency_id).state, Agency.OFFBOARDING)
            offboarding.cancel_offboarding(
                self.agency_id,
                actor_id=str(admin.pk),
                operation_id=str(uuid.uuid4()),
                reason="The agency renewed its subscription.",
            )
            self.assertEqual(Agency.objects.get(pk=self.agency_id).state, Agency.ACTIVE)

    def test_a_forged_start_moves_the_state_only_with_evidence_it_cannot_remove(self):
        """The documented limit (Codex, PR #460 comment 7491222110).

        The runtime writes audit rows for every audited action, so the database cannot tell a
        compromised runtime from the service: skipping start_offboarding and writing the event,
        outbox copy and record itself is accepted. What the triggers guarantee is that the state
        never moves without that event and outbox copy, which the runtime can neither change nor
        delete.
        """
        from datetime import timedelta

        from django.utils import timezone

        from cya.routing import audit_delivery, offboarding
        from cya.routing.audit import RoutingActor, record_change
        from cya.routing.models import AgencyOffboarding, RoutingAuditEvent, RoutingAuditOutbox
        from cya.routing.test_domains import make_admin
        from cya.routing.tests import truncate_routing_audit

        admin = make_admin()
        self.addCleanup(truncate_routing_audit)
        self.grant_routing()
        operation_id = str(uuid.uuid4())
        with self.routing_as_runtime() as wrapper:
            now = timezone.now()
            record = AgencyOffboarding(
                agency_id=self.agency_id,
                administrator=admin,
                prior_state=Agency.ACTIVE,
                reason="A forged start, past the service.",
                started_at=now,
                drop_due_at=now + timedelta(days=90),
                operation_id=operation_id,
            )
            with transaction.atomic(using=ROUTING_ALIAS):
                record_change(
                    operation_id=operation_id,
                    actor=RoutingActor.system_admin(str(admin.pk)),
                    action=offboarding.START_ACTION,
                    target=("agency_offboarding", str(record.pk)),
                    prior=None,
                    new={},
                    apply=lambda: record.save(using=ROUTING_ALIAS),
                    agency=self.agency_id,
                )
            self.assertEqual(Agency.objects.get(pk=self.agency_id).state, Agency.OFFBOARDING)
            with wrapper.cursor() as cursor:
                for statement in (
                    "DELETE FROM routing_audit_event WHERE operation_id = %s",
                    "UPDATE routing_audit_event SET outcome = 'FAILED' WHERE operation_id = %s",
                    "DELETE FROM routing_audit_outbox WHERE event_id IN "
                    "(SELECT id FROM routing_audit_event WHERE operation_id = %s)",
                    "DELETE FROM routing_agency_offboarding WHERE operation_id = %s",
                ):
                    with self.subTest(statement=statement), self.assertRaises(OperationalError):
                        cursor.execute(statement, [operation_id])
            # The forged event is queued for the agency's audit log on the normal delivery
            # path, read here by the runtime login as the delivery job reads it.
            queued = audit_delivery.pending(self.agency_id, 10)
            self.assertIn(operation_id, [str(row.event.operation_id) for row in queued])
            self.assertIn(
                self.agency_id,
                [str(agency) for agency, _ in audit_delivery.agencies_with_pending()],
            )
        event = RoutingAuditEvent.objects.get(operation_id=operation_id)
        self.assertEqual(event.action, offboarding.START_ACTION)
        self.assertTrue(RoutingAuditOutbox.objects.filter(event=event).exists())

    def test_the_request_lease_needs_only_select(self):
        self.grant_routing()
        with self.routing_as_runtime():
            with schema.request_lease(self.agency_id) as live:
                self.assertEqual(live, (False, 0))
            self.assertEqual(schema.fence_of(self.agency_id), (False, 0))

    def test_the_middleware_serves_a_request_through_the_routing_login(self):
        """The #371 blocker: every request failed before the middleware could read the agency."""
        self.grant_routing()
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
        self.grant_routing()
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
                self.grant_routing()
                self.grant(extra)
                self.assert_refused()

    def test_a_grant_on_an_agency_database_is_refused(self):
        self.grant_routing()
        self.sql(f"GRANT SELECT ON `{self.agency_database}`.`organization` TO {self.account}")
        self.assert_refused()

    def test_an_agency_runtime_account_is_refused_as_the_routing_login(self):
        """Wrong identity: even holding only the routing grant, a cyar<hex> login is refused."""
        agency_login = "cyar" + uuid.uuid4().hex
        account = quote_sql_string(agency_login) + "@" + quote_sql_string(HOST)
        self.sql("CREATE USER %s@%s IDENTIFIED BY %s", [agency_login, HOST, self.password])
        self.addCleanup(self.sql, f"DROP USER IF EXISTS {account}")
        with self.assertRaises(CommandError):
            call_command(
                "audit_runtime_grants",
                "--routing",
                user=agency_login,
                host=HOST,
                stdout=io.StringIO(),
            )
        self.assertEqual(
            [
                line
                for line in self.sql("SHOW GRANTS FOR %s@%s", [agency_login, HOST])
                if not line[0].startswith("GRANT USAGE ")
            ],
            [],
        )
        self.sql(f"GRANT SELECT ON `{self.database}`.`routing_agency` TO {account}")
        self.username = agency_login
        self.assert_refused()

    def test_the_routing_login_on_default_with_no_agency_uses_the_routing_rules(self):
        self.grant_routing()
        wrapper = self.wrapper(alias=DEFAULT_DB_ALIAS)
        with override_settings(CYA_DATABASE_ROLE="runtime"):
            wrapper.ensure_connection()
            with wrapper.cursor() as cursor:
                check_runtime_privileges(wrapper, cursor)

    def test_a_role_is_refused(self):
        role = "cya_test_role_" + uuid.uuid4().hex[:12]
        self.sql(f"CREATE ROLE {quote_sql_string(role)}")
        self.addCleanup(self.sql, f"DROP ROLE IF EXISTS {quote_sql_string(role)}")
        self.grant_routing()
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
        # One grant per listed routing table, plus the account's USAGE.
        self.assertEqual(len(self.grants()), len(ROUTING_RUNTIME_PRIVILEGES) + 1)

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
