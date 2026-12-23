"""Schema fingerprint tool for MariaDB databases.

A read-only, deterministic fingerprint of a database's schema, so that an old-chain
database after the planned record switch can be proved identical to a fresh install.

The fingerprint includes:
- Tables
- Columns with type, character set, collation, nullability, default and extra
- Indexes
- Primary, unique, check and foreign key constraints with their clauses and referenced columns
- Triggers with table, timing, event, ACTION_ORDER and whitespace-normalized statement

Output is sorted JSON and a SHA-256 hash. A compare mode names each difference
between two fingerprints.

The fingerprint should be stable: the same database fingerprinted twice gives the
same hash. Whitespace-only changes in trigger bodies give the same hash.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

# Django database connection is used by callers to pass a cursor


def normalize_whitespace(text: str) -> str:
    """Normalize whitespace in a string: collapse runs of whitespace, preserve line breaks."""
    if text is None:
        return ""
    # Replace runs of whitespace (including newlines) with a single space
    normalized = re.sub(r"\s+", " ", text).strip()
    return normalized


def fingerprint_tables(cursor) -> dict[str, Any]:
    """Fingerprint all tables in the current database.

    Returns a dict mapping table names to their column fingerprints.
    """
    # Get all base tables
    cursor.execute(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'"
    )
    tables = [row[0] for row in cursor.fetchall()]

    table_info = {}
    for table in sorted(tables):
        table_info[table] = fingerprint_columns(cursor, table)

    return table_info


def fingerprint_columns(cursor, table: str) -> list[dict[str, Any]]:
    """Fingerprint all columns in a table.

    Returns a list of column fingerprints sorted by ORDINAL_POSITION.
    """
    cursor.execute(
        "SELECT COLUMN_NAME, ORDINAL_POSITION, COLUMN_DEFAULT, IS_NULLABLE, "
        "DATA_TYPE, CHARACTER_SET_NAME, COLLATION_NAME, EXTRA, COLUMN_TYPE "
        "FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
        "ORDER BY ORDINAL_POSITION",
        [table],
    )

    columns = []
    for row in cursor.fetchall():
        (
            column_name,
            ordinal_position,
            column_default,
            is_nullable,
            data_type,
            charset,
            collation,
            extra,
            column_type,
        ) = row

        # Normalize default value for comparison
        default_value = None
        if column_default is not None:
            default_value = str(column_default)

        columns.append(
            {
                "name": column_name,
                "position": ordinal_position,
                "default": default_value,
                "nullable": is_nullable == "YES",
                "data_type": data_type,
                "character_set": charset,
                "collation": collation,
                "extra": extra or "",
                "column_type": column_type,
            }
        )

    return columns


def fingerprint_indexes(cursor, table: str) -> list[dict[str, Any]]:
    """Fingerprint all indexes in a table.

    Returns a list of index fingerprints sorted by index name.
    """
    cursor.execute(
        "SELECT INDEX_NAME, NON_UNIQUE, INDEX_TYPE "
        "FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
        "GROUP BY INDEX_NAME, NON_UNIQUE, INDEX_TYPE "
        "ORDER BY INDEX_NAME",
        [table],
    )

    indexes = []
    for row in cursor.fetchall():
        index_name, non_unique, index_type = row
        is_unique = non_unique == 0

        # Get columns in this index
        cursor.execute(
            "SELECT COLUMN_NAME, SUB_PART, SEQ_IN_INDEX "
            "FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND INDEX_NAME = %s "
            "ORDER BY SEQ_IN_INDEX",
            [table, index_name],
        )
        columns = [
            {"name": col_row[0], "sub_part": col_row[1], "sequence": col_row[2]}
            for col_row in cursor.fetchall()
        ]

        indexes.append(
            {
                "name": index_name,
                "unique": is_unique,
                "type": index_type,
                "columns": columns,
            }
        )

    return sorted(indexes, key=lambda x: x["name"])


def fingerprint_primary_key(cursor, table: str) -> dict[str, Any] | None:
    """Fingerprint the primary key of a table.

    Returns a dict with column names, or None if no primary key.
    """
    cursor.execute(
        "SELECT KCU.COLUMN_NAME, KCU.ORDINAL_POSITION "
        "FROM information_schema.KEY_COLUMN_USAGE KCU "
        "JOIN information_schema.TABLES T ON KCU.TABLE_SCHEMA = T.TABLE_SCHEMA "
        "  AND KCU.TABLE_NAME = T.TABLE_NAME "
        "WHERE KCU.TABLE_SCHEMA = DATABASE() "
        "  AND KCU.TABLE_NAME = %s "
        "  AND KCU.CONSTRAINT_NAME = 'PRIMARY' "
        "ORDER BY KCU.ORDINAL_POSITION",
        [table],
    )

    columns = [row[0] for row in cursor.fetchall()]
    if not columns:
        return None

    return {"columns": columns}


def fingerprint_unique_constraints(cursor, table: str) -> list[dict[str, Any]]:
    """Fingerprint all unique constraints in a table (excluding primary key).

    Returns a list of constraint fingerprints sorted by constraint name.
    """
    cursor.execute(
        "SELECT CONSTRAINT_NAME, KCU.COLUMN_NAME, KCU.ORDINAL_POSITION "
        "FROM information_schema.TABLE_CONSTRAINTS TCONST "
        "JOIN information_schema.KEY_COLUMN_USAGE KCU ON TCONST.CONSTRAINT_NAME = KCU.CONSTRAINT_NAME "
        "  AND TCONST.TABLE_SCHEMA = KCU.TABLE_SCHEMA "
        "  AND TCONST.TABLE_NAME = KCU.TABLE_NAME "
        "WHERE TCONST.TABLE_SCHEMA = DATABASE() "
        "  AND TCONST.TABLE_NAME = %s "
        "  AND TCONST.CONSTRAINT_TYPE = 'UNIQUE' "
        "  AND TCONST.CONSTRAINT_NAME != 'PRIMARY' "
        "ORDER BY TCONST.CONSTRAINT_NAME, KCU.ORDINAL_POSITION",
        [table],
    )

    constraints = {}
    for row in cursor.fetchall():
        constraint_name, column_name, ordinal_position = row
        if constraint_name not in constraints:
            constraints[constraint_name] = {"name": constraint_name, "columns": []}
        constraints[constraint_name]["columns"].append(column_name)

    return sorted(
        [{"name": name, "columns": data["columns"]} for name, data in constraints.items()],
        key=lambda x: x["name"],
    )


def fingerprint_check_constraints(cursor, table: str) -> list[dict[str, Any]]:
    """Fingerprint all check constraints in a table.

    Returns a list of constraint fingerprints sorted by constraint name.
    """
    cursor.execute(
        "SELECT CONSTRAINT_NAME, CHECK_CLAUSE "
        "FROM information_schema.CHECK_CONSTRAINTS "
        "WHERE CONSTRAINT_SCHEMA = DATABASE() "
        "  AND TABLE_NAME = %s "
        "ORDER BY CONSTRAINT_NAME",
        [table],
    )

    constraints = []
    for row in cursor.fetchall():
        constraint_name, check_clause = row
        # Normalize whitespace in check clause for comparison
        normalized_clause = normalize_whitespace(check_clause) if check_clause else ""
        constraints.append(
            {
                "name": constraint_name,
                "clause": normalized_clause,
            }
        )

    return sorted(constraints, key=lambda x: x["name"])


def fingerprint_foreign_keys(cursor, table: str) -> list[dict[str, Any]]:
    """Fingerprint all foreign key constraints in a table.

    Returns a list of constraint fingerprints sorted by constraint name.
    """
    cursor.execute(
        "SELECT CONSTRAINT_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME "
        "FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA = DATABASE() "
        "  AND TABLE_NAME = %s "
        "  AND REFERENCED_TABLE_NAME IS NOT NULL "
        "ORDER BY CONSTRAINT_NAME, ORDINAL_POSITION",
        [table],
    )

    constraints = {}
    for row in cursor.fetchall():
        constraint_name, column_name, ref_table, ref_column = row
        if constraint_name not in constraints:
            constraints[constraint_name] = {
                "name": constraint_name,
                "columns": [],
                "references": {"table": ref_table, "columns": []},
            }
        constraints[constraint_name]["columns"].append(column_name)
        constraints[constraint_name]["references"]["columns"].append(ref_column)

    result = []
    for constraint in constraints.values():
        # Sort referenced columns to match the order of local columns
        constraint["references"]["columns"] = sorted(
            constraint["references"]["columns"],
            key=lambda col: constraint["columns"].index(col) if col in constraint["columns"] else 0,
        )
        result.append(constraint)

    return sorted(result, key=lambda x: x["name"])


def fingerprint_triggers(cursor, table: str | None = None) -> list[dict[str, Any]]:
    """Fingerprint all triggers in the database.

    If table is specified, only triggers for that table are returned.
    Returns a list of trigger fingerprints sorted by trigger name.
    """
    if table:
        cursor.execute(
            "SELECT TRIGGER_NAME, EVENT_MANIPULATION, ACTION_TIMING, ACTION_ORDER, "
            "ACTION_STATEMENT "
            "FROM information_schema.TRIGGERS "
            "WHERE TRIGGER_SCHEMA = DATABASE() "
            "  AND EVENT_OBJECT_TABLE = %s "
            "ORDER BY TRIGGER_NAME",
            [table],
        )
    else:
        cursor.execute(
            "SELECT TRIGGER_NAME, EVENT_OBJECT_TABLE, EVENT_MANIPULATION, ACTION_TIMING, "
            "ACTION_ORDER, ACTION_STATEMENT "
            "FROM information_schema.TRIGGERS "
            "WHERE TRIGGER_SCHEMA = DATABASE() "
            "ORDER BY TRIGGER_NAME",
        )

    triggers = []
    for row in cursor.fetchall():
        if table:
            trigger_name, event, timing, action_order, statement = row
        else:
            trigger_name, event_table, event, timing, action_order, statement = row

        # Normalize whitespace in statement for comparison
        normalized_statement = normalize_whitespace(statement) if statement else ""

        trigger = {
            "name": trigger_name,
            "event": event,
            "timing": timing,
            "action_order": action_order,
            "statement": normalized_statement,
        }
        if not table:
            trigger["table"] = event_table
        triggers.append(trigger)

    return sorted(triggers, key=lambda x: x["name"])


def fingerprint_database(cursor) -> dict[str, Any]:
    """Generate a complete fingerprint of the current database.

    Returns a dict containing all schema elements in a deterministic order.
    """
    # Get all tables
    cursor.execute(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' "
        "ORDER BY TABLE_NAME"
    )
    tables = [row[0] for row in cursor.fetchall()]

    fingerprint = {
        "tables": {},
        "triggers": [],
    }

    for table in tables:
        table_fingerprint = {
            "columns": fingerprint_columns(cursor, table),
            "indexes": fingerprint_indexes(cursor, table),
            "primary_key": fingerprint_primary_key(cursor, table),
            "unique_constraints": fingerprint_unique_constraints(cursor, table),
            "check_constraints": fingerprint_check_constraints(cursor, table),
            "foreign_keys": fingerprint_foreign_keys(cursor, table),
        }
        fingerprint["tables"][table] = table_fingerprint

    fingerprint["triggers"] = fingerprint_triggers(cursor)

    return fingerprint


def compute_hash(fingerprint: dict[str, Any]) -> str:
    """Compute a SHA-256 hash of the fingerprint JSON.

    Uses sorted keys and consistent formatting for deterministic output.
    """
    json_str = json.dumps(fingerprint, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(json_str.encode("utf-8")).hexdigest()


def generate_fingerprint(cursor) -> dict[str, Any]:
    """Generate a complete fingerprint with hash.

    Returns a dict with 'schema' (the fingerprint data) and 'hash'.
    """
    schema = fingerprint_database(cursor)
    hash_value = compute_hash(schema)

    return {
        "schema": schema,
        "hash": hash_value,
    }


def compare_fingerprints(fingerprint1: dict[str, Any], fingerprint2: dict[str, Any]) -> list[str]:
    """Compare two fingerprints and return a list of differences.

    Each difference is a string describing what differs.
    """
    differences = []

    # Compare hashes first
    if fingerprint1.get("hash") != fingerprint2.get("hash"):
        differences.append("Hash mismatch")

    # Compare tables
    tables1 = set(fingerprint1.get("schema", {}).get("tables", {}).keys())
    tables2 = set(fingerprint2.get("schema", {}).get("tables", {}).keys())

    added_tables = tables2 - tables1
    removed_tables = tables1 - tables2

    for table in sorted(added_tables):
        differences.append(f"Table '{table}' added")
    for table in sorted(removed_tables):
        differences.append(f"Table '{table}' removed")

    # Compare common tables
    for table in sorted(tables1 & tables2):
        table1 = fingerprint1.get("schema", {}).get("tables", {}).get(table, {})
        table2 = fingerprint2.get("schema", {}).get("tables", {}).get(table, {})

        # Compare columns
        cols1 = {c["name"]: c for c in table1.get("columns", [])}
        cols2 = {c["name"]: c for c in table2.get("columns", [])}

        added_cols = set(cols2.keys()) - set(cols1.keys())
        removed_cols = set(cols1.keys()) - set(cols2.keys())

        for col in sorted(added_cols):
            differences.append(f"Column '{table}.{col}' added")
        for col in sorted(removed_cols):
            differences.append(f"Column '{table}.{col}' removed")

        # Compare common columns
        for col in sorted(set(cols1.keys()) & set(cols2.keys())):
            c1 = cols1[col]
            c2 = cols2[col]

            for field in [
                "data_type",
                "nullable",
                "default",
                "character_set",
                "collation",
                "extra",
            ]:
                v1 = c1.get(field)
                v2 = c2.get(field)
                # Handle None values
                if v1 is None and v2 is None:
                    continue
                if v1 != v2:
                    differences.append(f"Column '{table}.{col}.{field}' changed: {v1} -> {v2}")

        # Compare indexes
        idx1 = {i["name"]: i for i in table1.get("indexes", [])}
        idx2 = {i["name"]: i for i in table2.get("indexes", [])}

        added_idx = set(idx2.keys()) - set(idx1.keys())
        removed_idx = set(idx1.keys()) - set(idx2.keys())

        for idx in sorted(added_idx):
            differences.append(f"Index '{table}.{idx}' added")
        for idx in sorted(removed_idx):
            differences.append(f"Index '{table}.{idx}' removed")

        # Compare common indexes
        for idx in sorted(set(idx1.keys()) & set(idx2.keys())):
            i1 = idx1[idx]
            i2 = idx2[idx]

            for field in ["unique", "type"]:
                if i1.get(field) != i2.get(field):
                    differences.append(
                        f"Index '{table}.{idx}.{field}' changed: {i1.get(field)} -> {i2.get(field)}"
                    )

        # Compare primary keys
        pk1 = table1.get("primary_key")
        pk2 = table2.get("primary_key")

        if pk1 and pk2:
            if pk1["columns"] != pk2["columns"]:
                differences.append(
                    f"Primary key '{table}' columns changed: {pk1['columns']} -> {pk2['columns']}"
                )
        elif pk1:
            differences.append(f"Primary key '{table}' removed")
        elif pk2:
            differences.append(f"Primary key '{table}' added")

        # Compare unique constraints
        uc1 = {c["name"]: c for c in table1.get("unique_constraints", [])}
        uc2 = {c["name"]: c for c in table2.get("unique_constraints", [])}

        added_uc = set(uc2.keys()) - set(uc1.keys())
        removed_uc = set(uc1.keys()) - set(uc2.keys())

        for uc in sorted(added_uc):
            differences.append(f"Unique constraint '{table}.{uc}' added")
        for uc in sorted(removed_uc):
            differences.append(f"Unique constraint '{table}.{uc}' removed")

        # Compare check constraints
        cc1 = {c["name"]: c for c in table1.get("check_constraints", [])}
        cc2 = {c["name"]: c for c in table2.get("check_constraints", [])}

        added_cc = set(cc2.keys()) - set(cc1.keys())
        removed_cc = set(cc1.keys()) - set(cc2.keys())

        for cc in sorted(added_cc):
            differences.append(f"Check constraint '{table}.{cc}' added")
        for cc in sorted(removed_cc):
            differences.append(f"Check constraint '{table}.{cc}' removed")

        # Compare common check constraints
        for cc in sorted(set(cc1.keys()) & set(cc2.keys())):
            if cc1[cc]["clause"] != cc2[cc]["clause"]:
                differences.append(f"Check constraint '{table}.{cc}' clause changed")

        # Compare foreign keys
        fk1 = {c["name"]: c for c in table1.get("foreign_keys", [])}
        fk2 = {c["name"]: c for c in table2.get("foreign_keys", [])}

        added_fk = set(fk2.keys()) - set(fk1.keys())
        removed_fk = set(fk1.keys()) - set(fk2.keys())

        for fk in sorted(added_fk):
            differences.append(f"Foreign key '{table}.{fk}' added")
        for fk in sorted(removed_fk):
            differences.append(f"Foreign key '{table}.{fk}' removed")

        # Compare common foreign keys
        for fk in sorted(set(fk1.keys()) & set(fk2.keys())):
            f1 = fk1[fk]
            f2 = fk2[fk]

            if f1["columns"] != f2["columns"]:
                differences.append(
                    f"Foreign key '{table}.{fk}' columns changed: {f1['columns']} -> {f2['columns']}"
                )
            if f1["references"] != f2["references"]:
                differences.append(
                    f"Foreign key '{table}.{fk}' references changed: {f1['references']} -> {f2['references']}"
                )

    # Compare triggers
    triggers1 = {t["name"]: t for t in fingerprint1.get("schema", {}).get("triggers", [])}
    triggers2 = {t["name"]: t for t in fingerprint2.get("schema", {}).get("triggers", [])}

    added_triggers = set(triggers2.keys()) - set(triggers1.keys())
    removed_triggers = set(triggers1.keys()) - set(triggers2.keys())

    for trig in sorted(added_triggers):
        differences.append(f"Trigger '{trig}' added")
    for trig in sorted(removed_triggers):
        differences.append(f"Trigger '{trig}' removed")

    # Compare common triggers
    for trig in sorted(set(triggers1.keys()) & set(triggers2.keys())):
        t1 = triggers1[trig]
        t2 = triggers2[trig]

        for field in ["event", "timing", "action_order", "statement"]:
            if t1.get(field) != t2.get(field):
                differences.append(
                    f"Trigger '{trig}.{field}' changed: {t1.get(field)} -> {t2.get(field)}"
                )

    return differences
