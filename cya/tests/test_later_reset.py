"""Moving or refusing a database's record for a reset after issue #501's (issue #720, part 5a).

No reset is registered yet, so these tests register INVENTORY_RESET themselves, with the
fingerprints of the test databases, which the old chain built.
"""

import io
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.management.commands.migrate import Command as DjangoMigrate
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings, tag
from django.test.utils import CaptureQueriesContext

from cya.routing import migration_reset, schema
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
WRONG = "0" * 64
OTHER = "f" * 64


def registered(**fingerprints):
    """Register INVENTORY_RESET for the length of a with block, accepting these fingerprints beside
    one that matches nothing."""
    accepted = {
        kind: (WRONG, fingerprints[kind]) if kind in fingerprints else (WRONG,)
        for kind in (AGENCY, ROUTING)
    }
    reset = INVENTORY_RESET._replace(fingerprints=accepted)
    return mock.patch.object(migration_reset, "REGISTERED_RESET", reset)


def fingerprint(on=connection):
    return connection_fingerprint(on)["hash"]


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
    def test_the_old_chain_is_the_code_migrations_of_both_apps(self):
        code = {pair for pair in schema.code_migrations() if pair[0] in INVENTORY_RESET.old}
        self.assertEqual(
            OLD,
            code,
            "A migration was added to or removed from cya_inventory or cya_deficiencies: update "
            "INVENTORY_RESET.old in cya/routing/migration_reset.py (issue #720).",
        )

    def test_each_chain_is_listed_in_order(self):
        for chain in (INVENTORY_RESET.old, INVENTORY_RESET.new):
            for app, names in chain.items():
                with self.subTest(app=app):
                    self.assertEqual(list(names), sorted(names))

    def test_no_migration_name_is_in_two_chains(self):
        # A record must always say which chain built the database.
        self.assertFalse(OLD & NEW)
        self.assertFalse(OLD_ONLY & (OLD | NEW))
        self.assertFalse(NEW & schema.code_migrations())

    def test_nothing_is_registered_and_the_backstop_then_reads_nothing(self):
        self.assertIsNone(migration_reset.REGISTERED_RESET)
        self.assertIsNone(unmoved_record(None))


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
        self.assertIsNone(self.refusal(schema.code_migrations()))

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
        # On its own, issue #501's switch would move it, and the later reset would then refuse it.
        self.assertIsNone(refusal("x", set(OLD_PAIRS)))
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
            before, found = recorded(on), fingerprint(on)
            self.assertLessEqual(OLD, before)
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
                    problem = migration_reset._fingerprint_mismatch(on, reset)
                    if matches:
                        self.assertIsNone(problem)
                    else:
                        self.assertIn(f"expected {WRONG} or {OTHER} for the {kind}", problem)

    def test_a_different_schema_is_refused_unchanged(self):
        for _kind, on in self.both():
            before = recorded(on)
            for dry_run in (False, True):
                with (
                    registered(),
                    self.assertRaisesRegex(RecordRefused, "is not the one the reset"),
                ):
                    switch_record(on, dry_run=dry_run)
            self.assertEqual(recorded(on), before)

    def test_a_partial_record_is_refused_unchanged_before_its_schema_is_read(self):
        for kind, on in self.both():
            others = recorded(on) - OLD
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
            before = recorded(on)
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
        self.before = recorded(self.routing)

    def migrate(self, command="migrate", **options):
        out = io.StringIO()
        call_command(command, database="routing", stdout=out, verbosity=0, **options)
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
        with (
            registered(routing=self.found),
            mock.patch.object(DjangoMigrate, "handle", return_value=None) as django,
        ):
            self.assertIn("no schema was changed", self.migrate())
        django.assert_called_once()
        self.assert_unchanged(self.before - OLD | NEW)

    def test_djangos_own_migrate_is_refused_before_any_operation(self):
        for app in MIDPOINTS:
            with self.subTest(app=app):
                partial = self.stop_at(app)
                with (
                    registered(routing=self.found),
                    mock.patch.object(MigrationExecutor, "migrate") as run,
                    self.assertRaisesRegex(RuntimeError, f"first missing is {app}"),
                ):
                    self.migrate(DjangoMigrate())
                run.assert_not_called()
                self.assert_unchanged(partial)

    def test_djangos_own_migrate_is_refused_on_a_complete_old_record(self):
        with (
            registered(routing=self.found),
            self.assertRaisesRegex(RuntimeError, "Use the project's migrate command"),
        ):
            self.migrate(DjangoMigrate())
        self.assert_unchanged(self.before)

    def test_djangos_own_migrate_still_runs_with_no_reset_registered(self):
        self.migrate(DjangoMigrate())
        self.assert_unchanged(self.before)


@tag("migration_rollback")
@override_settings(CYA_MIGRATION_DRAIN_SECONDS=0, CYA_LIVE_AUTH_RECHECK_SECONDS=-5)
class PartAppliedAgencyTests(OtherAgencyDatabase, TransactionTestCase):
    """An agency database really migrated back part way, so its schema is also behind."""

    def setUp(self):
        super().setUp()
        with use_agency(OTHER_AGENCY_ID):
            self.current = fingerprint()
            applied = schema.database_migrations()
        self.agency = Agency.objects.create(
            id=OTHER_AGENCY_ID,
            name="Agency B synthetic",
            database_name=self.other_name,
            applied_migrations=applied,
        )

    def migrate_back(self, stops):
        """Reverse to `stops` for this test; the class's clone returns to the latest after it."""
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()

        def forward():
            with use_agency(OTHER_AGENCY_ID):
                MigrationExecutor(connection).migrate(latest)

        self.addCleanup(forward)
        executor.migrate(list(stops))

    def assert_refused_unchanged(self, app):
        with use_agency(OTHER_AGENCY_ID):
            self.migrate_back(MIDPOINTS[app])
            record, found = recorded(), fingerprint()
        self.assertNotEqual(found, self.current)
        self.assertEqual(record & OLD, up_to(*MIDPOINTS[app]))
        missing = f"the first missing is {app} "
        err = io.StringIO()
        with registered(agency=self.current):
            with self.assertRaisesRegex(CommandError, "RecordRefused"):
                call_command("migrate_agencies", stdout=io.StringIO(), stderr=err)
            with use_agency(OTHER_AGENCY_ID), self.assertRaisesRegex(RuntimeError, missing):
                call_command(DjangoMigrate(), stdout=io.StringIO(), verbosity=0)
        self.assertIn(missing, err.getvalue())
        self.assertIn(INVENTORY_RESET.release, err.getvalue())
        with use_agency(OTHER_AGENCY_ID):
            self.assertEqual(recorded(), record)
            self.assertEqual(fingerprint(), found)
        self.agency.refresh_from_db()
        self.assertTrue(self.agency.maintenance)  # as after any failed migration

    def test_an_agency_part_way_through_inventory_is_refused(self):
        self.assert_refused_unchanged("cya_inventory")

    def test_an_agency_part_way_through_deficiencies_is_refused(self):
        self.assert_refused_unchanged("cya_deficiencies")
