"""Moving a database's migration record from the old chain to the reset migrations (issue #501)."""

from django.core.management import get_commands
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import SimpleTestCase, TestCase

from cya.routing import schema
from cya.routing.migration_reset import OLD_ONLY, OLD_PAIRS, RESET_PAIRS, switch_record


def recorded():
    return set(MigrationRecorder(connection).applied_migrations())


def record_exactly(pairs):
    recorder = MigrationRecorder(connection)
    recorder.migration_qs.all().delete()
    for app, name in sorted(pairs):
        recorder.record_applied(app, name)


class ResetListTests(SimpleTestCase):
    def test_the_reset_list_is_the_code_migrations_at_the_reset(self):
        self.assertLessEqual(RESET_PAIRS, schema.code_migrations())
        self.assertEqual(len(RESET_PAIRS), 37)

    def test_the_old_chain_shares_only_the_initial_migrations_with_the_reset(self):
        self.assertEqual(len(OLD_PAIRS), 199)
        self.assertEqual({name for _app, name in OLD_PAIRS & RESET_PAIRS}, {"0001_initial"})
        self.assertFalse(OLD_ONLY & schema.code_migrations())

    def test_the_project_migrate_command_is_the_one_django_runs(self):
        self.assertEqual(get_commands()["migrate"], "cya.routing")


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

    def test_a_switched_record_is_current_for_the_schema_check(self):
        # TEN-11 compares the code's migrations with the agency's record (issue #392): the old
        # chain's record is behind, and the switched one is current.
        record_exactly(OLD_PAIRS)
        self.assertTrue(schema.schema_behind(frozenset(recorded())))
        switch_record(connection)
        self.assertFalse(schema.schema_behind(frozenset(recorded())))
