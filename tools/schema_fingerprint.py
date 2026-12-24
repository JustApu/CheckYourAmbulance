"""Deterministic schema fingerprints built from information-schema rows.

The functions in this module are pure: callers provide rows read from
``information_schema`` and receive a sorted, JSON-serializable schema
fingerprint. Database access belongs to the management command or other
callers that collect those rows.

The fingerprint covers tables; columns with type, character set, collation,
nullability, default and extra; indexes; primary, unique, check and foreign key
constraints; and triggers with table, timing, event, ACTION_ORDER and
whitespace-normalized statement.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from typing import Any

Row = dict[str, Any]


def normalize_whitespace(text: str | None) -> str:
    """Collapse runs of whitespace and trim the ends."""
    if text is None:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _rows_for(rows: Iterable[Row], table: str) -> list[Row]:
    return [row for row in rows if row.get("table_name") == table]


def _sorted(rows: Iterable[Row], *fields: str) -> list[Row]:
    return sorted(rows, key=lambda row: tuple(row.get(field) for field in fields))


def fingerprint_tables(table_rows: Iterable[Row], column_rows: Iterable[Row]) -> dict[str, Any]:
    """Map each table name to its column fingerprints."""
    columns = list(column_rows)
    return {
        table: fingerprint_columns(_rows_for(columns, table))
        for table in sorted({row["table_name"] for row in table_rows})
    }


def fingerprint_columns(rows: Iterable[Row]) -> list[dict[str, Any]]:
    """Fingerprint column rows for one table."""
    columns = []
    for row in _sorted(rows, "ordinal_position"):
        default = row.get("column_default")
        columns.append(
            {
                "name": row["column_name"],
                "position": row["ordinal_position"],
                "default": None if default is None else str(default),
                "nullable": row["is_nullable"] == "YES",
                "data_type": row["data_type"],
                "character_set": row.get("character_set_name"),
                "collation": row.get("collation_name"),
                "extra": row.get("extra") or "",
                "column_type": row["column_type"],
            }
        )
    return columns


def fingerprint_indexes(rows: Iterable[Row]) -> list[dict[str, Any]]:
    """Fingerprint STATISTICS rows for one table, grouped by index."""
    indexes: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = row["index_name"]
        index = indexes.setdefault(
            name,
            {
                "name": name,
                "unique": row["non_unique"] == 0,
                "type": row["index_type"],
                "columns": [],
            },
        )
        index["columns"].append(
            {
                "name": row["column_name"],
                "sub_part": row.get("sub_part"),
                "sequence": row["seq_in_index"],
            }
        )
    for index in indexes.values():
        index["columns"].sort(key=lambda column: column["sequence"])
    return [indexes[name] for name in sorted(indexes)]


def fingerprint_primary_key(rows: Iterable[Row]) -> dict[str, Any] | None:
    """Fingerprint primary-key rows for one table."""
    columns = [row["column_name"] for row in _sorted(rows, "ordinal_position")]
    if not columns:
        return None
    return {"columns": columns}


def fingerprint_unique_constraints(rows: Iterable[Row]) -> list[dict[str, Any]]:
    """Fingerprint unique-constraint rows for one table."""
    constraints: dict[str, list[tuple[int, str]]] = {}
    for row in rows:
        constraints.setdefault(row["constraint_name"], []).append(
            (row["ordinal_position"], row["column_name"])
        )
    return [
        {
            "name": name,
            "columns": [column for _position, column in sorted(constraints[name])],
        }
        for name in sorted(constraints)
    ]


def fingerprint_check_constraints(rows: Iterable[Row]) -> list[dict[str, Any]]:
    """Fingerprint check-constraint rows for one table."""
    constraints = [
        {
            "name": row["constraint_name"],
            "clause": normalize_whitespace(row.get("check_clause")),
        }
        for row in rows
    ]
    return sorted(constraints, key=lambda constraint: constraint["name"])


def fingerprint_foreign_keys(rows: Iterable[Row]) -> list[dict[str, Any]]:
    """Fingerprint foreign-key rows for one table, preserving ordinal order."""
    constraints: dict[str, dict[str, Any]] = {}
    for row in _sorted(rows, "ordinal_position"):
        name = row["constraint_name"]
        constraint = constraints.setdefault(
            name,
            {
                "name": name,
                "columns": [],
                "references": {
                    "table": row["referenced_table_name"],
                    "columns": [],
                    "on_update": row.get("update_rule"),
                    "on_delete": row.get("delete_rule"),
                    "match": row.get("match_option"),
                },
            },
        )
        constraint["columns"].append(row["column_name"])
        constraint["references"]["columns"].append(row["referenced_column_name"])
    return [constraints[name] for name in sorted(constraints)]


def fingerprint_triggers(rows: Iterable[Row]) -> list[dict[str, Any]]:
    """Fingerprint trigger rows."""
    triggers = [
        {
            "name": row["trigger_name"],
            "table": row["event_object_table"],
            "event": row["event_manipulation"],
            "timing": row["action_timing"],
            "action_order": row["action_order"],
            "statement": normalize_whitespace(row.get("action_statement")),
        }
        for row in rows
    ]
    return sorted(triggers, key=lambda trigger: trigger["name"])


def fingerprint_database(rows: dict[str, Iterable[Row]]) -> dict[str, Any]:
    """Build a complete schema fingerprint from information-schema row groups."""
    materialized = {name: list(values) for name, values in rows.items()}
    tables = {}
    for table in sorted({row["table_name"] for row in materialized.get("tables", [])}):
        tables[table] = {
            "columns": fingerprint_columns(_rows_for(materialized.get("columns", []), table)),
            "indexes": fingerprint_indexes(_rows_for(materialized.get("indexes", []), table)),
            "primary_key": fingerprint_primary_key(
                _rows_for(materialized.get("primary_keys", []), table)
            ),
            "unique_constraints": fingerprint_unique_constraints(
                _rows_for(materialized.get("unique_constraints", []), table)
            ),
            "check_constraints": fingerprint_check_constraints(
                _rows_for(materialized.get("check_constraints", []), table)
            ),
            "foreign_keys": fingerprint_foreign_keys(
                _rows_for(materialized.get("foreign_keys", []), table)
            ),
        }
    return {
        "tables": tables,
        "triggers": fingerprint_triggers(materialized.get("triggers", [])),
    }


def compute_hash(fingerprint: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hash of a fingerprint schema."""
    canonical = json.dumps(fingerprint, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def generate_fingerprint(rows: dict[str, Iterable[Row]]) -> dict[str, Any]:
    """Build a complete fingerprint and its hash from information-schema rows."""
    schema = fingerprint_database(rows)
    return {"schema": schema, "hash": compute_hash(schema)}


def _changed(differences: list[str], label: str, old: Any, new: Any) -> None:
    if old != new:
        differences.append(f"{label} changed: {old} -> {new}")


def compare_fingerprints(fingerprint1: dict[str, Any], fingerprint2: dict[str, Any]) -> list[str]:
    """Return human-readable differences between two fingerprints."""
    differences: list[str] = []

    if fingerprint1.get("hash") != fingerprint2.get("hash"):
        differences.append("Hash mismatch")

    tables1 = fingerprint1.get("schema", {}).get("tables", {})
    tables2 = fingerprint2.get("schema", {}).get("tables", {})

    for table in sorted(set(tables2) - set(tables1)):
        differences.append(f"Table '{table}' added")
    for table in sorted(set(tables1) - set(tables2)):
        differences.append(f"Table '{table}' removed")

    for table in sorted(set(tables1) & set(tables2)):
        table1 = tables1[table]
        table2 = tables2[table]

        cols1 = {column["name"]: column for column in table1.get("columns", [])}
        cols2 = {column["name"]: column for column in table2.get("columns", [])}
        for column in sorted(set(cols2) - set(cols1)):
            differences.append(f"Column '{table}.{column}' added")
        for column in sorted(set(cols1) - set(cols2)):
            differences.append(f"Column '{table}.{column}' removed")
        for column in sorted(set(cols1) & set(cols2)):
            for field in (
                "position",
                "data_type",
                "column_type",
                "nullable",
                "default",
                "character_set",
                "collation",
                "extra",
            ):
                _changed(
                    differences,
                    f"Column '{table}.{column}.{field}'",
                    cols1[column].get(field),
                    cols2[column].get(field),
                )

        idx1 = {index["name"]: index for index in table1.get("indexes", [])}
        idx2 = {index["name"]: index for index in table2.get("indexes", [])}
        for index in sorted(set(idx2) - set(idx1)):
            differences.append(f"Index '{table}.{index}' added")
        for index in sorted(set(idx1) - set(idx2)):
            differences.append(f"Index '{table}.{index}' removed")
        for index in sorted(set(idx1) & set(idx2)):
            for field in ("unique", "type", "columns"):
                _changed(
                    differences,
                    f"Index '{table}.{index}.{field}'",
                    idx1[index].get(field),
                    idx2[index].get(field),
                )

        pk1 = table1.get("primary_key")
        pk2 = table2.get("primary_key")
        if pk1 and pk2:
            _changed(
                differences,
                f"Primary key '{table}' columns",
                pk1["columns"],
                pk2["columns"],
            )
        elif pk1:
            differences.append(f"Primary key '{table}' removed")
        elif pk2:
            differences.append(f"Primary key '{table}' added")

        uc1 = {item["name"]: item for item in table1.get("unique_constraints", [])}
        uc2 = {item["name"]: item for item in table2.get("unique_constraints", [])}
        for constraint in sorted(set(uc2) - set(uc1)):
            differences.append(f"Unique constraint '{table}.{constraint}' added")
        for constraint in sorted(set(uc1) - set(uc2)):
            differences.append(f"Unique constraint '{table}.{constraint}' removed")
        for constraint in sorted(set(uc1) & set(uc2)):
            _changed(
                differences,
                f"Unique constraint '{table}.{constraint}' columns",
                uc1[constraint].get("columns"),
                uc2[constraint].get("columns"),
            )

        cc1 = {item["name"]: item for item in table1.get("check_constraints", [])}
        cc2 = {item["name"]: item for item in table2.get("check_constraints", [])}
        for constraint in sorted(set(cc2) - set(cc1)):
            differences.append(f"Check constraint '{table}.{constraint}' added")
        for constraint in sorted(set(cc1) - set(cc2)):
            differences.append(f"Check constraint '{table}.{constraint}' removed")
        for constraint in sorted(set(cc1) & set(cc2)):
            _changed(
                differences,
                f"Check constraint '{table}.{constraint}' clause",
                cc1[constraint].get("clause"),
                cc2[constraint].get("clause"),
            )

        fk1 = {item["name"]: item for item in table1.get("foreign_keys", [])}
        fk2 = {item["name"]: item for item in table2.get("foreign_keys", [])}
        for constraint in sorted(set(fk2) - set(fk1)):
            differences.append(f"Foreign key '{table}.{constraint}' added")
        for constraint in sorted(set(fk1) - set(fk2)):
            differences.append(f"Foreign key '{table}.{constraint}' removed")
        for constraint in sorted(set(fk1) & set(fk2)):
            _changed(
                differences,
                f"Foreign key '{table}.{constraint}' columns",
                fk1[constraint].get("columns"),
                fk2[constraint].get("columns"),
            )
            _changed(
                differences,
                f"Foreign key '{table}.{constraint}' references",
                fk1[constraint].get("references"),
                fk2[constraint].get("references"),
            )

    triggers1 = {
        trigger["name"]: trigger for trigger in fingerprint1.get("schema", {}).get("triggers", [])
    }
    triggers2 = {
        trigger["name"]: trigger for trigger in fingerprint2.get("schema", {}).get("triggers", [])
    }
    for trigger in sorted(set(triggers2) - set(triggers1)):
        differences.append(f"Trigger '{trigger}' added")
    for trigger in sorted(set(triggers1) - set(triggers2)):
        differences.append(f"Trigger '{trigger}' removed")
    for trigger in sorted(set(triggers1) & set(triggers2)):
        for field in ("table", "event", "timing", "action_order", "statement"):
            _changed(
                differences,
                f"Trigger '{trigger}.{field}'",
                triggers1[trigger].get(field),
                triggers2[trigger].get(field),
            )

    return differences
