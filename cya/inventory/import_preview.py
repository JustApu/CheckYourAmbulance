"""Read-only display models for Inventory import preview (SPEC IRP-4, issues #727/#728).

The planner keeps raw uploaded values and the records it would write. This module turns those
into compact, permission-aware rows and per-type summaries without changing the plan, the state
token or the data that confirmation applies. Financial values are included only when the
planner has marked them visible to this user.
"""

import datetime
import json

from cya.inventory import catalog, suppliers, thresholds
from cya.inventory.imports import IMPORT_ORDER

KIND_LABELS = {
    "catalog": "Catalog items",
    "variants": "Variants",
    "locations": "Storage locations",
    "suppliers": "Suppliers",
    "units": "Packaging units",
    "barcodes": "Barcodes",
    "opening_balances": "Opening balances",
    "thresholds": "Thresholds",
    "receipts": "Receipts",
    "receipt_lines": "Receipt lines",
    "counts": "Counts",
    "count_lines": "Count lines",
    "supplier_prices": "Supplier prices",
    "file": "File and workbook",
}
ACTION_LABELS = {
    "CREATE": "Create",
    "CHANGE": "Change",
    "UNCHANGED": "Unchanged",
    "ERROR": "Error",
    "WARNING": "Warning",
}
COUNT_ACTIONS = ("CREATE", "CHANGE", "UNCHANGED")
DETAIL_FIELDS = {
    "catalog": (
        ("name", "Name"),
        ("item_internal_id", "Internal ID"),
        ("category", "Category"),
        ("base_unit", "Base unit"),
        ("kind", "Kind"),
        ("tracking_mode", "Tracking"),
        ("lot_policy", "Lot numbers"),
        ("expiry_policy", "Expiration dates"),
        ("active", "Active"),
    ),
    "variants": (
        ("variant_internal_id", "Variant ID"),
        ("item_internal_id", "Parent item"),
        ("attributes", "Attributes"),
        ("lot_policy", "Lot numbers"),
        ("expiry_policy", "Expiration dates"),
        ("active", "Active"),
    ),
    "suppliers": (
        ("name", "Name"),
        ("supplier_type", "Type"),
        ("contact_person", "Contact"),
        ("active", "Active"),
    ),
    "units": (
        ("unit", "Unit"),
        ("item_internal_id", "Item"),
        ("variant_internal_id", "Variant"),
        ("base_quantity", "Base units in one"),
        ("state", "State"),
    ),
    "barcodes": (
        ("code", "Code"),
        ("item_internal_id", "Item"),
        ("variant_internal_id", "Variant"),
        ("unit", "Packaging unit"),
        ("state", "State"),
    ),
    "opening_balances": (
        ("item_internal_id", "Item"),
        ("variant_internal_id", "Variant"),
        ("quantity", "Quantity"),
        ("unit", "Unit"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
    ),
    "thresholds": (
        ("scope", "Scope"),
        ("item_internal_id", "Item"),
        ("variant_internal_id", "Variant"),
        ("minimum", "Minimum"),
        ("target", "Target"),
        ("maximum", "Maximum"),
        ("clear", "Clear"),
    ),
    "receipts": (
        ("receipt_key", "Receipt"),
        ("source_type", "Source type"),
        ("supplier_name", "Supplier"),
        ("source_text", "Source"),
        ("receipt_type", "Receipt type"),
        ("received_on", "Received on"),
        ("reference", "Reference"),
    ),
    "receipt_lines": (
        ("line_number", "Line"),
        ("item_internal_id", "Item"),
        ("variant_internal_id", "Variant"),
        ("quantity", "Quantity"),
        ("unit", "Unit"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
    ),
    "counts": (
        ("title", "Title"),
        ("category", "Category"),
        ("item_internal_id", "Item"),
        ("variant_internal_id", "Variant"),
    ),
    "count_lines": (
        ("line_number", "Line"),
        ("item_internal_id", "Item"),
        ("variant_internal_id", "Variant"),
        ("counted_quantity", "Counted quantity"),
        ("finding", "Finding"),
        ("lot", "Lot"),
        ("expiry", "Expiry"),
    ),
    "supplier_prices": (
        ("supplier_name", "Supplier"),
        ("item_internal_id", "Item"),
        ("variant_internal_id", "Variant"),
        ("supplier_item_code", "Supplier item code"),
        ("quoted_on", "Quoted on"),
    ),
}


def _display(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime.date | datetime.datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    if isinstance(value, list | tuple):
        return " / ".join(_display(item) for item in value) or "—"
    return str(value)


def _path(value):
    if isinstance(value, list | tuple):
        return " / ".join(str(item) for item in value) or "—"
    return _display(value)


def row_identity(kind, values):
    """A compact, non-financial identity for a row, used in preview and error details."""
    if not values:
        return KIND_LABELS.get(kind, kind)
    item = values.get("item_internal_id", "")
    variant = values.get("variant_internal_id", "")
    target = variant or item
    location = _path(values.get("location_path") or values.get("scope_location_path") or ())
    if kind == "catalog":
        category = values.get("category") or "Uncategorized"
        return f"{values.get('name', '')} ({item}) · {category}"
    if kind == "variants":
        attributes = _display(values.get("attributes"))
        return f"{variant} of {item} · {attributes}"
    if kind == "locations":
        parent = values.get("parent_path") or ()
        path = _path((*parent, values.get("name", "")))
        return f"{path} · {values.get('kind', '')}"
    if kind == "suppliers":
        return str(values.get("name", ""))
    if kind == "units":
        return f"{values.get('unit', '')} = {values.get('base_quantity', '')} for {target}"
    if kind == "barcodes":
        return f"{values.get('code', '')} for {target}"
    if kind == "opening_balances":
        return (
            f"{target} · {values.get('quantity', '')} {_display(values.get('unit'))} · {location}"
        )
    if kind == "thresholds":
        return f"{target} · {values.get('scope', '')} · {location}"
    if kind == "receipts":
        return f"{values.get('receipt_key', '')} · {values.get('receipt_type', '')}"
    if kind == "receipt_lines":
        return (
            f"{values.get('receipt_key', '')} line {values.get('line_number', '')} · "
            f"{target} · {values.get('quantity', '')} {_display(values.get('unit'))} · "
            f"{location}"
        )
    if kind == "counts":
        return f"{values.get('title', '')} · {location}"
    if kind == "count_lines":
        return (
            f"{values.get('count_key', '')} line {values.get('line_number', '')} · "
            f"{target} · {location}"
        )
    if kind == "supplier_prices":
        return f"{values.get('supplier_name', '')} · {target}"
    return KIND_LABELS.get(kind, kind)


def _pairs(values, fields):
    return [(label, _display(values.get(key))) for key, label in fields]


def _location_detail(values):
    parent = values.get("parent_path") or ()
    return _path((*parent, values.get("name", "")))


def _record_details(record):
    values = record.values
    fields = DETAIL_FIELDS.get(record.kind, ())
    details = _pairs(values, fields)
    if record.kind == "locations":
        details.insert(0, ("Path", _location_detail(values)))
    elif record.kind == "opening_balances":
        details.insert(3, ("Location", _path(values.get("location_path"))))
        if record.prepared.get("show_cost"):
            details.append(("Unit cost", _display(values.get("unit_cost"))))
    elif record.kind == "receipts":
        details.append(("Lines", str(len(record.children))))
    elif record.kind == "thresholds":
        details.insert(2, ("Location", _path(values.get("location_path"))))
    elif record.kind == "supplier_prices" and record.prepared.get("show_price"):
        details.append(("Price", _display(values.get("price"))))
    return tuple(details)


def _child_details(kind, values, *, show_cost=False):
    details = _pairs(values, DETAIL_FIELDS.get(kind, ()))
    if kind == "receipt_lines":
        details.insert(5, ("Location", _path(values.get("location_path"))))
        if show_cost:
            details.append(("Unit cost", _display(values.get("unit_cost"))))
    elif kind == "count_lines":
        details.insert(5, ("Location", _path(values.get("location_path"))))
    return tuple(details)


def _changes(before, after, fields):
    changes = []
    for key, label in fields:
        old = _display(before.get(key))
        new = _display(after.get(key))
        if old != new:
            changes.append((label, old, new))
    return tuple(changes)


def _before_after(record):
    if record.action != "CHANGE":
        return ()
    existing = record.prepared.get("existing")
    if existing is None:
        return ()
    if record.kind == "catalog":
        return _changes(
            catalog.item_snapshot(existing),
            {**record.prepared["values"], "active": record.prepared["active"]},
            DETAIL_FIELDS["catalog"],
        )
    if record.kind == "variants":
        return _changes(
            catalog.variant_snapshot(existing),
            {**record.prepared["values"], "active": record.prepared["active"]},
            DETAIL_FIELDS["variants"],
        )
    if record.kind == "suppliers":
        return _changes(
            suppliers.snapshot(existing),
            {**record.prepared["values"], "active": record.prepared["active"]},
            DETAIL_FIELDS["suppliers"],
        )
    if record.kind == "locations":
        return _changes(
            {"kind": existing.kind, "state": existing.state},
            {"kind": record.prepared["kind"], "state": record.prepared["state"]},
            (("kind", "Kind"), ("state", "State")),
        )
    if record.kind == "units":
        return _changes(
            {
                "unit": existing.unit,
                "base_quantity": existing.base_quantity,
                "state": existing.state,
            },
            record.prepared,
            (("unit", "Unit"), ("base_quantity", "Base units in one"), ("state", "State")),
        )
    if record.kind == "barcodes":
        return _changes(
            {"state": existing.state},
            {"state": record.prepared["state"]},
            (("state", "State"),),
        )
    if record.kind == "thresholds":
        latest = thresholds.latest_event(existing)
        before = thresholds.snapshot(existing, latest)
        after = {
            "scope": record.prepared["scope"],
            "minimum": record.prepared["levels"][0],
            "target": record.prepared["levels"][1],
            "maximum": record.prepared["levels"][2],
        }
        return _changes(
            before,
            after,
            (
                ("scope", "Scope"),
                ("minimum", "Minimum"),
                ("target", "Target"),
                ("maximum", "Maximum"),
            ),
        )
    if record.kind == "supplier_prices":
        changes = _changes(
            {"supplier_item_code": existing.supplier_item.supplier_item_code},
            {"supplier_item_code": record.prepared["supplier_item_code"]},
            (("supplier_item_code", "Supplier item code"),),
        )
        if record.prepared.get("show_price"):
            changes += _changes(
                {"price": existing.price, "quoted_on": existing.quoted_on},
                {
                    "price": record.prepared["price"],
                    "quoted_on": record.prepared["quoted_on"],
                },
                (("price", "Price"), ("quoted_on", "Quoted on")),
            )
        elif existing.price != record.prepared["price"]:
            changes = (*changes, ("Price", "A financial value", "A different financial value"))
        return changes
    return ()


def _search_text(kind, source, action, identity, details, changes):
    parts = [
        KIND_LABELS.get(kind, kind),
        source.sheet,
        str(source.row),
        ACTION_LABELS.get(action, action),
        identity,
    ]
    for label, value in details:
        parts.extend((label, value))
    for label, old, new in changes:
        parts.extend((label, old, new))
    return " ".join(parts).lower()


def _row(kind, source, action, identity, details, changes=(), issue=""):
    return {
        "kind": kind,
        "source": source,
        "action": action,
        "action_label": ACTION_LABELS.get(action, action),
        "identity": identity,
        "details": details,
        "changes": changes,
        "issue": issue,
        "search": _search_text(kind, source, action, identity, details, changes),
    }


def _record_row(record):
    return _row(
        record.kind,
        record.source,
        record.action,
        row_identity(record.kind, record.values),
        _record_details(record),
        _before_after(record),
    )


def _child_row(kind, values, source, action, *, show_cost=False):
    return _row(
        kind,
        source,
        action,
        row_identity(kind, values),
        _child_details(kind, values, show_cost=show_cost),
    )


def _error_row(error, values, messages):
    identity = (
        row_identity(error.kind, values)
        if values
        else KIND_LABELS.get(error.kind, "File and workbook")
    )
    message = messages.get(error.code, "Correct this row and preview the file again.")
    return _row(
        error.kind or "file",
        error.source,
        "ERROR",
        identity,
        (("Problem", message), ("Support code", error.code)),
        issue="error",
    )


def _warning_row(warning):
    return _row(
        warning.kind or "file",
        warning.source,
        "WARNING",
        row_identity(warning.kind, getattr(warning, "values", None)),
        (("Warning", getattr(warning, "message", "")), ("Support code", warning.code)),
        issue="warning",
    )


def build_preview(plan, parsed, messages):
    """Return ``(summary, groups)`` for the template, without mutating ``plan``."""
    values_by_source = {
        (row.kind, row.source.sheet, row.source.row): row.values for row in parsed.rows
    }
    rows_by_kind = {kind: [] for kind in IMPORT_ORDER}
    for record in plan.records:
        rows_by_kind.setdefault(record.kind, []).append(_record_row(record))
        if record.kind == "receipts":
            prepared_lines = {
                line["line_number"]: line for line in record.prepared.get("lines", ())
            }
            for child in record.children:
                line_number = child["values"].get("line_number")
                prepared = prepared_lines.get(line_number, {})
                rows_by_kind["receipt_lines"].append(
                    _child_row(
                        "receipt_lines",
                        child["values"],
                        child["source"],
                        record.action,
                        show_cost=prepared.get("show_cost", False),
                    )
                )
        elif record.kind == "counts":
            for child in record.children:
                rows_by_kind["count_lines"].append(
                    _child_row(
                        "count_lines",
                        child["values"],
                        child["source"],
                        record.action,
                    )
                )
    for error in plan.errors:
        key = error.kind or "file"
        values = values_by_source.get((error.kind, error.source.sheet, error.source.row))
        rows_by_kind.setdefault(key, []).append(_error_row(error, values, messages))
    warnings = getattr(plan, "warnings", ())
    for warning in warnings:
        rows_by_kind.setdefault(warning.kind or "file", []).append(_warning_row(warning))

    order = {kind: index for index, kind in enumerate(IMPORT_ORDER)}
    groups = []
    for kind, rows in rows_by_kind.items():
        if not rows:
            continue
        counts = {action: 0 for action in COUNT_ACTIONS}
        errors = 0
        warning_count = 0
        for row in rows:
            if row["action"] in counts:
                counts[row["action"]] += 1
            if row["issue"] == "error":
                errors += 1
            elif row["issue"] == "warning":
                warning_count += 1
        rows.sort(
            key=lambda row: (
                {"ERROR": 0, "WARNING": 1, "CREATE": 2, "CHANGE": 3, "UNCHANGED": 4}.get(
                    row["action"], 5
                ),
                row["source"].sheet,
                row["source"].row,
                row["identity"],
            )
        )
        groups.append(
            {
                "kind": kind,
                "label": KIND_LABELS.get(kind, kind),
                "rows": tuple(rows),
                "counts": counts,
                "errors": errors,
                "warnings": warning_count,
                "total": len(rows),
            }
        )
    groups.sort(key=lambda group: (order.get(group["kind"], 999), group["label"]))
    summary = {
        "records": len(plan.records),
        "rows": sum(group["total"] for group in groups),
        "CREATE": plan.counts.get("CREATE", 0),
        "CHANGE": plan.counts.get("CHANGE", 0),
        "UNCHANGED": plan.counts.get("UNCHANGED", 0),
        "errors": len(plan.errors),
        "warnings": len(warnings),
    }
    return summary, tuple(groups)
