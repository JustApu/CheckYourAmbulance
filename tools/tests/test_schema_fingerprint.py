"""Offline tests for pure schema fingerprint transformations."""

import copy
import hashlib
import json
import unittest

from tools.schema_fingerprint import (
    compare_fingerprints,
    compute_hash,
    fingerprint_check_constraints,
    fingerprint_columns,
    fingerprint_foreign_keys,
    fingerprint_indexes,
    fingerprint_primary_key,
    fingerprint_triggers,
    fingerprint_unique_constraints,
    generate_fingerprint,
    normalize_whitespace,
)


def column_rows():
    return [
        {
            "table_name": "widget",
            "column_name": "id",
            "ordinal_position": 1,
            "column_default": None,
            "is_nullable": "NO",
            "data_type": "int",
            "character_set_name": None,
            "collation_name": None,
            "extra": "auto_increment",
            "column_type": "int(11)",
        },
        {
            "table_name": "widget",
            "column_name": "name",
            "ordinal_position": 2,
            "column_default": "unknown",
            "is_nullable": "YES",
            "data_type": "varchar",
            "character_set_name": "utf8mb4",
            "collation_name": "utf8mb4_bin",
            "extra": "",
            "column_type": "varchar(80)",
        },
    ]


def row_groups():
    return {
        "tables": [{"table_name": "widget"}, {"table_name": "gadget"}],
        "columns": [
            *column_rows(),
            {
                "table_name": "gadget",
                "column_name": "id",
                "ordinal_position": 1,
                "column_default": None,
                "is_nullable": "NO",
                "data_type": "int",
                "character_set_name": None,
                "collation_name": None,
                "extra": "",
                "column_type": "int(11)",
            },
        ],
        "indexes": [
            {
                "table_name": "widget",
                "index_name": "PRIMARY",
                "non_unique": 0,
                "index_type": "BTREE",
                "column_name": "id",
                "sub_part": None,
                "seq_in_index": 1,
            },
            {
                "table_name": "widget",
                "index_name": "widget_name_idx",
                "non_unique": 1,
                "index_type": "BTREE",
                "column_name": "name",
                "sub_part": None,
                "seq_in_index": 1,
            },
        ],
        "primary_keys": [
            {
                "table_name": "widget",
                "column_name": "id",
                "ordinal_position": 1,
            }
        ],
        "unique_constraints": [
            {
                "table_name": "widget",
                "constraint_name": "widget_name_unique",
                "column_name": "name",
                "ordinal_position": 1,
            }
        ],
        "check_constraints": [
            {
                "table_name": "widget",
                "constraint_name": "widget_name_check",
                "check_clause": "char_length(`name`) > 2",
            }
        ],
        "foreign_keys": [
            {
                "table_name": "widget",
                "constraint_name": "widget_gadget_fk",
                "column_name": "id",
                "referenced_table_name": "gadget",
                "referenced_column_name": "id",
                "ordinal_position": 1,
            }
        ],
        "triggers": [
            {
                "trigger_name": "widget_bi",
                "event_object_table": "widget",
                "event_manipulation": "INSERT",
                "action_timing": "BEFORE",
                "action_order": 1,
                "action_statement": "SET @value = 1",
            }
        ],
    }


class NormalizeWhitespaceTests(unittest.TestCase):
    def test_collapses_and_trims(self):
        self.assertEqual(normalize_whitespace("  hello\n\t world  "), "hello world")
        self.assertEqual(normalize_whitespace(None), "")


class FingerprintTransformationTests(unittest.TestCase):
    def test_columns(self):
        columns = fingerprint_columns(column_rows())
        self.assertEqual([column["name"] for column in columns], ["id", "name"])
        self.assertEqual(columns[1]["collation"], "utf8mb4_bin")
        self.assertEqual(columns[1]["default"], "unknown")

    def test_indexes(self):
        indexes = fingerprint_indexes(row_groups()["indexes"])
        self.assertEqual(
            [index["name"] for index in indexes],
            ["PRIMARY", "widget_name_idx"],
        )
        self.assertEqual(indexes[1]["columns"][0]["name"], "name")

    def test_primary_unique_check_and_foreign_keys(self):
        rows = row_groups()
        self.assertEqual(
            fingerprint_primary_key(rows["primary_keys"]),
            {"columns": ["id"]},
        )
        self.assertEqual(
            fingerprint_unique_constraints(rows["unique_constraints"]),
            [{"name": "widget_name_unique", "columns": ["name"]}],
        )
        self.assertEqual(
            fingerprint_check_constraints(rows["check_constraints"]),
            [{"name": "widget_name_check", "clause": "char_length(`name`) > 2"}],
        )
        self.assertEqual(
            fingerprint_foreign_keys(rows["foreign_keys"]),
            [
                {
                    "name": "widget_gadget_fk",
                    "columns": ["id"],
                    "references": {
                        "table": "gadget",
                        "columns": ["id"],
                        "on_update": None,
                        "on_delete": None,
                        "match": None,
                    },
                }
            ],
        )

    def test_triggers(self):
        rows = row_groups()
        triggers = fingerprint_triggers(rows["triggers"])
        self.assertEqual(triggers[0]["table"], "widget")
        self.assertEqual(triggers[0]["statement"], "SET @value = 1")


class FingerprintGenerationTests(unittest.TestCase):
    def test_generation_is_deterministic_and_hashed(self):
        first = generate_fingerprint(row_groups())
        second = generate_fingerprint(row_groups())
        self.assertEqual(first, second)
        self.assertEqual(first["hash"], compute_hash(first["schema"]))
        canonical = json.dumps(first["schema"], sort_keys=True, separators=(",", ":"))
        self.assertEqual(
            first["hash"],
            hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(compare_fingerprints(first, second), [])

    def test_column_order_does_not_change_the_fingerprint(self):
        reordered = row_groups()
        reordered["columns"] = [dict(row) for row in reversed(reordered["columns"])]
        for position, row in enumerate(reordered["columns"], start=1):
            row["ordinal_position"] = position

        first = generate_fingerprint(row_groups())
        second = generate_fingerprint(reordered)

        self.assertEqual(first["hash"], second["hash"])
        self.assertEqual(compare_fingerprints(first, second), [])


class CompareFingerprintTests(unittest.TestCase):
    def setUp(self):
        self.original = generate_fingerprint(row_groups())

    def modified(self):
        return copy.deepcopy(self.original)

    def test_column_collation_change_is_named(self):
        changed = self.modified()
        changed["schema"]["tables"]["widget"]["columns"][1]["collation"] = "utf8mb4_unicode_ci"
        differences = compare_fingerprints(self.original, changed)
        self.assertTrue(
            any(
                "Column 'widget.name.collation' changed" in difference for difference in differences
            )
        )

    def test_index_column_change_is_named(self):
        changed = self.modified()
        changed["schema"]["tables"]["widget"]["indexes"][1]["columns"] = [
            {"name": "id", "sub_part": None, "sequence": 1}
        ]
        differences = compare_fingerprints(self.original, changed)
        self.assertTrue(
            any(
                "Index 'widget.widget_name_idx.columns' changed" in difference
                for difference in differences
            )
        )

    def test_check_foreign_key_and_trigger_changes_are_named(self):
        changed = self.modified()
        table = changed["schema"]["tables"]["widget"]
        table["check_constraints"][0]["clause"] = "char_length(`name`) > 5"
        table["foreign_keys"][0]["references"]["columns"] = ["other_id"]
        changed["schema"]["triggers"][0]["action_order"] = 2
        differences = compare_fingerprints(self.original, changed)
        self.assertTrue(
            any(
                "Check constraint 'widget.widget_name_check' clause changed" in difference
                for difference in differences
            )
        )
        self.assertTrue(
            any(
                "Foreign key 'widget.widget_gadget_fk' references changed" in difference
                for difference in differences
            )
        )
        self.assertTrue(
            any(
                "Trigger 'widget_bi.action_order' changed" in difference
                for difference in differences
            )
        )

    def test_added_table_is_named(self):
        changed = self.modified()
        changed["schema"]["tables"]["new_table"] = {
            "columns": [],
            "indexes": [],
            "primary_key": None,
            "unique_constraints": [],
            "check_constraints": [],
            "foreign_keys": [],
        }
        self.assertIn("Table 'new_table' added", compare_fingerprints(self.original, changed))


if __name__ == "__main__":
    unittest.main()
