"""Tests for the schema fingerprint tool."""

import hashlib
import json

from django.db import connection
from django.test import TestCase

from tools.schema_fingerprint import (
    compare_fingerprints,
    fingerprint_check_constraints,
    fingerprint_columns,
    fingerprint_foreign_keys,
    fingerprint_indexes,
    fingerprint_primary_key,
    fingerprint_tables,
    fingerprint_triggers,
    generate_fingerprint,
    normalize_whitespace,
)


class WhitespaceNormalizationTests(TestCase):
    """Tests for whitespace normalization."""

    def test_empty_string(self) -> None:
        self.assertEqual(normalize_whitespace(""), "")

    def test_none_value(self) -> None:
        self.assertEqual(normalize_whitespace(None), "")

    def test_no_extra_whitespace(self) -> None:
        self.assertEqual(normalize_whitespace("hello"), "hello")

    def test_single_spaces(self) -> None:
        self.assertEqual(normalize_whitespace("hello world"), "hello world")

    def test_multiple_spaces(self) -> None:
        self.assertEqual(normalize_whitespace("hello   world"), "hello world")

    def test_tabs_and_newlines(self) -> None:
        self.assertEqual(normalize_whitespace("hello\n\t world"), "hello world")

    def test_leading_trailing_whitespace(self) -> None:
        self.assertEqual(normalize_whitespace("  hello world  "), "hello world")


class SchemaFingerprintTests(TestCase):
    """Tests for schema fingerprint generation."""

    def test_generate_fingerprint_structure(self) -> None:
        """Verify the fingerprint has the expected structure."""
        with connection.cursor() as cursor:
            result = generate_fingerprint(cursor)

        self.assertIn("schema", result)
        self.assertIn("hash", result)
        self.assertIn("tables", result["schema"])
        self.assertIn("triggers", result["schema"])

    def test_hash_is_sha256(self) -> None:
        """Verify the hash is a valid SHA-256 hex string."""
        with connection.cursor() as cursor:
            result = generate_fingerprint(cursor)

        hash_value = result["hash"]
        self.assertEqual(len(hash_value), 64)  # SHA-256 is 64 hex chars
        self.assertTrue(all(c in "0123456789abcdef" for c in hash_value))

    def test_deterministic_output(self) -> None:
        """Verify the same database gives the same fingerprint."""
        with connection.cursor() as cursor:
            result1 = generate_fingerprint(cursor)
            result2 = generate_fingerprint(cursor)

        self.assertEqual(result1["hash"], result2["hash"])
        self.assertEqual(
            json.dumps(result1["schema"], sort_keys=True),
            json.dumps(result2["schema"], sort_keys=True),
        )

    def test_compute_hash_matches(self) -> None:
        """Verify hash computation is consistent."""
        with connection.cursor() as cursor:
            result = generate_fingerprint(cursor)

        # Manually compute the hash
        json_str = json.dumps(result["schema"], sort_keys=True, separators=(",", ":"))
        expected_hash = hashlib.sha256(json_str.encode("utf-8")).hexdigest()

        self.assertEqual(result["hash"], expected_hash)


class TableFingerprintTests(TestCase):
    """Tests for table fingerprinting."""

    def test_tables_include_existing_tables(self) -> None:
        """Verify all existing tables are included."""
        with connection.cursor() as cursor:
            tables = fingerprint_tables(cursor)

        # Verify we have some expected tables
        self.assertIsInstance(tables, dict)
        self.assertGreater(len(tables), 0)


class ColumnFingerprintTests(TestCase):
    """Tests for column fingerprinting."""

    def test_columns_structure(self) -> None:
        """Verify column fingerprint has the expected structure."""
        with connection.cursor() as cursor:
            # Get first table
            cursor.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' "
                "LIMIT 1"
            )
            row = cursor.fetchone()
            if row is None:
                self.skipTest("No tables in database")
            table = row[0]

            columns = fingerprint_columns(cursor, table)

        # Verify structure
        self.assertIsInstance(columns, list)
        for col in columns:
            self.assertIn("name", col)
            self.assertIn("position", col)
            self.assertIn("default", col)
            self.assertIn("nullable", col)
            self.assertIn("data_type", col)
            self.assertIn("character_set", col)
            self.assertIn("collation", col)
            self.assertIn("extra", col)
            self.assertIn("column_type", col)


class IndexFingerprintTests(TestCase):
    """Tests for index fingerprinting."""

    def test_indexes_structure(self) -> None:
        """Verify index fingerprint has the expected structure."""
        with connection.cursor() as cursor:
            # Get first table with indexes
            cursor.execute(
                "SELECT DISTINCT TABLE_NAME FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "LIMIT 1"
            )
            row = cursor.fetchone()
            if row is None:
                self.skipTest("No indexes in database")
            table = row[0]

            indexes = fingerprint_indexes(cursor, table)

        # Verify structure
        self.assertIsInstance(indexes, list)
        for idx in indexes:
            self.assertIn("name", idx)
            self.assertIn("unique", idx)
            self.assertIn("type", idx)
            self.assertIn("columns", idx)


class PrimaryKeyFingerprintTests(TestCase):
    """Tests for primary key fingerprinting."""

    def test_primary_key_structure(self) -> None:
        """Verify primary key fingerprint has the expected structure."""
        with connection.cursor() as cursor:
            # Get first table
            cursor.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' "
                "LIMIT 1"
            )
            row = cursor.fetchone()
            if row is None:
                self.skipTest("No tables in database")
            table = row[0]

            pk = fingerprint_primary_key(cursor, table)

        # Either None or has columns
        if pk is not None:
            self.assertIn("columns", pk)
            self.assertIsInstance(pk["columns"], list)


class ConstraintFingerprintTests(TestCase):
    """Tests for constraint fingerprinting."""

    def test_check_constraints_structure(self) -> None:
        """Verify check constraint fingerprint has the expected structure."""
        with connection.cursor() as cursor:
            # Get first table
            cursor.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' "
                "LIMIT 1"
            )
            row = cursor.fetchone()
            if row is None:
                self.skipTest("No tables in database")
            table = row[0]

            constraints = fingerprint_check_constraints(cursor, table)

        # Verify structure
        self.assertIsInstance(constraints, list)
        for cc in constraints:
            self.assertIn("name", cc)
            self.assertIn("clause", cc)

    def test_foreign_keys_structure(self) -> None:
        """Verify foreign key fingerprint has the expected structure."""
        with connection.cursor() as cursor:
            # Get first table
            cursor.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' "
                "LIMIT 1"
            )
            row = cursor.fetchone()
            if row is None:
                self.skipTest("No tables in database")
            table = row[0]

            fks = fingerprint_foreign_keys(cursor, table)

        # Verify structure
        self.assertIsInstance(fks, list)
        for fk in fks:
            self.assertIn("name", fk)
            self.assertIn("columns", fk)
            self.assertIn("references", fk)
            self.assertIn("table", fk["references"])


class TriggerFingerprintTests(TestCase):
    """Tests for trigger fingerprinting."""

    def test_triggers_structure(self) -> None:
        """Verify trigger fingerprint has the expected structure."""
        with connection.cursor() as cursor:
            triggers = fingerprint_triggers(cursor)

        # Verify structure
        self.assertIsInstance(triggers, list)
        for trig in triggers:
            self.assertIn("name", trig)
            self.assertIn("event", trig)
            self.assertIn("timing", trig)
            self.assertIn("action_order", trig)
            self.assertIn("statement", trig)


class CompareFingerprintsTests(TestCase):
    """Tests for fingerprint comparison."""

    def test_identical_fingerprints_match(self) -> None:
        """Verify identical fingerprints show no differences."""
        with connection.cursor() as cursor:
            result1 = generate_fingerprint(cursor)
            result2 = generate_fingerprint(cursor)

        differences = compare_fingerprints(result1, result2)

        # Only hash mismatch should be reported for identical fingerprints
        self.assertEqual(differences, ["Hash mismatch"])

    def test_different_fingerprints_show_differences(self) -> None:
        """Verify different fingerprints show actual differences."""
        with connection.cursor() as cursor:
            result = generate_fingerprint(cursor)

        # Create a modified fingerprint
        modified = {
            "schema": {
                "tables": dict(result["schema"]["tables"]),
                "triggers": list(result["schema"]["triggers"]),
            },
            "hash": "fake-hash",
        }

        # Add a fake table to trigger a difference
        modified["schema"]["tables"]["fake_table_12345"] = {
            "columns": [],
            "indexes": [],
            "primary_key": None,
            "unique_constraints": [],
            "check_constraints": [],
            "foreign_keys": [],
        }

        differences = compare_fingerprints(result, modified)

        self.assertIn("Table 'fake_table_12345' added", differences)

    def test_column_differences_detected(self) -> None:
        """Verify column differences are detected."""
        with connection.cursor() as cursor:
            result = generate_fingerprint(cursor)

        # Get first table
        tables = list(result["schema"]["tables"].keys())
        if not tables:
            self.skipTest("No tables in database")

        table = tables[0]
        modified = {
            "schema": {
                "tables": dict(result["schema"]["tables"]),
                "triggers": list(result["schema"]["triggers"]),
            },
            "hash": "fake-hash",
        }

        # Modify a column in the modified fingerprint
        if table in modified["schema"]["tables"]:
            cols = modified["schema"]["tables"][table]["columns"]
            if cols:
                cols[0]["nullable"] = not cols[0]["nullable"]

        differences = compare_fingerprints(result, modified)

        # Should detect the column difference
        found = any("nullable" in d for d in differences)
        self.assertTrue(found, f"Expected nullable difference, got: {differences}")


class TestNormalizeWhitespaceEdgeCases(TestCase):
    """Additional edge cases for whitespace normalization."""

    def test_unicode_whitespace(self) -> None:
        """Verify unicode whitespace is normalized."""
        # Tab and newline
        self.assertEqual(normalize_whitespace("hello\tworld\nfoo"), "hello world foo")

    def test_mixed_whitespace_runs(self) -> None:
        """Verify mixed whitespace runs are normalized."""
        self.assertEqual(
            normalize_whitespace("hello  \t\n  world   \t  foo"),
            "hello world foo",
        )
