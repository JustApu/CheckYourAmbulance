"""Permission-filtered inventory exports (SPEC 10.12 IRP-4, issue #605).

Exports use the same column schemas as imports. Stable keys are the import record's keys for rows
that arrived by import, and deterministic type:uuid keys for records made in the app. Financial
columns are present only where the reader has financial view.
"""

import json

from cya.inventory import receiving, suppliers, thresholds
from cya.inventory.models import (
    CatalogBarcode,
    CatalogItem,
    CatalogVariant,
    InventoryCount,
    InventoryCountLine,
    InventoryImportRecord,
    InventoryReceipt,
    InventoryReceiptLine,
    LedgerTransaction,
    StockThreshold,
    StorageLocation,
    Supplier,
    SupplierQuote,
    UnitConversion,
)


def _path_names(location):
    names = []
    seen = set()
    current = location
    while current is not None:
        if current.pk in seen:
            break
        seen.add(current.pk)
        names.append(current.name)
        current = current.parent
    return list(reversed(names))


def _location_paths(organization_id):
    rows = list(
        StorageLocation.objects.filter(organization_id=organization_id).select_related("parent")
    )
    by_id = {row.pk: row for row in rows}
    paths = {}

    def path(row):
        if row.pk in paths:
            return paths[row.pk]
        names = []
        seen = set()
        current = row
        while current is not None and current.pk not in seen:
            seen.add(current.pk)
            names.append(current.name)
            current = by_id.get(current.parent_id)
        result = list(reversed(names))
        paths[row.pk] = result
        return result

    for row in rows:
        path(row)
    return paths, {row.pk: row for row in rows}


def _record_keys(organization_id, kind):
    result = {}
    for record in InventoryImportRecord.objects.filter(
        organization_id=organization_id, kind=kind
    ).order_by("recorded_at", "id"):
        try:
            key = json.loads(record.key)
        except (TypeError, ValueError):
            continue
        if isinstance(key, list) and len(key) == 1:
            target_id = (
                record.ledger_transaction_id
                if kind == "opening_balances" and record.ledger_transaction_id
                else record.target_id
            )
            result[str(target_id)] = key[0]
    return result


def _base(columns):
    return {column: "" for column in columns}


def export_records(user, kinds):
    """Return {kind: [row dict]} for the requested types the user may read.

    Missing kinds are absent, never present with data the user cannot see.
    """
    from cya.inventory.imports import COLUMNS

    wanted = set(kinds)
    org_id = str(user.organization_id)
    access = receiving.Access(user)
    result = {}
    catalog_ok = suppliers.may_at_root(user, "catalog")

    def include(kind, rows):
        if kind in wanted and rows:
            result[kind] = rows

    if catalog_ok:
        rows = []
        for item in CatalogItem.objects.filter(organization_id=org_id).order_by(
            "internal_id", "id"
        ):
            values = _base(COLUMNS["catalog"])
            values.update(
                {
                    "item_internal_id": item.internal_id,
                    "name": item.name,
                    "base_unit": item.base_unit,
                    "description": item.description,
                    "category": item.category,
                    "alternate_names": item.alternate_names,
                    "notes": item.notes,
                    "kind": item.kind,
                    "tracking_mode": item.tracking_mode or "",
                    "lot_policy": item.lot_policy or "",
                    "expiry_policy": item.expiry_policy or "",
                    "expiry_warning_days": item.expiry_warning_days,
                    "active": item.active,
                }
            )
            rows.append(values)
        include("catalog", rows)
        rows = []
        for variant in (
            CatalogVariant.objects.filter(organization_id=org_id)
            .select_related("item")
            .order_by("item__internal_id", "internal_id", "id")
        ):
            values = _base(COLUMNS["variants"])
            values.update(
                {
                    "item_internal_id": variant.item.internal_id,
                    "variant_internal_id": variant.internal_id,
                    "attributes": variant.attributes,
                    "lot_policy": variant.lot_policy or "",
                    "expiry_policy": variant.expiry_policy or "",
                    "notes": variant.notes,
                    "active": variant.active,
                }
            )
            rows.append(values)
        include("variants", rows)
        rows = []
        for row in (
            UnitConversion.objects.filter(organization_id=org_id, state="ACTIVE")
            .select_related("item", "variant")
            .order_by("item__internal_id", "unit", "id")
        ):
            values = _base(COLUMNS["units"])
            values.update(
                {
                    "item_internal_id": row.item.internal_id,
                    "variant_internal_id": row.variant.internal_id if row.variant else "",
                    "unit": row.unit,
                    "base_quantity": row.base_quantity,
                    "state": row.state,
                }
            )
            rows.append(values)
        include("units", rows)
        rows = []
        for row in (
            CatalogBarcode.objects.filter(organization_id=org_id, state="ACTIVE")
            .select_related("item", "variant", "unit_conversion")
            .order_by("code", "id")
        ):
            values = _base(COLUMNS["barcodes"])
            values.update(
                {
                    "code": row.code,
                    "item_internal_id": row.item.internal_id,
                    "variant_internal_id": row.variant.internal_id if row.variant else "",
                    "unit": row.unit_conversion.unit if row.unit_conversion else "",
                    "state": row.state,
                }
            )
            rows.append(values)
        include("barcodes", rows)
        rows = []
        for row in Supplier.objects.filter(organization_id=org_id).order_by("name", "id"):
            values = _base(COLUMNS["suppliers"])
            values.update(
                {
                    "name": row.name,
                    "supplier_type": row.supplier_type,
                    "contact_person": row.contact_person,
                    "email": row.email,
                    "phone": row.phone,
                    "address": row.address,
                    "website": row.website,
                    "account_number": row.account_number,
                    "notes": row.notes,
                    "active": row.active,
                }
            )
            rows.append(values)
        include("suppliers", rows)

    paths, location_rows = _location_paths(org_id)
    rows = []
    for pk in sorted(location_rows, key=lambda key: (len(paths[key]), paths[key])):
        row = location_rows[pk]
        if row.kind == "IN_TRANSIT":
            continue
        if not access.may("manage_storage", str(pk)):
            continue
        values = _base(COLUMNS["locations"])
        values.update(
            {
                "parent_path": paths[pk][:-1],
                "name": row.name,
                "kind": row.kind,
                "state": row.state,
            }
        )
        rows.append(values)
    include("locations", rows)

    keys = _record_keys(org_id, "opening_balances")
    rows = []
    transactions = (
        LedgerTransaction.objects.filter(organization_id=org_id, transaction_type="OPENING_BALANCE")
        .prefetch_related("lines")
        .order_by("recorded_at", "id")
    )
    for transaction in transactions:
        lines = list(transaction.lines.all().order_by("line_number"))
        if len(lines) != 1:
            continue
        line = lines[0]
        if not access.may("view_stock", str(line.location_id)):
            continue
        show_cost = access.may("financial_view", str(line.location_id))
        values = _base(COLUMNS["opening_balances"])
        values.update(
            {
                "opening_key": keys.get(str(transaction.pk), f"opening:{transaction.pk}"),
                "item_internal_id": line.item.internal_id,
                "variant_internal_id": line.variant.internal_id if line.variant else "",
                "location_path": paths.get(line.location_id, []),
                "quantity": line.quantity,
                "unit": line.unit_conversion.unit if line.unit_conversion else "",
                "lot": line.lot,
                "expiry": line.expiry.isoformat() if line.expiry else "",
                "unit_cost": _entered_cost(line) if show_cost else "",
            }
        )
        rows.append(values)
    include("opening_balances", rows)

    visibility = thresholds.Visibility(user)
    rows = []
    for threshold in (
        StockThreshold.objects.filter(organization_id=org_id)
        .select_related("location", "item", "variant")
        .order_by("scope", "item__internal_id", "id")
    ):
        if not visibility.may_view(threshold):
            continue
        latest = thresholds.latest_event(threshold)
        if latest is None:
            continue
        values = _base(COLUMNS["thresholds"])
        cleared = latest.event_type == "CLEARED"
        values.update(
            {
                "scope": threshold.scope,
                "location_path": paths.get(threshold.location_id, [])
                if threshold.location_id
                else [],
                "item_internal_id": threshold.item.internal_id,
                "variant_internal_id": threshold.variant.internal_id if threshold.variant else "",
                "minimum": "" if cleared or latest.minimum is None else latest.minimum,
                "target": "" if cleared or latest.target is None else latest.target,
                "maximum": "" if cleared or latest.maximum is None else latest.maximum,
                "clear": cleared,
            }
        )
        rows.append(values)
    include("thresholds", rows)

    receipt_keys = _record_keys(org_id, "receipts")
    receipt_rows = []
    line_rows = []
    for receipt in (
        InventoryReceipt.objects.filter(organization_id=org_id, status="POSTED")
        .select_related("supplier", "receipt_type", "receiver")
        .order_by("created_at", "id")
    ):
        lines = list(
            InventoryReceiptLine.objects.filter(receipt=receipt)
            .select_related("item", "variant", "unit_conversion", "location")
            .order_by("line_number", "id")
        )
        if not lines or any(not access.may("view_stock", str(line.location_id)) for line in lines):
            continue
        key = receipt_keys.get(str(receipt.pk), f"receipt:{receipt.pk}")
        values = _base(COLUMNS["receipts"])
        values.update(
            {
                "receipt_key": key,
                "source_type": receipt.source_type,
                "supplier_name": receipt.supplier.name if receipt.supplier else "",
                "source_text": receipt.source_text,
                "receipt_type": receipt.receipt_type.name,
                "received_on": receipt.received_on.isoformat(),
                "reference": receipt.reference,
                "notes": receipt.notes,
                "receiver_id": str(receipt.receiver_id),
            }
        )
        receipt_rows.append(values)
        for line in lines:
            show_cost = access.may("financial_view", str(line.location_id))
            line_values = _base(COLUMNS["receipt_lines"])
            line_values.update(
                {
                    "receipt_key": key,
                    "line_number": line.line_number,
                    "item_internal_id": line.item.internal_id,
                    "variant_internal_id": line.variant.internal_id if line.variant else "",
                    "quantity": line.quantity,
                    "unit": line.unit_conversion.unit if line.unit_conversion else "",
                    "location_path": paths.get(line.location_id, []),
                    "lot": line.lot,
                    "expiry": line.expiry.isoformat() if line.expiry else "",
                    "unit_cost": str(line.unit_cost)
                    if show_cost and line.unit_cost is not None
                    else "",
                }
            )
            line_rows.append(line_values)
    include("receipts", receipt_rows)
    include("receipt_lines", line_rows)

    count_keys = _record_keys(org_id, "counts")
    count_rows = []
    count_line_rows = []
    for row in (
        InventoryCount.objects.filter(organization_id=org_id, status="FINISHED")
        .select_related("location", "item", "variant")
        .order_by("opened_at", "id")
    ):
        if not access.may("view_stock", str(row.location_id)):
            continue
        key = count_keys.get(str(row.pk), f"count:{row.pk}")
        values = _base(COLUMNS["counts"])
        values.update(
            {
                "count_key": key,
                "scope_location_path": paths.get(row.location_id, []),
                "category": row.category,
                "item_internal_id": row.item.internal_id if row.item else "",
                "variant_internal_id": row.variant.internal_id if row.variant else "",
                "title": row.title,
                "note": row.note,
            }
        )
        count_rows.append(values)
        for line in (
            InventoryCountLine.objects.filter(count=row)
            .select_related("item", "variant", "location")
            .order_by("line_number", "id")
        ):
            line_values = _base(COLUMNS["count_lines"])
            line_values.update(
                {
                    "count_key": key,
                    "line_number": line.line_number,
                    "location_path": paths.get(line.location_id, []),
                    "item_internal_id": line.item.internal_id,
                    "variant_internal_id": line.variant.internal_id if line.variant else "",
                    "lot": line.lot,
                    "expiry": line.expiry.isoformat() if line.expiry else "",
                    "counted_quantity": line.counted_quantity,
                    "finding": line.finding,
                }
            )
            count_line_rows.append(line_values)
    include("counts", count_rows)
    include("count_lines", count_line_rows)

    if suppliers.may_at_root(user, "financial_view"):
        rows = []
        quotes = (
            SupplierQuote.objects.filter(organization_id=org_id)
            .select_related(
                "supplier_item__supplier",
                "supplier_item__item",
                "supplier_item__variant",
            )
            .order_by("quoted_on", "id")
        )
        from cya.inventory.imports import _key

        unique = {}
        for quote in quotes:
            link = quote.supplier_item
            values = _base(COLUMNS["supplier_prices"])
            values.update(
                {
                    "supplier_name": link.supplier.name,
                    "item_internal_id": link.item.internal_id,
                    "variant_internal_id": link.variant.internal_id if link.variant else "",
                    "supplier_item_code": link.supplier_item_code,
                    "price": str(quote.price),
                    "quoted_on": quote.quoted_on.isoformat(),
                }
            )
            unique[_key("supplier_prices", values)] = values
        rows = list(unique.values())
        include("supplier_prices", rows)

    return {kind: result[kind] for kind in COLUMNS if kind in result}


def _entered_cost(line):
    try:
        layer = line.layer
    except Exception:
        return ""
    return "" if layer.entered_unit_cost is None else str(layer.entered_unit_cost)


def export_kinds(user):
    """The record types this user may be offered an export of (not all have rows)."""
    from cya.inventory import suppliers

    access = receiving.Access(user)
    kinds = set()
    if suppliers.may_at_root(user, "catalog"):
        kinds.update({"catalog", "variants", "suppliers", "units", "barcodes"})
    if suppliers.may_at_root(user, "manage_storage") or access.anywhere("manage_storage"):
        kinds.add("locations")
    if suppliers.may_at_root(user, "view_stock") or access.anywhere("view_stock"):
        kinds.update(
            {"opening_balances", "thresholds", "receipts", "receipt_lines", "counts", "count_lines"}
        )
    if suppliers.may_at_root(user, "financial_view"):
        kinds.add("supplier_prices")
    return kinds
