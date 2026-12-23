"""Moving a database's migration record from the old chain to the reset migrations (issue #501)."""

import importlib
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from django.apps import apps as django_apps
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.db import connection, connections
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.test import SimpleTestCase, TestCase

from cya.routing import migration_reset, schema
from cya.routing.migration_reset import (
    OLD_ONLY,
    OLD_PAIRS,
    RESET_PAIRS,
    refusal,
    switch_record,
)

# Reset rules are frozen in RESET_PAIRS; this live inventory also covers later apps.
RULES_PAIRS = frozenset(pair for pair in schema.code_migrations() if "database_rules" in pair[1])
# Migrations added after the reset (the first: cya_routing 0003, issue #506). A moved record
# lists only the reset migrations, so migrate then applies these normally.
LATER_PAIRS = frozenset(schema.code_migrations() - RESET_PAIRS)


def recorded(on=connection):
    return set(MigrationRecorder(on).applied_migrations())


def record_exactly(pairs, on=connection):
    recorder = MigrationRecorder(on)
    recorder.migration_qs.all().delete()
    for app, name in sorted(pairs):
        recorder.record_applied(app, name)


class ResetListTests(SimpleTestCase):
    def test_the_reset_list_is_the_code_migrations_at_the_reset(self):
        self.assertLessEqual(RESET_PAIRS, schema.code_migrations())
        self.assertEqual(len(RESET_PAIRS), 37)

    def test_migrations_added_after_reset_stay_in_later_pairs(self):
        inventory = {
            ("cya_inventory", "0001_initial"),
            ("cya_inventory", "0002_database_rules"),
        }
        self.assertTrue(inventory <= LATER_PAIRS)
        self.assertFalse(inventory & RESET_PAIRS)

    def test_the_old_chain_shares_only_the_initial_migrations_with_the_reset(self):
        self.assertEqual(len(OLD_PAIRS), 199)
        self.assertEqual({name for _app, name in OLD_PAIRS & RESET_PAIRS}, {"0001_initial"})
        self.assertFalse(OLD_ONLY & schema.code_migrations())

    def test_the_project_migrate_command_is_the_one_django_runs(self):
        self.assertEqual(get_commands()["migrate"], "cya.routing")

    def test_refusal_accepts_a_new_or_complete_record_and_names_a_partial_one(self):
        # The synthetic copy checks its source with this before writing anything.
        self.assertIsNone(refusal("x", set()))
        self.assertIsNone(refusal("x", set(RESET_PAIRS)))
        self.assertIsNone(refusal("x", set(OLD_PAIRS)))
        partial = {("cya_routing", "0021_zone_change_notice")}
        self.assertIn("x records 1 of the 199 migrations", refusal("x", partial))
        self.assertIn("also 1 other", refusal("x", OLD_PAIRS | {("cya_seals", "0099_x")}))


class SwitchRecordTests(TestCase):
    """Each test rewrites the test agency database's record; the test's transaction undoes it."""

    def test_a_record_of_the_reset_migrations_is_left_alone(self):
        before = recorded()
        self.assertLessEqual(RESET_PAIRS, before)
        self.assertIsNone(switch_record(connection))
        self.assertEqual(recorded(), before)

    def test_a_complete_old_chain_record_becomes_the_reset_record(self):
        record_exactly(OLD_PAIRS)
        done = switch_record(connection)
        self.assertIn("replaced the record of the 199 migrations", done)
        self.assertEqual(recorded(), RESET_PAIRS)
        self.assertIsNone(switch_record(connection))  # a second run finds nothing to do

    def test_a_dry_run_says_what_it_would_do_and_changes_nothing(self):
        record_exactly(OLD_PAIRS)
        self.assertIn("migrate will replace them", switch_record(connection, dry_run=True))
        self.assertEqual(recorded(), OLD_PAIRS)

    def test_a_record_that_stops_early_in_the_old_chain_is_refused_unchanged(self):
        last = max(pair for pair in OLD_ONLY if pair[0] == "cya_routing")
        record_exactly(OLD_PAIRS - {last})
        with self.assertRaisesRegex(CommandError, f"first missing is cya_routing {last[1]}"):
            switch_record(connection)
        self.assertEqual(recorded(), OLD_PAIRS - {last})

    def test_a_record_with_a_migration_in_neither_list_is_refused_unchanged(self):
        stray = ("cya_routing", "0099_unknown")
        record_exactly(OLD_PAIRS | {stray})
        with self.assertRaisesRegex(CommandError, "also 1 other"):
            switch_record(connection)
        self.assertEqual(recorded(), OLD_PAIRS | {stray})

    def test_initial_migrations_alone_over_their_own_tables_are_accepted(self):
        # A new database part way through its migrate: no rules recorded yet, tables as built.
        record_exactly(RESET_PAIRS - RULES_PAIRS)
        live = migration_reset._live_columns(connection)
        # The test database has every migration's columns, but this record models a database
        # part way through the initial migrations. 0004 and 0005 (vehicle_related, #535) add
        # these columns after the reset state, and seals 0004 (#608) adds
        # seal_event.audit_selection_id.
        live["deficiency_category"].discard("active")
        live["deficiency_category"].discard("vehicle_related")
        live["seal_event"].discard("audit_selection_id")
        # Notifications 0003 (#602) adds the digest frequency and the digest due time.
        live["notification_pref"].discard("frequency")
        live["notification_outbox"].discard("digest_due_at")
        with mock.patch.object(migration_reset, "_live_columns", return_value=live):
            self.assertIsNone(switch_record(connection))
        self.assertEqual(recorded(), RESET_PAIRS - RULES_PAIRS)

    def test_initial_migrations_alone_over_other_tables_are_refused_unchanged(self):
        # The same record over an old chain's first tables: a column the reset builds is missing.
        record_exactly(RESET_PAIRS - RULES_PAIRS)
        live = migration_reset._live_columns(connection)
        live["organization"].discard("station_zone")
        with (
            mock.patch.object(migration_reset, "_live_columns", return_value=live),
            self.assertRaisesRegex(CommandError, "table organization does not match"),
        ):
            switch_record(connection)
        self.assertEqual(recorded(), RESET_PAIRS - RULES_PAIRS)

    def test_a_switched_record_is_current_for_the_schema_check(self):
        # TEN-11 compares the code's migrations with the agency's record (issue #392): the old
        # chain's record is behind, and the switched one is current.
        record_exactly(OLD_PAIRS)
        self.assertTrue(schema.schema_behind(frozenset(recorded())))
        switch_record(connection)
        # Behind only by the migrations added after the reset, which migrate applies next.
        self.assertEqual(schema.schema_behind(frozenset(recorded())), bool(LATER_PAIRS))
        record_exactly(recorded() | LATER_PAIRS)
        self.assertFalse(schema.schema_behind(frozenset(recorded())))


class MigrateCommandTests(TestCase):
    """The project's migrate on the routing database, whose record each test rewrites."""

    databases = {"default", "routing"}

    def setUp(self):
        self.routing = connections["routing"]
        record_exactly(OLD_PAIRS, on=self.routing)

    def migrate(self, **options):
        out = StringIO()
        call_command("migrate", database="routing", stdout=out, verbosity=1, **options)
        return out.getvalue()

    def test_plan_says_what_it_would_do_and_plans_nothing_from_the_old_record(self):
        out = self.migrate(plan=True)
        self.assertIn("migrate will replace them with the 37 reset migrations", out)
        self.assertNotIn("Planned operations", out)
        self.assertEqual(recorded(self.routing), OLD_PAIRS)

    def test_check_reports_the_pending_move_and_changes_nothing(self):
        with self.assertRaises(SystemExit) as caught:
            self.migrate(check_unapplied=True)
        self.assertEqual(caught.exception.code, 1)
        self.assertEqual(recorded(self.routing), OLD_PAIRS)

    def test_plan_after_the_move_applies_only_the_later_migrations(self):
        switch_record(self.routing)
        out = self.migrate(plan=True)
        self.assertNotIn("migrate will replace", out)
        planned = {line.strip() for line in out.splitlines() if line.startswith("cya_")}
        self.assertEqual(planned, {f"{app}.{name}" for app, name in LATER_PAIRS})
        # Once those are applied, nothing is left.
        record_exactly(recorded(self.routing) | LATER_PAIRS, on=self.routing)
        self.assertIn("No planned migration operations", self.migrate(plan=True))
        self.migrate(check_unapplied=True)  # exits 0: nothing to apply

    def test_a_refused_record_stops_migrate_before_django_plans(self):
        record_exactly(OLD_PAIRS - {max(OLD_ONLY)}, on=self.routing)
        with self.assertRaisesRegex(CommandError, "the first missing is"):
            self.migrate(plan=True)


class ReverseGuardTests(TestCase):
    """Each app's rules migration refuses to be reversed while the app holds rows (issue #501)."""

    databases = {"default", "routing"}

    def test_every_app_migrates_through_its_rules_migration_and_that_ends_with_the_guard(self):
        loader = MigrationLoader(None, ignore_no_migrations=True)
        leaves = {pair for pair in loader.graph.leaf_nodes() if pair[0].startswith("cya_")}
        self.assertEqual({app for app, _ in leaves}, {app for app, _ in RULES_PAIRS})
        # A migration added after the reset (the first: cya_routing 0003, issue #506) comes
        # after its app's rules migration, never beside it.
        for leaf in sorted(leaves):
            (rules,) = [pair for pair in RULES_PAIRS if pair[0] == leaf[0]]
            with self.subTest(leaf=leaf):
                self.assertIn(rules, loader.graph.forwards_plan(leaf))
        for pair in sorted(RULES_PAIRS):
            last = loader.graph.nodes[pair].operations[-1]
            with self.subTest(pair):
                self.assertEqual(last.reverse_code.__name__, "refuse_reverse_with_rows")

    def rules(self, app):
        (pair,) = [pair for pair in RULES_PAIRS if pair[0] == app]
        return importlib.import_module(f"cya.{app[4:]}.migrations.{pair[1]}")

    def guard(self, app):
        return self.rules(app).refuse_reverse_with_rows

    def test_the_guard_refuses_while_the_app_holds_rows(self):
        # The routing rules migration's own seed: the contact-ticket retention periods.
        editor = SimpleNamespace(connection=connections["routing"])
        self.rules("cya_routing").seed_retention(django_apps, editor)
        with self.assertRaisesRegex(RuntimeError, "cannot reverse cya_routing while"):
            self.guard("cya_routing")(django_apps, editor)

    def test_the_guard_allows_an_app_with_no_rows(self):
        editor = SimpleNamespace(connection=connection)
        models = django_apps.get_app_config("cya_paper").get_models(include_auto_created=True)
        self.assertFalse(any(model.objects.exists() for model in models))
        self.guard("cya_paper")(django_apps, editor)
