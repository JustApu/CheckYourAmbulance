"""MariaDB integration tests for schema fingerprints and the management command."""

import io
import json
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase

from cya.routing.context import use_agency
from cya.routing.management.commands.schema_fingerprint import _collect_rows
from cya.routing.tests import OTHER_AGENCY_ID, OtherAgencyDatabase
from tools.schema_fingerprint import compare_fingerprints, compute_hash, generate_fingerprint

PARENT = "schema_fp_probe_parent"
CHILD = "schema_fp_probe_child"


def fingerprint_now():
    with connection.cursor() as cursor:
        return generate_fingerprint(_collect_rows(cursor))


class SchemaFingerprintMutationTests(TransactionTestCase):
    databases = {"default"}

    def setUp(self):
        self._drop_probe()
        self.addCleanup(self._drop_probe)
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                CREATE TABLE {PARENT} (
                    id INT NOT NULL,
                    code VARCHAR(40) NOT NULL,
                    other_id INT NOT NULL,
                    PRIMARY KEY (id),
                    CONSTRAINT uq_schema_fp_probe_parent_code UNIQUE (code),
                    CONSTRAINT uq_schema_fp_probe_parent_other_id UNIQUE (other_id)
                ) ENGINE=InnoDB
                """
            )
            cursor.execute(
                f"""
                CREATE TABLE {CHILD} (
                    id INT NOT NULL,
                    parent_id INT NOT NULL,
                    name VARCHAR(80) CHARACTER SET utf8mb4
                        COLLATE utf8mb4_bin NOT NULL,
                    n INT NOT NULL,
                    PRIMARY KEY (id),
                    INDEX idx_schema_fp_probe_child_name (name),
                    CONSTRAINT fk_schema_fp_probe_child_parent
                        FOREIGN KEY (parent_id) REFERENCES {PARENT}(id),
                    CONSTRAINT ck_schema_fp_probe_child_n CHECK (n > 0)
                ) ENGINE=InnoDB
                """
            )

    def _drop_probe(self):
        with connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS {CHILD}")
            cursor.execute(f"DROP TABLE IF EXISTS {PARENT}")

    def _assert_change(self, before, after, expected):
        self.assertNotEqual(before["hash"], after["hash"])
        differences = compare_fingerprints(before, after)
        self.assertTrue(
            any(expected in difference for difference in differences),
            differences,
        )

    def test_same_database_fingerprinted_twice_gives_the_same_hash(self):
        self.assertEqual(fingerprint_now()["hash"], fingerprint_now()["hash"])

    def test_column_collation_change_is_named(self):
        before = fingerprint_now()
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                ALTER TABLE {CHILD}
                MODIFY name VARCHAR(80) CHARACTER SET utf8mb4
                COLLATE utf8mb4_unicode_ci NOT NULL
                """
            )
        after = fingerprint_now()
        self._assert_change(
            before,
            after,
            f"Column '{CHILD}.name.collation' changed",
        )

    def test_index_change_is_named(self):
        before = fingerprint_now()
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE INDEX idx_schema_fp_probe_child_n ON {CHILD} (n)")
        after = fingerprint_now()
        self._assert_change(
            before,
            after,
            f"Index '{CHILD}.idx_schema_fp_probe_child_n' added",
        )

    def test_check_clause_change_is_named(self):
        before = fingerprint_now()
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {CHILD} DROP CONSTRAINT ck_schema_fp_probe_child_n")
            cursor.execute(
                f"""
                ALTER TABLE {CHILD}
                ADD CONSTRAINT ck_schema_fp_probe_child_n CHECK (n > 10)
                """
            )
        after = fingerprint_now()
        self._assert_change(
            before,
            after,
            f"Check constraint '{CHILD}.ck_schema_fp_probe_child_n' clause changed",
        )

    def test_foreign_key_change_is_named(self):
        before = fingerprint_now()
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {CHILD} DROP FOREIGN KEY fk_schema_fp_probe_child_parent")
            cursor.execute(
                f"""
                ALTER TABLE {CHILD}
                ADD CONSTRAINT fk_schema_fp_probe_child_parent
                FOREIGN KEY (parent_id) REFERENCES {PARENT}(other_id)
                """
            )
        after = fingerprint_now()
        self._assert_change(
            before,
            after,
            f"Foreign key '{CHILD}.fk_schema_fp_probe_child_parent' references changed",
        )

    def test_foreign_key_action_change_is_named(self):
        before = fingerprint_now()
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {CHILD} DROP FOREIGN KEY fk_schema_fp_probe_child_parent")
            cursor.execute(
                f"""
                ALTER TABLE {CHILD}
                ADD CONSTRAINT fk_schema_fp_probe_child_parent
                FOREIGN KEY (parent_id) REFERENCES {PARENT}(id)
                ON DELETE CASCADE
                """
            )
        after = fingerprint_now()
        self._assert_change(
            before,
            after,
            f"Foreign key '{CHILD}.fk_schema_fp_probe_child_parent' references changed",
        )

    def test_trigger_text_change_is_named(self):
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                CREATE TRIGGER schema_fp_probe_bi BEFORE INSERT ON {CHILD}
                FOR EACH ROW SET @schema_fp_value = 1
                """
            )
        before = fingerprint_now()
        with connection.cursor() as cursor:
            cursor.execute("DROP TRIGGER schema_fp_probe_bi")
            cursor.execute(
                f"""
                CREATE TRIGGER schema_fp_probe_bi BEFORE INSERT ON {CHILD}
                FOR EACH ROW SET @schema_fp_value = 2
                """
            )
        after = fingerprint_now()
        self._assert_change(
            before,
            after,
            "Trigger 'schema_fp_probe_bi.statement' changed",
        )
        before_trigger = {t["name"]: t for t in before["schema"]["triggers"]}
        after_trigger = {t["name"]: t for t in after["schema"]["triggers"]}
        self.assertNotEqual(
            before_trigger["schema_fp_probe_bi"]["statement"],
            after_trigger["schema_fp_probe_bi"]["statement"],
        )

    def test_trigger_order_change_is_named(self):
        with connection.cursor() as cursor:
            for name in ("schema_fp_probe_first", "schema_fp_probe_second"):
                cursor.execute(
                    f"""
                    CREATE TRIGGER {name} BEFORE INSERT ON {CHILD}
                    FOR EACH ROW SET @schema_fp_value = 1
                    """
                )
        before = fingerprint_now()
        before_triggers = {t["name"]: t for t in before["schema"]["triggers"]}
        self.assertEqual(before_triggers["schema_fp_probe_first"]["action_order"], 1)
        self.assertEqual(before_triggers["schema_fp_probe_second"]["action_order"], 2)
        with connection.cursor() as cursor:
            cursor.execute("DROP TRIGGER schema_fp_probe_second")
            cursor.execute("DROP TRIGGER schema_fp_probe_first")
            for name in ("schema_fp_probe_second", "schema_fp_probe_first"):
                cursor.execute(
                    f"""
                    CREATE TRIGGER {name} BEFORE INSERT ON {CHILD}
                    FOR EACH ROW SET @schema_fp_value = 1
                    """
                )
        after = fingerprint_now()
        after_triggers = {t["name"]: t for t in after["schema"]["triggers"]}
        self.assertEqual(after_triggers["schema_fp_probe_second"]["action_order"], 1)
        self.assertEqual(after_triggers["schema_fp_probe_first"]["action_order"], 2)
        self._assert_change(
            before,
            after,
            "Trigger 'schema_fp_probe_first.action_order' changed",
        )
        self._assert_change(
            before,
            after,
            "Trigger 'schema_fp_probe_second.action_order' changed",
        )

    def test_whitespace_only_trigger_change_keeps_the_same_hash(self):
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                CREATE TRIGGER schema_fp_probe_bi BEFORE INSERT ON {CHILD}
                FOR EACH ROW SET @schema_fp_value = 1
                """
            )
        before = fingerprint_now()
        with connection.cursor() as cursor:
            cursor.execute("DROP TRIGGER schema_fp_probe_bi")
            cursor.execute(
                f"""
                CREATE TRIGGER schema_fp_probe_bi BEFORE INSERT ON {CHILD}
                FOR EACH ROW SET  @schema_fp_value  =  1
                """
            )
        after = fingerprint_now()
        self.assertEqual(before["hash"], after["hash"])
        self.assertEqual(compare_fingerprints(before, after), [])


class SchemaFingerprintCommandTests(TransactionTestCase):
    databases = {"default"}

    def call_command_text(self, *args):
        output = io.StringIO()
        call_command("schema_fingerprint", *args, stdout=output)
        return output.getvalue()

    def test_json_compare_round_trip(self):
        raw = self.call_command_text("--json")
        result = json.loads(raw)
        self.assertEqual(result["hash"], compute_hash(result["schema"]))
        with tempfile.TemporaryDirectory(prefix="schema-fingerprint-") as tmp:
            baseline = Path(tmp, "baseline.json")
            baseline.write_text(raw)
            self.assertIn(
                "# Fingerprints match.",
                self.call_command_text("--compare", str(baseline)),
            )

    def test_hash_only_is_deterministic(self):
        self.assertEqual(
            self.call_command_text("--hash-only"),
            self.call_command_text("--hash-only"),
        )


class SchemaFingerprintTargetTests(OtherAgencyDatabase, TransactionTestCase):
    def setUp(self):
        self.register_agencies()

    def call_command_json(self, *args):
        output = io.StringIO()
        call_command("schema_fingerprint", *args, "--json", stdout=output)
        return json.loads(output.getvalue())

    def test_routing_target(self):
        result = self.call_command_json("--routing")
        self.assertIn("routing_agency", result["schema"]["tables"])

    def test_agency_target_reads_that_agency(self):
        with use_agency(OTHER_AGENCY_ID):
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE IF EXISTS schema_fp_other_probe")
                cursor.execute("CREATE TABLE schema_fp_other_probe (id INT PRIMARY KEY)")
        self.addCleanup(self._drop_other_probe)

        result = self.call_command_json("--agency", OTHER_AGENCY_ID)
        self.assertIn("schema_fp_other_probe", result["schema"]["tables"])

    def _drop_other_probe(self):
        with use_agency(OTHER_AGENCY_ID):
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE IF EXISTS schema_fp_other_probe")
