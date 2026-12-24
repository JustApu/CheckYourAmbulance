"""Management command to generate and compare schema fingerprints.

Usage:
  python manage.py schema_fingerprint [alias] [--compare FINGERPRINT_FILE]
  python manage.py schema_fingerprint --agency <agency_id> [--compare FINGERPRINT_FILE]
  python manage.py schema_fingerprint --routing [--compare FINGERPRINT_FILE]

Options:
  alias                 Database alias (default: default)
  --agency <id>         Generate fingerprint for an agency database by agency ID
  --routing             Generate fingerprint for the routing database
  --compare <file>      Compare with a previously saved fingerprint file

Output:
  Prints the fingerprint as sorted JSON and the SHA-256 hash.
  With --compare, reports differences from the saved baseline to the current database.
"""

from __future__ import annotations

import argparse
import json
from contextlib import contextmanager

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.utils import ConnectionDoesNotExist, DatabaseError

from cya.routing.context import use_agency
from cya.routing.models import Agency
from tools.schema_fingerprint import compare_fingerprints, generate_fingerprint

INFORMATION_SCHEMA_QUERIES = {
    "tables": """
        SELECT TABLE_NAME
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'
        ORDER BY TABLE_NAME
    """,
    "columns": """
        SELECT TABLE_NAME, COLUMN_NAME, COLUMN_DEFAULT,
               IS_NULLABLE, DATA_TYPE, CHARACTER_SET_NAME, COLLATION_NAME,
               EXTRA, COLUMN_TYPE
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
        ORDER BY TABLE_NAME, COLUMN_NAME
    """,
    "indexes": """
        SELECT TABLE_NAME, INDEX_NAME, NON_UNIQUE, INDEX_TYPE,
               COLUMN_NAME, SUB_PART, SEQ_IN_INDEX
        FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
        ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX
    """,
    "primary_keys": """
        SELECT TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION
        FROM information_schema.KEY_COLUMN_USAGE
        WHERE TABLE_SCHEMA = DATABASE() AND CONSTRAINT_NAME = 'PRIMARY'
        ORDER BY TABLE_NAME, ORDINAL_POSITION
    """,
    "unique_constraints": """
        SELECT KCU.TABLE_NAME, KCU.CONSTRAINT_NAME, KCU.COLUMN_NAME,
               KCU.ORDINAL_POSITION
        FROM information_schema.TABLE_CONSTRAINTS TCONST
        JOIN information_schema.KEY_COLUMN_USAGE KCU
          ON TCONST.CONSTRAINT_NAME = KCU.CONSTRAINT_NAME
         AND TCONST.TABLE_SCHEMA = KCU.TABLE_SCHEMA
         AND TCONST.TABLE_NAME = KCU.TABLE_NAME
        WHERE TCONST.TABLE_SCHEMA = DATABASE()
          AND TCONST.CONSTRAINT_TYPE = 'UNIQUE'
          AND TCONST.CONSTRAINT_NAME != 'PRIMARY'
        ORDER BY KCU.TABLE_NAME, KCU.CONSTRAINT_NAME, KCU.ORDINAL_POSITION
    """,
    "check_constraints": """
        SELECT TABLE_NAME, CONSTRAINT_NAME, CHECK_CLAUSE
        FROM information_schema.CHECK_CONSTRAINTS
        WHERE CONSTRAINT_SCHEMA = DATABASE()
        ORDER BY TABLE_NAME, CONSTRAINT_NAME
    """,
    "foreign_keys": """
        SELECT KCU.TABLE_NAME, KCU.CONSTRAINT_NAME, KCU.COLUMN_NAME,
               KCU.REFERENCED_TABLE_NAME, KCU.REFERENCED_COLUMN_NAME,
               KCU.ORDINAL_POSITION, RC.UPDATE_RULE, RC.DELETE_RULE,
               RC.MATCH_OPTION
        FROM information_schema.KEY_COLUMN_USAGE KCU
        JOIN information_schema.REFERENTIAL_CONSTRAINTS RC
          ON RC.CONSTRAINT_SCHEMA = KCU.TABLE_SCHEMA
         AND RC.TABLE_NAME = KCU.TABLE_NAME
         AND RC.CONSTRAINT_NAME = KCU.CONSTRAINT_NAME
        WHERE KCU.TABLE_SCHEMA = DATABASE()
          AND KCU.REFERENCED_TABLE_NAME IS NOT NULL
        ORDER BY KCU.TABLE_NAME, KCU.CONSTRAINT_NAME, KCU.ORDINAL_POSITION
    """,
    "triggers": """
        SELECT TRIGGER_NAME, EVENT_OBJECT_TABLE, EVENT_MANIPULATION,
               ACTION_TIMING, ACTION_ORDER, ACTION_STATEMENT
        FROM information_schema.TRIGGERS
        WHERE TRIGGER_SCHEMA = DATABASE()
        ORDER BY TRIGGER_NAME
    """,
}


@contextmanager
def _select_only(connection):
    def guard(execute, sql, params, many, context):
        if not sql.lstrip().upper().startswith("SELECT"):
            raise CommandError("Schema fingerprinting permits only SELECT statements")
        return execute(sql, params, many, context)

    with connection.execute_wrapper(guard):
        yield


def _collect_rows(cursor) -> dict[str, list[dict]]:
    rows = {}
    for name, sql in INFORMATION_SCHEMA_QUERIES.items():
        cursor.execute(sql)
        columns = [column[0].lower() for column in cursor.description]
        rows[name] = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    return rows


def connection_fingerprint(connection) -> dict:
    """The fingerprint of a connection's database, permitting only SELECT statements."""
    # Connected first: opening a connection sends SET statements, which the guard refuses.
    connection.ensure_connection()
    with _select_only(connection), connection.cursor() as cursor:
        return generate_fingerprint(_collect_rows(cursor))


class Command(BaseCommand):
    help = "Generate a read-only, deterministic fingerprint of a database's schema."

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "alias",
            nargs="?",
            default="default",
            help="Database alias (default: default)",
        )
        parser.add_argument(
            "--agency",
            help="Generate fingerprint for an agency database by agency ID",
        )
        parser.add_argument(
            "--routing",
            action="store_true",
            help="Generate fingerprint for the routing database",
        )
        parser.add_argument(
            "--compare",
            help="Compare with a previously saved fingerprint file",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            help="Output only JSON (schema and hash, no text)",
        )
        parser.add_argument(
            "--hash-only",
            action="store_true",
            help="Output only the hash value",
        )

    def handle(self, *args: object, **options: object) -> None:
        alias = options.get("alias")
        agency_id = options.get("agency")
        routing = options.get("routing")
        compare_file = options.get("compare")
        json_only = options.get("json")
        hash_only = options.get("hash_only")

        if agency_id is not None:
            if routing:
                raise CommandError("--agency and --routing cannot be used together")
            if alias != "default":
                raise CommandError("--agency and an explicit alias cannot be used together")
            result = self._agency_fingerprint(agency_id)
        elif routing:
            if alias != "default":
                raise CommandError("--routing and an explicit alias cannot be used together")
            try:
                connection = connections["routing"]
            except ConnectionDoesNotExist:
                raise CommandError("Unknown database alias: routing") from None
            result = self._fingerprint(connection)
        else:
            try:
                connection = connections[alias]
            except ConnectionDoesNotExist:
                raise CommandError(f"Unknown database alias: {alias}") from None
            result = self._fingerprint(connection)

        if hash_only:
            self.stdout.write(result["hash"])
        elif json_only:
            self.stdout.write(json.dumps(result, sort_keys=True, indent=2))
        else:
            self.stdout.write(json.dumps(result["schema"], sort_keys=True, indent=2))
            self.stdout.write("")
            self.stdout.write(f"# SHA-256: {result['hash']}")

        if compare_file:
            self._compare(result, compare_file, to_stderr=bool(json_only or hash_only))

    def _fingerprint(self, connection) -> dict:
        try:
            return connection_fingerprint(connection)
        except CommandError:
            raise
        except Exception as error:
            raise CommandError(f"Failed to generate fingerprint: {error}") from error

    def _agency_fingerprint(self, agency_id: str) -> dict:
        try:
            agency = Agency.objects.using("routing").get(pk=agency_id)
        except (Agency.DoesNotExist, ValidationError, ValueError):
            raise CommandError(f"Agency with ID {agency_id} not found") from None
        except DatabaseError as error:
            raise CommandError("Failed to look up agency database") from error

        try:
            with use_agency(
                str(agency.pk),
                agency.database_name,
                read_only=True,
                guard_statements=True,
            ):
                return self._fingerprint(connections["default"])
        except CommandError:
            raise
        except Exception as error:
            raise CommandError("Failed to read agency database") from error

    def _compare(self, result: dict, compare_file: str, *, to_stderr: bool = False) -> None:
        try:
            with open(compare_file, encoding="utf-8") as handle:
                saved = json.load(handle)
        except FileNotFoundError:
            raise CommandError(f"File not found: {compare_file}") from None
        except json.JSONDecodeError as error:
            raise CommandError(f"Invalid JSON in compare file: {error}") from error

        if not isinstance(saved, dict) or "schema" not in saved or "hash" not in saved:
            raise CommandError(
                "Compare file must be a fingerprint JSON with 'schema' and 'hash' keys"
            )

        differences = compare_fingerprints(saved, result)
        output = self.stderr if to_stderr else self.stdout
        if differences:
            output.write("")
            output.write("# Differences (baseline -> current):")
            for difference in differences:
                output.write(f"  - {difference}")
        else:
            output.write("")
            output.write("# Fingerprints match.")
