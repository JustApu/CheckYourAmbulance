"""The reset of cya_inventory and cya_deficiencies: moving or refusing a database's record, and
the schema a new database gets (issue #720).

The old migrations are gone, so a test that needs an old database rewrites its record. Part 5a
(PR #773) ran the refusals against databases really migrated part way through the old chain.
"""

# ruff: noqa: E402
from cya.testing.installed import require_full_install_for_tests

require_full_install_for_tests()

import io
from unittest import mock

from django.apps import apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.management.commands.migrate import Command as DjangoMigrate
from django.db import connection, connections
from django.db.migrations.exceptions import InconsistentMigrationHistory
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings, tag
from django.test.utils import CaptureQueriesContext

from cya.core import audit_targets
from cya.routing import context, migration_reset, names, schema
from cya.routing.checks import refuse_unmoved_record
from cya.routing.context import use_agency
from cya.routing.management.commands.schema_fingerprint import connection_fingerprint
from cya.routing.migration_reset import (
    AGENCY,
    INVENTORY_RESET,
    OLD_ONLY,
    OLD_PAIRS,
    ROUTING,
    RecordRefused,
    _pairs,
    refusal,
    switch_record,
    unmoved_record,
)
from cya.routing.models import Agency
from cya.routing.test_migration_reset import record_exactly, recorded
from cya.routing.tests import OTHER_AGENCY_ID, OtherAgencyDatabase

OLD = _pairs(INVENTORY_RESET.old)
NEW = _pairs(INVENTORY_RESET.new)
APPS = {app for app, _name in OLD | NEW}


def _later():
    """What was added to these apps since the reset, and every migration that depends on it.

    A database of the old chain has recorded none of them.
    """
    graph = MigrationLoader(None, ignore_no_migrations=True).graph
    added = {pair for pair in graph.nodes if pair[0] in APPS} - NEW
    return {dependent for pair in added for dependent in graph.backwards_plan(pair)}


LATER = _later()
WRONG = "0" * 64
OTHER = "f" * 64
FRESH_AGENCY, MOVED_AGENCY = INVENTORY_RESET.fingerprints[AGENCY]
(FRESH_ROUTING,) = INVENTORY_RESET.fingerprints[ROUTING]


def registered(**fingerprints):
    """Accept these fingerprints, beside one that matches nothing, for the length of a with block.

    The frozen ones describe the schema at the reset; a later migration changes the test
    databases, so a test of the move gives the fingerprint found.
    """
    accepted = {
        kind: (WRONG, fingerprints[kind]) if kind in fingerprints else (WRONG,)
        for kind in (AGENCY, ROUTING)
    }
    reset = INVENTORY_RESET._replace(fingerprints=accepted)
    return mock.patch.object(migration_reset, "REGISTERED_RESET", reset)


def fingerprint(on=connection):
    return connection_fingerprint(on)["hash"]


def as_old(on):
    """Rewrite the record as the end of the old chain left it; returns it."""
    record = recorded(on) - NEW - LATER | OLD
    record_exactly(record, on=on)
    return record


def up_to(*stops):
    """The old chain with each (app, last) app stopped after its migration `last`."""
    applied = set(OLD)
    for app, last in stops:
        names = INVENTORY_RESET.old[app]
        applied -= {(app, name) for name in names[names.index(last) + 1 :]}
    return applied


# Histories a stopped migrate can really leave, so Django's own consistency check passes them and
# the refusal tested is this module's. Deficiencies 0012 needs Inventory 0060, and Inventory 0058
# needs deficiencies 0011, so a stop in deficiencies also stops Inventory.
MIDPOINTS = {
    "cya_inventory": (("cya_inventory", "0064_count_reconciliation_rules"),),
    "cya_deficiencies": (
        ("cya_deficiencies", "0010_vehicle_officer"),
        ("cya_inventory", "0057_ledger_correction_rules"),
    ),
}


class InventoryResetListTests(SimpleTestCase):
    def test_the_reset_is_registered_and_its_migrations_exist(self):
        self.assertIs(migration_reset.REGISTERED_RESET, INVENTORY_RESET)
        code = schema.code_migrations()
        self.assertLessEqual(NEW, code)
        self.assertFalse(OLD & code)
        self.assertEqual((len(OLD), len(NEW)), (82, 7))

    def test_each_chain_is_listed_in_order(self):
        for chain in (INVENTORY_RESET.old, INVENTORY_RESET.new):
            for app, listed in chain.items():
                with self.subTest(app=app):
                    self.assertEqual(list(listed), sorted(listed))

    def test_no_migration_name_is_in_two_chains(self):
        # A record must always say which chain built the database.
        self.assertFalse(OLD & NEW)
        self.assertFalse(OLD_ONLY & (OLD | NEW))


class LaterRefusalTests(SimpleTestCase):
    """The decision from the record alone."""

    def refusal(self, applied):
        with registered():
            return refusal("x", set(applied))

    def test_a_new_a_part_built_and_a_moved_database_are_accepted(self):
        first = ("cya_stored_files", "0001_initial")
        others = {pair for pair in schema.code_migrations() if pair[0] not in APPS}
        for applied in (set(), {first}, NEW, NEW | others):
            with self.subTest(count=len(applied)):
                self.assertIsNone(self.refusal(applied))

    def test_a_complete_old_chain_is_accepted(self):
        self.assertIsNone(self.refusal(OLD))
        self.assertIsNone(self.refusal(schema.code_migrations() - NEW - LATER | OLD))

    def test_a_partial_chain_names_the_first_missing_migration_and_the_release(self):
        for app, last, missing in (
            ("cya_inventory", "0035_returns", "0036_return_rules"),
            ("cya_deficiencies", "0004_category_active", "0005_photo_storage"),
        ):
            with self.subTest(app=app):
                applied = up_to((app, last))
                problem = self.refusal(applied)
                self.assertIn(f"records {len(applied)} of the {len(OLD)} migrations", problem)
                self.assertIn(f"the first missing is {app} {missing}", problem)
                self.assertIn(INVENTORY_RESET.release, problem)

    def test_a_database_with_no_inventory_migration_yet_is_partial(self):
        only = {pair for pair in OLD if pair[0] == "cya_deficiencies"}
        self.assertIn("first missing is cya_inventory 0001_initial", self.refusal(only))

    def test_both_chains_at_once_and_a_stray_migration_are_refused(self):
        self.assertIn("also 1 of the reset", self.refusal(OLD | {sorted(NEW)[0]}))
        self.assertIn("also 1 in neither", self.refusal(OLD | {("cya_inventory", "0099_x")}))

    def test_a_database_from_before_issue_501_is_refused_even_when_complete(self):
        for applied in (OLD_PAIRS, set(sorted(OLD_PAIRS)[:50])):
            problem = self.refusal(applied)
            self.assertIn("before the reset of issue #501", problem)
            self.assertIn(INVENTORY_RESET.release, problem)


class LaterSwitchTests(TestCase):
    """Each test's transaction undoes what it does to the test databases' records."""

    databases = {"default", "routing"}

    def both(self):
        for kind, on in ((AGENCY, connections["default"]), (ROUTING, connections["routing"])):
            with self.subTest(database=kind):
                yield kind, on

    def test_a_matching_database_is_moved_once_with_no_schema_change(self):
        for kind, on in self.both():
            before, found = as_old(on), fingerprint(on)
            with registered(**{kind: found}):
                with CaptureQueriesContext(on) as queries:
                    done = switch_record(on)
                self.assertIn(f"replaced the record of the {len(OLD)} migrations", done)
                self.assertEqual(recorded(on), before - OLD | NEW)
                self.assertIsNone(switch_record(on))  # a second run finds nothing to do
                self.assertEqual(recorded(on), before - OLD | NEW)
                self.assertIsNone(unmoved_record(on))
            allowed = ("SELECT", "DELETE FROM `DJANGO_MIGRATIONS`", "SAVEPOINT", "RELEASE")
            allowed += ("INSERT INTO `DJANGO_MIGRATIONS`", "SHOW")
            for query in queries.captured_queries:
                self.assertTrue(query["sql"].lstrip().upper().startswith(allowed), query["sql"])
            self.assertEqual(fingerprint(on), found)

    def test_a_closed_connection_is_opened_before_the_select_only_guard(self):
        order = []
        closed = mock.MagicMock()
        closed.ensure_connection.side_effect = lambda: order.append("connect")
        closed.execute_wrapper.side_effect = lambda guard: order.append("guard") or mock.MagicMock()
        with (
            mock.patch(
                "cya.routing.management.commands.schema_fingerprint._collect_rows", return_value={}
            ),
            mock.patch("cya.routing.management.commands.schema_fingerprint.generate_fingerprint"),
        ):
            connection_fingerprint(closed)
        self.assertEqual(order, ["connect", "guard"])

    def test_any_listed_fingerprint_of_its_own_kind_is_accepted(self):
        """A database issue #501 moved and a newer one differ, and both are listed."""
        for kind, on in self.both():
            other = ROUTING if kind == AGENCY else AGENCY
            found = fingerprint(on)
            for accepted, matches in (
                ({kind: (found, OTHER), other: (WRONG,)}, True),
                ({kind: (OTHER, found), other: (WRONG,)}, True),
                ({kind: (WRONG, OTHER), other: (found,)}, False),
            ):
                with self.subTest(accepted=accepted):
                    reset = INVENTORY_RESET._replace(fingerprints=accepted)
                    with mock.patch.object(migration_reset, "REGISTERED_RESET", reset):
                        problem = migration_reset._fingerprint_mismatch(on)
                    if matches:
                        self.assertIsNone(problem)
                    else:
                        self.assertIn(f"expected {WRONG} or {OTHER} for the {kind}", problem)

    def test_a_different_schema_is_refused_unchanged(self):
        for _kind, on in self.both():
            before = as_old(on)
            for dry_run in (False, True):
                with (
                    registered(),
                    self.assertRaisesRegex(RecordRefused, "is not the one the reset"),
                ):
                    switch_record(on, dry_run=dry_run)
            self.assertEqual(recorded(on), before)

    def test_a_partial_record_is_refused_unchanged_before_its_schema_is_read(self):
        for kind, on in self.both():
            others = recorded(on) - NEW
            partial = others | up_to(*MIDPOINTS["cya_inventory"])
            record_exactly(partial, on=on)
            with (
                registered(**{kind: fingerprint(on)}),
                mock.patch.object(migration_reset, "_fingerprint_mismatch") as compared,
                self.assertRaisesRegex(RecordRefused, "first missing is cya_inventory 0065"),
            ):
                switch_record(on)
            compared.assert_not_called()
            self.assertEqual(recorded(on), partial)

    def test_a_pre_501_record_is_refused_and_not_moved_one_step(self):
        for _kind, on in self.both():
            record_exactly(OLD_PAIRS, on=on)
            with registered(), self.assertRaisesRegex(RecordRefused, "reset of issue #501"):
                switch_record(on)
            self.assertEqual(recorded(on), OLD_PAIRS)

    def test_a_failure_part_way_through_the_move_changes_nothing(self):
        for kind, on in self.both():
            before = as_old(on)
            real = MigrationRecorder.record_applied
            calls = []

            def fail_on_the_third(self, app, name, real=real, calls=calls):
                calls.append(name)
                if len(calls) == 3:
                    raise OSError("synthetic")
                return real(self, app, name)

            with (
                registered(**{kind: fingerprint(on)}),
                mock.patch.object(MigrationRecorder, "record_applied", fail_on_the_third),
                self.assertRaises(OSError),
            ):
                switch_record(on)
            self.assertEqual(len(calls), 3)
            self.assertEqual(recorded(on), before)


# These run migrate, which Django would let build tables; handoff and CI run them (issue #158).
@tag("migration_rollback")
class LaterMigrateCommandTests(TestCase):
    """The project's migrate, and Django's own, on the routing database."""

    databases = {"default", "routing"}

    def setUp(self):
        self.routing = connections["routing"]
        self.found = fingerprint(self.routing)
        self.moved = recorded(self.routing)
        self.before = as_old(self.routing)

    def migrate(self, command="migrate", **options):
        out = io.StringIO()
        call_command(command, database="routing", stdout=out, **{"verbosity": 0, **options})
        return out.getvalue()

    def stop_at(self, app):
        partial = self.before - OLD | up_to(*MIDPOINTS[app])
        record_exactly(partial, on=self.routing)
        return partial

    def assert_unchanged(self, record):
        self.assertEqual(recorded(self.routing), record)
        self.assertEqual(fingerprint(self.routing), self.found)

    def test_a_part_applied_routing_database_is_refused_before_django_plans(self):
        for app in MIDPOINTS:
            partial = self.stop_at(app)
            for options in ({}, {"plan": True}, {"check_unapplied": True}):
                with (
                    self.subTest(app=app, options=options),
                    registered(routing=self.found),
                    mock.patch.object(DjangoMigrate, "handle") as django,
                    self.assertRaisesRegex(RecordRefused, f"first missing is {app}"),
                ):
                    self.migrate(**options)
                django.assert_not_called()
                self.assert_unchanged(partial)

    def test_plan_and_check_report_a_pending_move_and_change_nothing(self):
        with registered(routing=self.found):
            self.assertIn("migrate will replace them", self.migrate(plan=True))
            with self.assertRaises(SystemExit) as caught:
                self.migrate(check_unapplied=True)
        self.assertEqual(caught.exception.code, 1)
        self.assert_unchanged(self.before)

    def test_migrate_moves_the_record_and_then_runs_django(self):
        with registered(routing=self.found):
            self.assertIn("no schema was changed", self.migrate())
            self.assertEqual(self.migrate(plan=True, verbosity=1).count("cya_"), 0)
            self.migrate(check_unapplied=True)  # exits 0: nothing to apply
        self.assert_unchanged(self.moved)

    def test_djangos_own_migrate_is_refused_before_any_operation(self):
        # cya_checks 0002 needs the reset deficiency tables, so Django's own consistency check
        # rejects every old record, partial or complete, before it plans.
        for stops in ((), *MIDPOINTS.values()):
            with self.subTest(stops=stops):
                record = self.moved - NEW | up_to(*stops)
                record_exactly(record, on=self.routing)
                with (
                    mock.patch.object(MigrationExecutor, "migrate") as run,
                    self.assertRaisesRegex(InconsistentMigrationHistory, "cya_checks.0002_initial"),
                ):
                    self.migrate(DjangoMigrate())
                run.assert_not_called()
                self.assert_unchanged(record)

    def test_the_backstop_refuses_an_old_record_and_reads_it_once_per_migrate(self):
        routing_app = apps.get_app_config("cya_routing")
        with self.assertRaisesRegex(RuntimeError, "Use the project's migrate command"):
            refuse_unmoved_record(sender=routing_app, using="routing")
        self.stop_at("cya_inventory")
        with self.assertRaisesRegex(RuntimeError, "first missing is cya_inventory"):
            refuse_unmoved_record(sender=routing_app, using="routing")
        with self.assertNumQueries(0, using="routing"):
            refuse_unmoved_record(sender=apps.get_app_config("cya_core"), using="routing")

    def test_djangos_own_migrate_runs_on_a_moved_record(self):
        record_exactly(self.moved, on=self.routing)
        self.migrate(DjangoMigrate())
        self.assert_unchanged(self.moved)


@tag("migration_rollback")
@override_settings(CYA_MIGRATION_DRAIN_SECONDS=0, CYA_LIVE_AUTH_RECHECK_SECONDS=-5)
class AgencyRecordTests(OtherAgencyDatabase, TransactionTestCase):
    """migrate_agencies on an agency database that records the old chain, or part of it."""

    def setUp(self):
        super().setUp()
        with use_agency(OTHER_AGENCY_ID):
            self.moved, self.found = recorded(), fingerprint()
            self.old = as_old(connection)
        self.addCleanup(self.restore)
        self.agency = Agency.objects.create(
            id=OTHER_AGENCY_ID,
            name="Agency B synthetic",
            database_name=self.other_name,
            applied_migrations=sorted(map(list, self.old)),
        )

    def restore(self):
        with use_agency(OTHER_AGENCY_ID):
            record_exactly(self.moved)

    def assert_agency(self, record):
        with use_agency(OTHER_AGENCY_ID):
            self.assertEqual(recorded(), record)
            self.assertEqual(fingerprint(), self.found)

    def test_a_part_applied_agency_is_refused_unchanged_and_stays_fenced(self):
        for app, stops in MIDPOINTS.items():
            with self.subTest(app=app):
                partial = self.old - OLD | up_to(*stops)
                with use_agency(OTHER_AGENCY_ID):
                    record_exactly(partial)
                missing = f"the first missing is {app} "
                err = io.StringIO()
                with registered(agency=self.found):
                    with self.assertRaisesRegex(CommandError, "RecordRefused"):
                        call_command("migrate_agencies", stdout=io.StringIO(), stderr=err)
                    with (
                        use_agency(OTHER_AGENCY_ID),
                        self.assertRaises(InconsistentMigrationHistory),
                    ):
                        call_command(DjangoMigrate(), stdout=io.StringIO(), verbosity=0)
                self.assertIn(missing, err.getvalue())
                self.assertIn(INVENTORY_RESET.release, err.getvalue())
                self.assert_agency(partial)
                self.agency.refresh_from_db()
                self.assertTrue(self.agency.maintenance)  # as after any failed migration

    def test_a_complete_agency_is_moved_and_its_routing_record_is_current(self):
        # An old database lacks what later migrations build, so take that out first; migrate
        # moves the record and then builds it again. setUp already recorded the old chain, so
        # put the current record back first, or there is nothing recorded to take out.
        with use_agency(OTHER_AGENCY_ID):
            record_exactly(self.moved)
            for app in {app for app, _name in LATER} & set(INVENTORY_RESET.new):
                MigrationExecutor(connection).migrate([(app, INVENTORY_RESET.new[app][-1])])
            record_exactly(self.old)
            at_reset = fingerprint()
        with registered(agency=at_reset):
            call_command("migrate_agencies", stdout=io.StringIO(), stderr=io.StringIO())
        self.assert_agency(self.moved)
        self.agency.refresh_from_db()
        self.assertFalse(self.agency.maintenance)
        self.assertFalse(
            schema.schema_behind(frozenset(map(tuple, self.agency.applied_migrations)))
        )


# Every app's last migration when the reset was made. A later migration is not added here: these
# tests build the schema an existing database is moved from.
AT_RESET = (
    ("cya_accounts", "0002_database_rules"),
    ("cya_attention", "0002_database_rules"),
    ("cya_authorization", "0004_custom_roles"),
    ("cya_checklists", "0004_vehicle_officer_roles"),
    ("cya_checks", "0004_vehicle_officer_roles"),
    ("cya_conditions", "0002_database_rules"),
    ("cya_core", "0005_inventory_expiry_scope"),
    ("cya_deficiencies", "0002_database_rules_reset"),
    ("cya_inspections", "0003_vehicle_officer_roles"),
    ("cya_inventory", "0002_database_rules_reset"),
    ("cya_kits", "0004_kit_movement"),
    ("cya_module_links", "0001_database_rules"),
    ("cya_notifications", "0003_inventory_notifications"),
    ("cya_obligations", "0003_vehicle_officer_roles"),
    ("cya_odometer", "0003_vehicle_officer_roles"),
    ("cya_operations", "0003_vehicle_officer_roles"),
    ("cya_paper", "0003_vehicle_officer_roles"),
    ("cya_routing", "0008_routing_purge_owner"),
    ("cya_schedules", "0003_vehicle_officer_roles"),
    ("cya_seals", "0004_kit_audits"),
    ("cya_stored_files", "0002_database_rules"),
)
# The audit targets then; the rules migrations render the guard from today's list.
TARGETS_AT_RESET = frozenset(
    {
        "USER",
        "ORGANIZATION",
        "COMMAND_RECEIPT",
        "DEFICIENCY",
        "DEFICIENCY_PHOTO",
        "STORED_FILE",
        "STORAGE_LOCATION",
        "CATALOG_ITEM",
        "SUPPLIER",
        "RECIPIENT",
        "LEDGER_TRANSACTION",
        "SCAN_LABEL",
        "INVENTORY_DISCREPANCY",
        "INVENTORY_RECEIPT",
        "PROPERTY_ASSET",
        "RECEIPT_TYPE",
        "INVENTORY_WITHDRAWAL",
        "INVENTORY_DESTINATION",
        "INVENTORY_COUNT",
        "INVENTORY_RETURN",
        "INVENTORY_TRANSFER",
        "INVENTORY_DISPOSITION",
        "INVENTORY_DISPOSITION_REASON",
        "PROPERTY_ASSIGNMENT",
        "PROPERTY_RETURN_POLICY",
        "INSPECTION_ITEM_CATALOG_MAP",
        "STOCK_HOLD",
        "PROPERTY_CONDITION",
        "PROPERTY_INCIDENT",
        "LEDGER_CORRECTION",
        "PROPERTY_INCIDENT_FILE",
        "STOCK_THRESHOLD",
        "PROPERTY_AUDIT",
        "PROPERTY_AUDIT_SCHEDULE",
        "INVENTORY_BACKDATING_WINDOW",
    }
)
DJANGO_KEY = "session_event_actor_user_id_d64d7658_fk_user_id"
LEFT_BY_501 = (
    "ALTER TABLE kit_definition MODIFY presence_item_id char(36) "
    "CHARACTER SET ascii COLLATE ascii_bin NULL",
    f"ALTER TABLE session_event DROP FOREIGN KEY {DJANGO_KEY}",
    f"ALTER TABLE session_event RENAME INDEX {DJANGO_KEY} TO cya_session_event_actor_user_fk",
    "ALTER TABLE session_event ADD CONSTRAINT cya_session_event_actor_user_fk "
    "FOREIGN KEY (actor_user_id) REFERENCES `user` (id) ON DELETE RESTRICT ON UPDATE RESTRICT",
)


@tag("migration_rollback")
class FreshInstallTests(TransactionTestCase):
    """The new migrations build, from nothing, the schema the old chain left (issue #720)."""

    databases = {"default", "routing"}

    def test_a_new_agency_database_has_the_frozen_fingerprint(self):
        name = names.database_name(OTHER_AGENCY_ID)
        physical = context._physical(name)
        with connections["routing"].cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS `{physical}`")
            cursor.execute(
                f"CREATE DATABASE `{physical}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        self.addCleanup(self.drop, physical)
        with use_agency(OTHER_AGENCY_ID, name):
            frozen = [t for t in audit_targets.AUDIT_TARGETS if t.target_type in TARGETS_AT_RESET]
            self.assertEqual(len(frozen), len(TARGETS_AT_RESET))
            with mock.patch.object(audit_targets, "AUDIT_TARGETS", tuple(frozen)):
                MigrationExecutor(connection).migrate(list(AT_RESET))
                self.assertEqual(fingerprint(), FRESH_AGENCY)
                self.assertLessEqual(NEW, recorded())
                # Each empty app's rules can be taken out and put back.
                for pair in (
                    ("cya_module_links", None),
                    ("cya_inventory", "0001_initial_reset"),
                    ("cya_stored_files", "0001_initial"),
                ):
                    with self.subTest(reverse=pair):
                        MigrationExecutor(connection).migrate([pair])
                        self.assertNotEqual(fingerprint(), FRESH_AGENCY)
                        MigrationExecutor(connection).migrate(list(AT_RESET))
                        self.assertEqual(fingerprint(), FRESH_AGENCY)
                # What issue #501's reset left different (deployment runbook, "Differences from a
                # new database") gives the other accepted fingerprint, and nothing else does.
                with connection.cursor() as cursor:
                    for statement in LEFT_BY_501:
                        self.assertNotEqual(fingerprint(), MOVED_AGENCY)
                        cursor.execute(statement)
                self.assertEqual(fingerprint(), MOVED_AGENCY)

    def test_the_routing_database_has_the_frozen_fingerprint(self):
        later = {pair for pair in schema.code_migrations() if pair[0] == "cya_routing"}
        last = dict(AT_RESET)["cya_routing"]
        if any(name > last for _app, name in later):
            self.skipTest("a routing migration was added after the reset")
        self.assertEqual(fingerprint(connections["routing"]), FRESH_ROUTING)

    @staticmethod
    def drop(physical):
        with connections["routing"].cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS `{physical}`")
