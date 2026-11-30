"""check_obligation_link keeps only its organization-pair foreign keys (issue #278 option B pilot)."""

from importlib import import_module

from django.db import DatabaseError, connection
from django.test import TransactionTestCase

pilot = import_module("cya.checks.migrations.0024_link_drop_single_column_fks")
TABLE = pilot.TABLE
COLUMNS = tuple(pilot.SINGLE_COLUMN_KEYS)


def foreign_keys():
    """{constraint name: (columns...)} for TABLE."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT CONSTRAINT_NAME, GROUP_CONCAT(COLUMN_NAME ORDER BY ORDINAL_POSITION) "
            "FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = %s AND REFERENCED_TABLE_NAME IS NOT NULL GROUP BY CONSTRAINT_NAME",
            [TABLE],
        )
        return {name: tuple(columns.split(",")) for name, columns in cursor.fetchall()}


def indexes():
    """{index name: (columns...)} for TABLE."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT INDEX_NAME, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) "
            "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = %s GROUP BY INDEX_NAME",
            [TABLE],
        )
        return {name: tuple(columns.split(",")) for name, columns in cursor.fetchall()}


class LinkReferenceKeyTests(TransactionTestCase):
    def assert_pilot_shape(self):
        keys, idx = foreign_keys(), indexes()
        for column in COLUMNS:
            self.assertNotIn((column,), keys.values(), f"single-column key on {column}")
            self.assertNotIn((column,), idx.values(), f"single-column index on {column}")
            # Still enforced by the organization-pair key, with an index that leads with it.
            self.assertIn(("organization_id", column), keys.values(), column)
            self.assertIn(("organization_id", column), idx.values(), column)

    def test_only_organization_pair_keys_reference_the_four_columns(self):
        self.assert_pilot_shape()
        # check_id keeps its own key, served by the unique (check_id, ...) indexes.
        self.assertIn(("check_id",), foreign_keys().values())

    def test_unexpected_schema_is_refused_before_any_key_is_dropped(self):
        # Drift: a second single-column index on one column. The migration must refuse before
        # dropping anything, so that the schema is unchanged and the run can be retried.
        with connection.schema_editor() as editor:
            pilot.restore_single_column_keys(None, editor)
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE `{TABLE}` ADD INDEX `cya_278_drift` (`obligation_id`)")
        before = foreign_keys()
        try:
            with connection.schema_editor() as editor:
                with self.assertRaisesRegex(RuntimeError, "expected one single-column index"):
                    pilot.drop_single_column_keys(None, editor)
            self.assertEqual(foreign_keys(), before, "no foreign key was dropped")
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f"ALTER TABLE `{TABLE}` DROP INDEX `cya_278_drift`")
            with connection.schema_editor() as editor:
                pilot.drop_single_column_keys(None, editor)
        self.assert_pilot_shape()

    def test_key_to_an_unexpected_parent_is_refused_before_any_key_is_dropped(self):
        # Drift: obligation_id's one single-column key references the wrong parent. The count is
        # right, so only the referenced-table check can refuse it.
        name, _parent = pilot.SINGLE_COLUMN_KEYS["obligation_id"]
        with connection.schema_editor() as editor:
            pilot.restore_single_column_keys(None, editor)
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE `{TABLE}` DROP FOREIGN KEY `{name}`")
            cursor.execute(
                f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `cya_278_drift_fk` "
                "FOREIGN KEY (`obligation_id`) REFERENCES `command_receipt` (`id`)"
            )
        before = foreign_keys()
        try:
            with connection.schema_editor() as editor:
                with self.assertRaisesRegex(RuntimeError, "to reference obligation.id"):
                    pilot.drop_single_column_keys(None, editor)
            self.assertEqual(foreign_keys(), before, "no foreign key was dropped")
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f"ALTER TABLE `{TABLE}` DROP FOREIGN KEY `cya_278_drift_fk`")
                cursor.execute(
                    f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `{name}` "
                    "FOREIGN KEY (`obligation_id`) REFERENCES `obligation` (`id`)"
                )
            with connection.schema_editor() as editor:
                pilot.drop_single_column_keys(None, editor)
        self.assert_pilot_shape()

    def test_a_failed_drop_changes_nothing_and_can_be_retried(self):
        # The keys and indexes are dropped in one ALTER. Make that statement fail on its last
        # clause (an index that does not exist): no key may be gone, so a retry passes the
        # preflight and completes.
        with connection.schema_editor() as editor:
            pilot.restore_single_column_keys(None, editor)
        before = foreign_keys()
        real = pilot._single_column_indexes

        def one_missing(cursor, column):
            found = real(cursor, column)
            return ["cya_278_missing"] if column == "shared_rule_id" else found

        pilot._single_column_indexes = one_missing
        try:
            with connection.schema_editor() as editor:
                with self.assertRaises(DatabaseError):
                    pilot.drop_single_column_keys(None, editor)
        finally:
            pilot._single_column_indexes = real
        self.assertEqual(foreign_keys(), before, "no foreign key was dropped")
        with connection.schema_editor() as editor:
            pilot.drop_single_column_keys(None, editor)
        self.assert_pilot_shape()

    def test_migration_reverses_and_reapplies(self):
        with connection.schema_editor() as editor:
            pilot.restore_single_column_keys(None, editor)
        keys, idx = foreign_keys(), indexes()
        for column, (name, _parent) in pilot.SINGLE_COLUMN_KEYS.items():
            self.assertEqual(keys.get(name), (column,))
            self.assertEqual(idx.get(name), (column,))
        with connection.schema_editor() as editor:
            pilot.drop_single_column_keys(None, editor)
        self.assert_pilot_shape()
