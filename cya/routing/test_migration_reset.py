"""What remains of the issue #501 reset: recognizing its old chain, and the reverse guards.

Moving a record is tested in cya.tests.test_later_reset (issue #720).
"""

import importlib
from types import SimpleNamespace
from unittest import mock

from django.apps import apps as django_apps
from django.core.management import get_commands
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
    switch_record,
)

# Reset rules are frozen in RESET_PAIRS; this live inventory also covers later apps.
RULES_PAIRS = frozenset(pair for pair in schema.code_migrations() if "database_rules" in pair[1])


def recorded(on=connection):
    return set(MigrationRecorder(on).applied_migrations())


def record_exactly(pairs, on=connection):
    recorder = MigrationRecorder(on)
    recorder.migration_qs.all().delete()
    for app, name in sorted(pairs):
        recorder.record_applied(app, name)


class ResetListTests(SimpleTestCase):
    def test_the_reset_list_is_the_code_migrations_at_the_reset(self):
        # Issue #720 replaced those of cya_deficiencies.
        self.assertEqual(len(RESET_PAIRS), 37)
        self.assertEqual(
            {app for app, _name in RESET_PAIRS - schema.code_migrations()}, {"cya_deficiencies"}
        )

    def test_the_old_chain_shares_only_the_initial_migrations_with_the_reset(self):
        self.assertEqual(len(OLD_PAIRS), 199)
        self.assertEqual({name for _app, name in OLD_PAIRS & RESET_PAIRS}, {"0001_initial"})
        self.assertFalse(OLD_ONLY & schema.code_migrations())

    def test_the_project_migrate_command_is_the_one_django_runs(self):
        self.assertEqual(get_commands()["migrate"], "cya.routing")


# Issue #501's initial migrations, without those issue #720 replaced.
INITIAL_ONLY = frozenset(
    pair for pair in RESET_PAIRS - RULES_PAIRS if pair[0] != "cya_deficiencies"
)


class InitialOnlyTests(TestCase):
    """Each test rewrites the test agency database's record; the test's transaction undoes it."""

    def test_a_current_record_is_left_alone(self):
        before = recorded()
        self.assertIsNone(switch_record(connection))
        self.assertEqual(recorded(), before)

    def test_initial_migrations_alone_over_their_own_tables_are_accepted(self):
        # A new database part way through its migrate: no rules recorded yet, tables as built.
        record_exactly(INITIAL_ONLY)
        live = migration_reset._live_columns(connection)
        # The test database has every migration's columns, but this record models a database
        # part way through the initial migrations. Seals 0004 (#608) adds
        # seal_event.audit_selection_id after the reset state.
        live["seal_event"].discard("audit_selection_id")
        # Notifications 0003 (#602) adds the digest frequency and the digest due time.
        live["notification_pref"].discard("frequency")
        live["notification_outbox"].discard("digest_due_at")
        # Odometer 0004 (#808) adds the reading that a maintenance reading takes the place of.
        live["odometer_entry"].discard("replaces_entry_id")
        live["engine_hours_entry"].discard("replaces_entry_id")
        # Inventory 0015 (#811) adds shared identity and place fields to both asset tables.
        for column in ("name", "category", "place_kind", "place_vehicle_id", "place_name"):
            live["property_asset"].discard(column)
        for column in ("place_kind", "place_vehicle_id", "place_name"):
            live["property_asset_event"].discard(column)
        # Inspections 0004 and checks 0005 (#837) add the asset that a session or a check is about.
        for column in ("asset_id", "equipment_checklist_id", "equipment_version_id"):
            live["inspection_session"].discard(column)
        for column in (
            "asset_id",
            "asset_item_id",
            "asset_item_version_id",
            "observed_date",
            "place_kind",
            "place_location_id",
            "place_name",
            "place_vehicle_id",
        ):
            live["check_record"].discard(column)
        # Checks 0007, checklists 0005 and kits 0005 (#880) add why a check has no date, and the
        # limits of a measurement.
        live["check_record"].discard("date_reading")
        for table in (
            "checklist_item_def",
            "vehicle_item_requirement_version",
            "kit_definition_item",
        ):
            live[table].discard("measurement_rules")
        # Checklists 0006 and kits 0006 (#885) add who saved a revision.
        for table in ("checklist_version", "kit_definition_version"):
            live[table].discard("saved_by_id")
        # Obligations 0004 (#838) adds the asset that an obligation is about.
        for column in (
            "asset_id",
            "asset_item_id",
            "asset_item_version_id",
            "check_schedule_id",
            "next_opens_at",
        ):
            live["obligation"].discard(column)
        for column in ("asset_id", "asset_item_id"):
            live["obligation_selection"].discard(column)
        with mock.patch.object(migration_reset, "_live_columns", return_value=live):
            self.assertIsNone(switch_record(connection))
        self.assertEqual(recorded(), INITIAL_ONLY)

    def test_initial_migrations_alone_over_other_tables_are_refused_unchanged(self):
        # The same record over an old chain's first tables: a column the reset builds is missing.
        record_exactly(INITIAL_ONLY)
        live = migration_reset._live_columns(connection)
        live["organization"].discard("station_zone")
        with (
            mock.patch.object(migration_reset, "_live_columns", return_value=live),
            self.assertRaisesRegex(CommandError, "table organization does not match"),
        ):
            switch_record(connection)
        self.assertEqual(recorded(), INITIAL_ONLY)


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

    def test_the_links_between_modules_refuse_while_a_linked_table_holds_rows(self):
        editor = SimpleNamespace(connection=connection)
        self.guard("cya_module_links")(django_apps, editor)
        with (
            mock.patch.object(
                self.rules("cya_module_links"),
                "FOREIGN_KEYS",
                [("django_migrations", "synthetic", "")],
            ),
            self.assertRaisesRegex(RuntimeError, "cannot reverse cya_module_links while"),
        ):
            self.guard("cya_module_links")(django_apps, editor)
