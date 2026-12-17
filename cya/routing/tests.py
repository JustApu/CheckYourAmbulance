"""Agency selection, routing and isolation (SPEC 9.0.0 TEN-1 to TEN-4, TEN-11; issue #363)."""

import asyncio
import json
import threading
import time as _time
import uuid
from types import SimpleNamespace

from asgiref.sync import async_to_sync
from asgiref.testing import ApplicationCommunicator
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connections
from django.http import HttpResponse
from django.test import (
    AsyncClient,
    Client,
    SimpleTestCase,
    TransactionTestCase,
    override_settings,
)
from django.urls import path

from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY
from cya.accounts.models import Organization
from cya.asgi import _application
from cya.checklists.tests.support import ChecklistCase
from cya.routing import context, names
from cya.routing.checks import agency_selection
from cya.routing.context import (
    ROUTING_ALIAS,
    AgencyContextInAsync,
    AgencyNotSelected,
    no_agency,
    selected,
    use_agency,
)
from cya.routing.middleware import SESSION_AGENCY_KEY
from cya.routing.models import MODULE_VEHICLE_CHECKS, Agency
from cya.routing.router import AgencyRouter, UnclassifiedModel
from cya.testing.agency import TEST_AGENCY_ID, TEST_SELECTION

OTHER_AGENCY_ID = "00000000-0000-4000-8000-0000000003b2"


class NameTests(SimpleTestCase):
    def test_derived_name_matches_the_pattern(self):
        agency_id = uuid.uuid4()
        name = names.database_name(agency_id)
        self.assertEqual(name, "cyaa" + agency_id.hex)
        self.assertEqual(names.checked(name), name)

    def test_other_names_are_refused(self):
        for bad in [
            "cya",
            "cyaa",
            "cyaa" + "A" * 32,
            "cyaa" + "0" * 31,
            "cyaa" + "0" * 32 + "x",
            "cyaa_" + "0" * 31,
            "cyaa%" + "0" * 31,
            None,
            7,
        ]:
            with self.subTest(bad=bad), self.assertRaises(names.InvalidDatabaseName):
                names.checked(bad)

    def test_a_valid_name_of_another_agency_is_refused_before_switching(self):
        before = connections[DEFAULT_DB_ALIAS]
        wrong = names.database_name(uuid.uuid4())
        with self.assertRaises(names.InvalidDatabaseName), use_agency(OTHER_AGENCY_ID, wrong):
            pass
        self.assertIs(connections[DEFAULT_DB_ALIAS], before)
        self.assertEqual(
            names.matching(OTHER_AGENCY_ID, names.database_name(OTHER_AGENCY_ID)),
            names.database_name(OTHER_AGENCY_ID),
        )

    def test_use_agency_refuses_a_bad_name_before_switching(self):
        before = connections[DEFAULT_DB_ALIAS]
        with self.assertRaises(names.InvalidDatabaseName), use_agency(OTHER_AGENCY_ID, "cya"):
            pass
        self.assertIs(connections[DEFAULT_DB_ALIAS], before)


class AsyncBoundaryTests(SimpleTestCase):
    def test_use_agency_refuses_inside_a_running_event_loop(self):
        async def attempt():
            with use_agency(OTHER_AGENCY_ID):
                pass

        with self.assertRaises(AgencyContextInAsync):
            asyncio.run(attempt())


class RouterTests(SimpleTestCase):
    router = AgencyRouter()

    def test_routing_models_use_the_routing_connection(self):
        self.assertEqual(self.router.db_for_read(Agency), "routing")
        self.assertEqual(self.router.db_for_write(Agency), "routing")

    def test_agency_models_use_default_only_with_an_agency_selected(self):
        self.assertEqual(self.router.db_for_read(Organization), DEFAULT_DB_ALIAS)
        saved = context._test_selection
        context._test_selection = None
        try:
            with self.assertRaises(AgencyNotSelected):
                self.router.db_for_read(Organization)
            with self.assertRaises(AgencyNotSelected):
                self.router.db_for_write(Organization)
        finally:
            context._test_selection = saved

    def test_unclassified_models_are_refused(self):
        model = SimpleNamespace(_meta=SimpleNamespace(app_label="elsewhere"))
        with self.assertRaises(UnclassifiedModel):
            self.router.db_for_read(model)

    def test_migrations_go_only_where_they_belong(self):
        self.assertTrue(self.router.allow_migrate("routing", "cya_routing"))
        self.assertFalse(self.router.allow_migrate(DEFAULT_DB_ALIAS, "cya_routing"))
        self.assertFalse(self.router.allow_migrate("routing", "cya_accounts"))
        self.assertTrue(self.router.allow_migrate(DEFAULT_DB_ALIAS, "cya_accounts"))
        self.assertFalse(self.router.allow_migrate(DEFAULT_DB_ALIAS, "elsewhere"))
        saved = context._test_selection
        context._test_selection = None
        try:
            self.assertFalse(self.router.allow_migrate(DEFAULT_DB_ALIAS, "cya_accounts"))
        finally:
            context._test_selection = saved

    def test_relations_must_stay_in_one_database(self):
        def obj(db):
            return SimpleNamespace(_state=SimpleNamespace(db=db))

        self.assertTrue(self.router.allow_relation(obj("default"), obj("default")))
        self.assertFalse(self.router.allow_relation(obj("default"), obj("routing")))


class SystemCheckTests(SimpleTestCase):
    def test_configuration_passes(self):
        self.assertEqual(agency_selection(None), [])

    def test_async_only_middleware_after_the_agency_middleware_fails(self):
        from django.conf import settings

        middleware = [*settings.MIDDLEWARE, "cya.routing.tests.AsyncOnlyMiddleware"]
        with override_settings(MIDDLEWARE=middleware):
            ids = [error.id for error in agency_selection(None)]
        self.assertIn("cya_routing.E005", ids)


class AsyncViewCheckTests(SimpleTestCase):
    def test_project_urls_have_no_async_views(self):
        self.assertEqual([e for e in agency_selection(None) if e.id == "cya_routing.E006"], [])

    @override_settings(ROOT_URLCONF="cya.routing.test_urls_async")
    def test_a_direct_async_view_fails(self):
        routes = [e.msg for e in agency_selection(None) if e.id == "cya_routing.E006"]
        self.assertTrue(any("direct-async/" in r for r in routes), routes)

    @override_settings(ROOT_URLCONF="cya.routing.test_urls_async")
    def test_an_async_view_in_a_nested_urlconf_fails(self):
        routes = [e.msg for e in agency_selection(None) if e.id == "cya_routing.E006"]
        self.assertTrue(any("nested/inner-async/" in r for r in routes), routes)

    @override_settings(ROOT_URLCONF="cya.routing.test_urls_async")
    def test_an_async_class_based_view_fails(self):
        routes = [e.msg for e in agency_selection(None) if e.id == "cya_routing.E006"]
        self.assertTrue(any("class-async/" in r for r in routes), routes)

    @override_settings(ROOT_URLCONF="cya.routing.test_urls_async")
    def test_sync_views_pass(self):
        routes = [e.msg for e in agency_selection(None) if e.id == "cya_routing.E006"]
        self.assertFalse(any("sync-ok/" in r for r in routes), routes)


class RuntimeCredentialTests(SimpleTestCase):
    """Each agency database is reached with its own runtime login (SPEC 9.0.0 TEN-10)."""

    def setUp(self):
        import tempfile

        self.directory = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.directory)
        self.saved = context._test_shared_credentials
        context._test_shared_credentials = False
        self.addCleanup(setattr, context, "_test_shared_credentials", self.saved)

    def _write(self, name, text, mode=0o600):
        import os

        path = os.path.join(self.directory, name + ".env")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(path, mode)

    def _settings_for(self, name):
        with override_settings(
            CYA_DATABASE_ROLE="runtime", CYA_AGENCY_CREDENTIALS_DIR=self.directory
        ):
            return context._agency_settings(name)

    def test_two_agencies_use_two_distinct_logins(self):
        first, second = names.database_name(uuid.uuid4()), names.database_name(uuid.uuid4())
        self._write(first, "CYA_DB_USER=rt_first\nCYA_DB_PASSWORD=synthetic-one\n")
        self._write(second, "CYA_DB_USER=rt_second\nCYA_DB_PASSWORD=synthetic-two\n")
        a, b = self._settings_for(first), self._settings_for(second)
        self.assertEqual((a["USER"], a["PASSWORD"]), ("rt_first", "synthetic-one"))
        self.assertEqual((b["USER"], b["PASSWORD"]), ("rt_second", "synthetic-two"))
        self.assertTrue(a["NAME"].endswith(first))
        self.assertTrue(b["NAME"].endswith(second))

    def test_missing_unsafe_or_malformed_files_fail_closed(self):
        name = names.database_name(uuid.uuid4())
        with self.assertRaises(context.AgencyCredentialsMissing):
            self._settings_for(name)
        cases = [
            ("CYA_DB_USER=rt\nCYA_DB_PASSWORD=pw\n", 0o644),
            ("CYA_DB_USER=rt\n", 0o600),
            ("CYA_DB_USER=rt\nCYA_DB_PASSWORD=pw\nCYA_DB_HOST=elsewhere\n", 0o600),
            ("CYA_DB_USER=rt\nCYA_DB_USER=again\nCYA_DB_PASSWORD=pw\n", 0o600),
        ]
        for text, mode in cases:
            with self.subTest(text=text, mode=oct(mode)):
                self._write(name, text, mode)
                with self.assertRaises(context.AgencyCredentialsMissing):
                    self._settings_for(name)

    def test_symlinks_foreign_owners_and_open_directories_fail_closed(self):
        import os
        from unittest.mock import patch

        name = names.database_name(uuid.uuid4())
        good = "CYA_DB_USER=rt\nCYA_DB_PASSWORD=pw\n"
        self._write(name, good)
        self.assertEqual(self._settings_for(name)["USER"], "rt")
        path = os.path.join(self.directory, name + ".env")

        # A symlink to an otherwise valid file.
        target = path + ".target"
        os.rename(path, target)
        os.symlink(target, path)
        with self.assertRaises(context.AgencyCredentialsMissing):
            self._settings_for(name)
        os.remove(path)
        os.rename(target, path)

        # Not a regular file.
        other = names.database_name(uuid.uuid4())
        os.mkdir(os.path.join(self.directory, other + ".env"), 0o700)
        with self.assertRaises(context.AgencyCredentialsMissing):
            self._settings_for(other)

        # Owned by someone other than the service.
        with (
            patch("os.geteuid", return_value=os.geteuid() + 1),
            self.assertRaises(context.AgencyCredentialsMissing),
        ):
            self._settings_for(name)

        # A directory that group or others can write to.
        os.chmod(self.directory, 0o777)
        try:
            with self.assertRaises(context.AgencyCredentialsMissing):
                self._settings_for(name)
        finally:
            os.chmod(self.directory, 0o700)
        self.assertEqual(self._settings_for(name)["USER"], "rt")

    def test_no_directory_configured_fails_closed(self):
        with (
            override_settings(CYA_DATABASE_ROLE="runtime", CYA_AGENCY_CREDENTIALS_DIR=""),
            self.assertRaises(context.AgencyCredentialsMissing),
        ):
            context._agency_settings(names.database_name(uuid.uuid4()))

    def test_the_schema_owner_role_keeps_its_own_login(self):
        name = names.database_name(uuid.uuid4())
        with override_settings(CYA_DATABASE_ROLE="schema_owner"):
            owner = context._agency_settings(name)
        self.assertEqual(owner["USER"], connections.settings[DEFAULT_DB_ALIAS]["USER"])


class ParallelNameCheckTests(SimpleTestCase):
    def test_parallel_worker_clone_names_pass_the_routing_name_check(self):
        from cya.routing.checks import _same_routing_name

        databases = {
            "default": {"NAME": "test_x_4", "TEST": {"NAME": "test_x"}},
            "routing": {"NAME": "test_x_routing_4", "TEST": {"NAME": "test_x_routing"}},
        }
        self.assertTrue(_same_routing_name(databases, "cya_routing"))
        # A focused run that never created the routing test database.
        databases["routing"]["NAME"] = "cya_routing"
        self.assertTrue(_same_routing_name(databases, "cya_routing"))
        databases["routing"]["NAME"] = "elsewhere"
        self.assertFalse(_same_routing_name(databases, "cya_routing"))
        production = {
            "default": {"NAME": "cya_routing", "TEST": {"NAME": "test_x"}},
            "routing": {"NAME": "cya_routing", "TEST": {"NAME": "test_x_routing"}},
        }
        self.assertTrue(_same_routing_name(production, "cya_routing"))
        production["default"]["NAME"] = "cya"
        self.assertFalse(_same_routing_name(production, "cya_routing"))


class AsyncOnlyMiddleware:
    sync_capable = False
    async_capable = True


# Every append-only routing table: audit, troubleshooting, module and photo-purge records
# (#369), whose rows also refer to system administrators that the flush deletes.
ROUTING_AUDIT_TABLES = (
    "routing_agency_module_change",
    "routing_photo_purge",
    "routing_photo_purge_archive_deletion",
    "routing_agency_zone_change_notice",
    "routing_agency_zone_change_end",
    "routing_agency_zone_change",
    "routing_audit_undeliverable",
    "routing_backup_deletion_check",
    "routing_backup_deletion_receipt",
    "routing_agency_drop_confirmed",
    "routing_agency_drop",
    "routing_agency_offboarding_warning",
    "routing_agency_offboarding_notice",
    "routing_audit_delivery",
    "routing_audit_outbox",
    "routing_audit_event",
    "routing_troubleshoot_request",
    "routing_troubleshoot_end",
    "routing_troubleshoot_access",
    "routing_agency_offboarding_end",
    "routing_agency_offboarding",
    "routing_provisioning_approval",
    "routing_provisioning_job_change",
    # Not append-only, but it refuses a delete too (issue #478).
    "routing_provisioning_request",
)


def truncate_routing_audit():
    """Empty the append-only routing tables, which refuse the DELETE of a test flush.

    TRUNCATE bypasses the triggers; foreign key checks are off for it, since the outbox and
    delivery rows refer to each other and to the events.
    """
    with connections["routing"].cursor() as cursor:
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        try:
            for table in ROUTING_AUDIT_TABLES:
                cursor.execute(f"TRUNCATE TABLE `{table}`")
        finally:
            cursor.execute("SET FOREIGN_KEY_CHECKS = 1")


def delete_agency_for_test(agency_id):
    """Remove an agency a test provisioned. Its setup recorded module subscriptions with routing
    audit events (SPEC TEN-7, issue #541), which protect the row and refuse a DELETE, so the
    append-only routing tables are emptied first, as at the end of every such test."""
    truncate_routing_audit()
    Agency.objects.using("routing").filter(pk=agency_id).delete()


def subscribe_for_test(*agency_ids, module=MODULE_VEHICLE_CHECKS):
    """Give agencies made directly in a test a module, with its audit event, as setup does
    (SPEC TEN-7, issue #541). Without one, every route, action and job of the module is refused
    for them. The class must truncate the routing audit tables (RoutingAuditCleanup) unless it
    rolls back."""
    from django.db import transaction

    from cya.routing.audit import RoutingActor
    from cya.routing.provisioning import subscribe_at_setup

    actor = RoutingActor.operator("test setup")
    with transaction.atomic(using=ROUTING_ALIAS):
        for agency_id in agency_ids:
            agency = Agency.objects.using(ROUTING_ALIAS).get(pk=agency_id)
            subscribe_at_setup(agency, module, actor)


def mark_test_routes(testcase, *names):
    """Mark a test URLconf's routes as core for one test (SPEC TEN-7, issue #541): the module
    middleware refuses every unmarked route. Patches the module attribute, so it also holds
    for requests served on other threads."""
    from types import MappingProxyType
    from unittest import mock

    from cya.routing import modules

    marks = MappingProxyType({**modules.ROUTE_MODULES, **dict.fromkeys(names, modules.CORE)})
    patcher = mock.patch.object(modules, "ROUTE_MODULES", marks)
    patcher.start()
    testcase.addCleanup(patcher.stop)


class RoutingAuditCleanup:
    """Mixin for a TransactionTestCase that may write routing audit rows (for example through
    agency_maintenance): they are truncated before the flush that ends each test."""

    def _fixture_teardown(self):
        try:
            truncate_routing_audit()
            if DEFAULT_DB_ALIAS in self.databases:
                with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
                    cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
                    try:
                        for table in (
                            "inventory_disposition_event",
                            "inventory_disposition_pick",
                            "inventory_disposition_line",
                            "inventory_disposition",
                            "inventory_disposition_reason_event",
                            "inventory_disposition_reason",
                            "inventory_transfer_receipt_line",
                            "inventory_transfer_receipt",
                            "inventory_transfer_shortfall",
                            "inventory_transfer_event",
                            "inventory_transfer_pick",
                            "inventory_transfer_line",
                            "inventory_transfer",
                            "inventory_return_event",
                            "inventory_return_line",
                            "inventory_return",
                            "inventory_withdrawal_event",
                            "inventory_withdrawal_pick",
                            "inventory_withdrawal_line",
                            "inventory_withdrawal",
                            "inventory_destination_event",
                            "inventory_destination",
                            "inventory_count_event",
                            "inventory_count_line",
                            "inventory_count_group",
                            "inventory_count",
                            "inventory_receipt_event",
                            "inventory_receipt_line",
                            "inventory_receipt",
                            "receipt_type_event",
                            "receipt_type",
                            "catalog_supplier_quote",
                            "cost_correction",
                            "cost_layer",
                            "inventory_discrepancy_event",
                            "inventory_discrepancy",
                            "ledger_line",
                            "ledger_transaction",
                            "stock_balance",
                            "property_asset_event",
                            "property_asset",
                            "scan_label",
                            "recipient_event",
                            "recipient",
                            "supplier_event",
                            "catalog_event",
                            "catalog_supplier_item",
                            "supplier",
                            "catalog_barcode",
                            "unit_conversion",
                            "catalog_variant",
                            "catalog_item",
                            "inventory_grant",
                            "custom_role_assignment",
                            "custom_role_event",
                            "custom_role",
                            "audit_event",
                            "command_receipt",
                        ):
                            cursor.execute(f"TRUNCATE TABLE `{table}`")
                    finally:
                        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
        finally:
            super()._fixture_teardown()


class OtherAgencyDatabase(RoutingAuditCleanup):
    """Mixin: a second agency database, cloned from the test agency's schema for the class."""

    databases = {"default", "routing"}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other_name = names.database_name(OTHER_AGENCY_ID)
        connections[DEFAULT_DB_ALIAS].creation.clone_test_db(
            suffix=cls.other_name, verbosity=0, keepdb=False
        )

    @classmethod
    def tearDownClass(cls):
        try:
            physical = context._physical(cls.other_name)
            with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
                cursor.execute(f"DROP DATABASE IF EXISTS `{physical}`")
        finally:
            super().tearDownClass()

    def register_agencies(self, *, modules=True):
        """Both routing rows, with the TEN-11 record a migrate would write (issue #392).

        The other agency's database is a clone of the test agency's, so both have its migrations.
        With modules, both subscribe to Ambulance checks; each subscription records its routing
        audit event, so a test that counts routing audit events passes modules=False.
        """
        from cya.routing import schema

        recorded = schema.database_migrations()
        Agency.objects.create(
            id=TEST_AGENCY_ID,
            name="Agency A synthetic",
            database_name=TEST_SELECTION.database_name,
            applied_migrations=recorded,
        )
        Agency.objects.create(
            id=OTHER_AGENCY_ID,
            name="Agency B synthetic",
            database_name=self.other_name,
            applied_migrations=recorded,
        )
        if modules:
            subscribe_for_test(TEST_AGENCY_ID, OTHER_AGENCY_ID)


class AgencyDatabaseTests(OtherAgencyDatabase, TransactionTestCase):
    """Two agency databases: the test agency's ("default") and a clone for OTHER_AGENCY_ID."""

    def _organization(self, name):
        return Organization.objects.create(name=name, station_zone="America/New_York")

    def test_each_agency_sees_only_its_own_rows(self):
        self._organization("Test agency synthetic")
        with use_agency(OTHER_AGENCY_ID):
            self.assertEqual(Organization.objects.count(), 0)
            self._organization("Other agency synthetic")
            names_there = list(Organization.objects.values_list("name", flat=True))
        here = list(Organization.objects.values_list("name", flat=True))
        self.assertEqual(names_there, ["Other agency synthetic"])
        self.assertEqual(here, ["Test agency synthetic"])
        with use_agency(OTHER_AGENCY_ID):
            Organization.objects.all().delete()

    def test_with_no_agency_selected_agency_data_is_refused(self):
        with no_agency():
            self.assertIsNone(selected())
            with self.assertRaises(AgencyNotSelected):
                Organization.objects.count()
            # A query that bypasses the router reaches the routing database, which has no
            # agency tables.
            with self.assertRaises(DatabaseError), connections[DEFAULT_DB_ALIAS].cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM organization")
            self.assertEqual(Agency.objects.count(), 0)

    def test_the_routing_database_has_no_agency_tables(self):
        with connections["routing"].cursor() as cursor:
            tables = set(connections["routing"].introspection.table_names(cursor))
        self.assertIn("routing_agency", tables)
        self.assertNotIn("organization", tables)
        self.assertNotIn("check_record", tables)

    def test_exit_restores_the_previous_connection_even_after_an_error(self):
        before = connections[DEFAULT_DB_ALIAS]
        with self.assertRaises(ZeroDivisionError), use_agency(OTHER_AGENCY_ID):
            inner = connections[DEFAULT_DB_ALIAS]
            Organization.objects.count()
            raise ZeroDivisionError
        self.assertIs(connections[DEFAULT_DB_ALIAS], before)
        self.assertIsNone(inner.connection)

    def test_switching_inside_a_transaction_is_refused(self):
        from django.db import transaction

        with transaction.atomic(), self.assertRaises(RuntimeError), use_agency(OTHER_AGENCY_ID):
            pass

    def test_two_threads_in_two_agencies_see_only_their_own(self):
        self._organization("Test agency synthetic")
        with use_agency(OTHER_AGENCY_ID):
            self._organization("Other agency synthetic")
        barrier = threading.Barrier(2, timeout=30)
        seen, errors = {}, []

        def work(key, agency_id):
            try:
                with use_agency(agency_id):
                    barrier.wait()
                    for _ in range(20):
                        seen.setdefault(key, set()).update(
                            Organization.objects.values_list("name", flat=True)
                        )
                    barrier.wait()
            except Exception as error:  # reported below
                errors.append(error)
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=work, args=("test", TEST_AGENCY_ID)),
            threading.Thread(target=work, args=("other", OTHER_AGENCY_ID)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(errors, [])
        self.assertEqual(seen["test"], {"Test agency synthetic"})
        self.assertEqual(seen["other"], {"Other agency synthetic"})
        with use_agency(OTHER_AGENCY_ID):
            Organization.objects.all().delete()

    def test_connections_follow_work_not_agencies(self):
        """50 selections in turn: each opens one connection and closes it when it ends (TEN-11)."""
        opened = []
        for index in range(50):
            agency_id = OTHER_AGENCY_ID if index % 2 else TEST_AGENCY_ID
            if agency_id == TEST_AGENCY_ID:
                continue  # already "default" for the run; nothing is opened or closed
            with use_agency(agency_id):
                wrapper = connections[DEFAULT_DB_ALIAS]
                Organization.objects.exists()
                self.assertIsNotNone(wrapper.connection)
                opened.append(wrapper)
            self.assertIsNone(wrapper.connection)
        self.assertEqual(len(opened), 25)
        self.assertTrue(all(wrapper.connection is None for wrapper in opened))


# --- Through the real ASGI entry points, two agencies interleaved (plan revision 3, item 5) ---


def _agency_probe(request):
    """Test view: which agency this request's thread reads, and what that database holds."""
    _time.sleep(0.05)  # overlap with the other agency's requests
    body = {
        "agency": request.cya_agency_id,
        "organizations": sorted(Organization.objects.values_list("name", flat=True)),
    }
    return HttpResponse(json.dumps(body), content_type="application/json")


urlpatterns = [path("agency-probe/", _agency_probe, name="test-agency-probe")]


def _session_cookie(values):
    store = SessionStore()
    store.update(values)
    store.save()
    return store.session_key


@override_settings(ROOT_URLCONF="cya.routing.tests", ALLOWED_HOSTS=["testserver"])
class AsgiHttpTwoAgencyTests(OtherAgencyDatabase, TransactionTestCase):
    def setUp(self):
        mark_test_routes(self, "test-agency-probe")
        self.register_agencies()
        Organization.objects.create(name="Agency A organization", station_zone="UTC")
        with use_agency(OTHER_AGENCY_ID):
            Organization.objects.create(name="Agency B organization", station_zone="UTC")

    def tearDown(self):
        with use_agency(OTHER_AGENCY_ID):
            Organization.objects.all().delete()
        super().tearDown()

    def test_interleaved_requests_each_see_only_their_agency(self):
        def client_for(agency_id):
            client = AsyncClient()
            client.cookies["cya_session"] = _session_cookie({SESSION_AGENCY_KEY: agency_id})
            return client

        clients = {agency: client_for(agency) for agency in (TEST_AGENCY_ID, OTHER_AGENCY_ID)}
        order = [TEST_AGENCY_ID, OTHER_AGENCY_ID] * 4

        async def run():
            return await asyncio.gather(*(clients[a].get("/agency-probe/") for a in order))

        responses = async_to_sync(run)()
        expected = {
            TEST_AGENCY_ID: ["Agency A organization"],
            OTHER_AGENCY_ID: ["Agency B organization"],
        }
        for agency_id, response in zip(order, responses, strict=True):
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["agency"], agency_id)
            self.assertEqual(body["organizations"], expected[agency_id])
        # The test thread's own "default" is still the test agency's database.
        self.assertEqual(
            list(Organization.objects.values_list("name", flat=True)), ["Agency A organization"]
        )

    def test_a_routing_row_whose_name_belongs_to_another_id_is_refused(self):
        mismatched = str(uuid.uuid4())
        Agency.objects.create(
            id=mismatched,
            name="Mismatched synthetic",
            database_name=names.database_name(uuid.uuid4()),
        )
        client = Client()
        client.cookies["cya_session"] = _session_cookie({SESSION_AGENCY_KEY: mismatched})
        self.assertEqual(client.get("/agency-probe/").status_code, 403)

    def test_a_session_naming_an_unknown_or_inactive_agency_is_refused(self):
        Agency.objects.filter(pk=OTHER_AGENCY_ID).update(state=Agency.SUSPENDED)
        for named in [OTHER_AGENCY_ID, str(uuid.uuid4()), "not-a-uuid"]:
            client = Client()
            client.cookies["cya_session"] = _session_cookie({SESSION_AGENCY_KEY: named})
            with self.subTest(named=named):
                self.assertEqual(client.get("/agency-probe/").status_code, 403)


class WebSocketTwoAgencyTests(OtherAgencyDatabase, ChecklistCase):
    """The live socket's callbacks read the session's agency, interleaved across two agencies."""

    databases = {"default", "routing"}

    def setUp(self):
        super().setUp()
        self.register_agencies()

    def test_interleaved_sockets_use_their_session_agency(self):
        vehicle = str(self.vehicles[0].pk)

        def cookie(agency_id):
            return _session_cookie(
                {
                    SESSION_USER_KEY: str(self.crew.pk),
                    SESSION_AUTH_TIME_KEY: int(_time.time()),
                    SESSION_AGENCY_KEY: agency_id,
                }
            )

        async def connect(agency_id):
            communicator = ApplicationCommunicator(
                _application(),
                {
                    "type": "websocket",
                    "path": f"/ws/v1/vehicles/{vehicle}/live/",
                    "headers": [
                        (b"host", b"example.test"),
                        (b"origin", b"https://example.test"),
                        (b"cookie", f"cya_session={cookie(agency_id)}".encode()),
                    ],
                    "query_string": b"",
                    "subprotocols": [],
                },
            )
            await communicator.send_input({"type": "websocket.connect"})
            first = await communicator.receive_output(timeout=10)
            if first["type"] == "websocket.accept":
                await communicator.receive_output(timeout=10)  # connection.ready
                await communicator.send_input({"type": "websocket.disconnect", "code": 1000})
            await communicator.wait(timeout=10)
            return first

        order = [TEST_AGENCY_ID, OTHER_AGENCY_ID] * 3

        async def run():
            return await asyncio.gather(*(connect(a) for a in order))

        with override_settings(ALLOWED_HOSTS=["example.test"]):
            results = async_to_sync(run)()
        for agency_id, first in zip(order, results, strict=True):
            with self.subTest(agency=agency_id):
                if agency_id == TEST_AGENCY_ID:
                    # The crew member and the vehicle exist in agency A.
                    self.assertEqual(first["type"], "websocket.accept")
                else:
                    # Agency B's database has neither, so the same session is refused there.
                    self.assertEqual(first["type"], "websocket.close")
                    self.assertEqual(first["code"], 4401)
        self.assertEqual(selected(), TEST_SELECTION)


class PublisherRowsThreadTests(OtherAgencyDatabase, TransactionTestCase):
    """The cya-rows worker reads pushed rows inside the publishing command's agency (#363).

    Jobs from two agencies run one after the other on the same worker thread; each sees only its
    own agency, and nothing stays selected on the worker afterwards.
    """

    def tearDown(self):
        with use_agency(OTHER_AGENCY_ID):
            Organization.objects.all().delete()
        super().tearDown()

    def _publish(self, organization_id, layer):
        from unittest.mock import patch

        from django.db import transaction

        from cya.live_updates.publish import publish_vehicle_update

        seen, done = {}, threading.Event()

        def rows():
            try:
                seen["thread"] = threading.get_ident()
                seen["name"] = threading.current_thread().name
                current = selected()
                seen["agency"] = current.agency_id if current else None
                seen["organizations"] = sorted(Organization.objects.values_list("name", flat=True))
            finally:
                done.set()
            return []

        with (
            patch("cya.live_updates.publish.get_channel_layer", return_value=layer),
            transaction.atomic(),
        ):
            publish_vehicle_update(
                organization_id=organization_id,
                vehicle_id=str(uuid.uuid4()),
                event_id=str(uuid.uuid4()),
                kind="check.recorded",
                rows=rows,
            )
        self.assertTrue(done.wait(30))
        return seen

    def test_jobs_of_two_agencies_on_one_worker_see_only_their_own(self):
        from channels.layers import InMemoryChannelLayer

        from cya.live_updates import publish

        layer = InMemoryChannelLayer()
        organization_a = Organization.objects.create(
            name="Agency A organization", station_zone="UTC"
        )
        with use_agency(OTHER_AGENCY_ID):
            organization_b = Organization.objects.create(
                name="Agency B organization", station_zone="UTC"
            )
            from_b = self._publish(str(organization_b.pk), layer)
        from_a = self._publish(str(organization_a.pk), layer)

        self.assertTrue(from_b["name"].startswith("cya-rows"))
        self.assertEqual(from_a["thread"], from_b["thread"])  # the same reused worker
        self.assertEqual(from_b["agency"], OTHER_AGENCY_ID)
        self.assertEqual(from_b["organizations"], ["Agency B organization"])
        self.assertEqual(from_a["agency"], TEST_AGENCY_ID)
        self.assertEqual(from_a["organizations"], ["Agency A organization"])

        # Afterwards nothing is selected on the worker: its own context is empty again.
        leftover = publish._executor.submit(lambda: context._selected.get()).result(30)
        self.assertIsNone(leftover)
