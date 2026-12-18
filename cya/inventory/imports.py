"""Bounded CSV/Excel import parsing for inventory (SPEC 10.12 IRP-4, issue #605).

The parser is deliberately independent of the database: it turns an uploaded file into typed rows
with exact sheet/row locations, validates the file's own structure and reports every bad row
before the planner reads any current state. Nothing here writes.
"""

import csv
import datetime
import hashlib
import io
import json
import unicodedata
import zipfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from cya.kits.library_files import _neutralize, _unneutralize

IMPORT_ORDER = (
    "catalog",
    "variants",
    "locations",
    "suppliers",
    "units",
    "barcodes",
    "opening_balances",
    "thresholds",
    "receipts",
    "receipt_lines",
    "counts",
    "count_lines",
    "supplier_prices",
)
COLUMNS = {
    "catalog": (
        "item_internal_id",
        "name",
        "base_unit",
        "description",
        "category",
        "alternate_names",
        "notes",
        "kind",
        "tracking_mode",
        "lot_policy",
        "expiry_policy",
        "expiry_warning_days",
        "active",
    ),
    "variants": (
        "item_internal_id",
        "variant_internal_id",
        "attributes",
        "lot_policy",
        "expiry_policy",
        "notes",
        "active",
    ),
    "locations": ("parent_path", "name", "kind", "state"),
    "suppliers": (
        "name",
        "supplier_type",
        "contact_person",
        "email",
        "phone",
        "address",
        "website",
        "account_number",
        "notes",
        "active",
    ),
    "units": (
        "item_internal_id",
        "variant_internal_id",
        "unit",
        "base_quantity",
        "state",
    ),
    "barcodes": (
        "code",
        "item_internal_id",
        "variant_internal_id",
        "unit",
        "state",
    ),
    "opening_balances": (
        "opening_key",
        "item_internal_id",
        "variant_internal_id",
        "location_path",
        "quantity",
        "unit",
        "lot",
        "expiry",
        "unit_cost",
    ),
    "thresholds": (
        "scope",
        "location_path",
        "item_internal_id",
        "variant_internal_id",
        "minimum",
        "target",
        "maximum",
        "clear",
    ),
    "receipts": (
        "receipt_key",
        "source_type",
        "supplier_name",
        "source_text",
        "receipt_type",
        "received_on",
        "reference",
        "notes",
        "receiver_id",
    ),
    "receipt_lines": (
        "receipt_key",
        "line_number",
        "item_internal_id",
        "variant_internal_id",
        "quantity",
        "unit",
        "location_path",
        "lot",
        "expiry",
        "unit_cost",
    ),
    "counts": (
        "count_key",
        "scope_location_path",
        "category",
        "item_internal_id",
        "variant_internal_id",
        "title",
        "note",
    ),
    "count_lines": (
        "count_key",
        "line_number",
        "location_path",
        "item_internal_id",
        "variant_internal_id",
        "lot",
        "expiry",
        "counted_quantity",
        "finding",
    ),
    "supplier_prices": (
        "supplier_name",
        "item_internal_id",
        "variant_internal_id",
        "supplier_item_code",
        "price",
        "quoted_on",
    ),
}
MAX_FILE_BYTES = 5_000_000
MAX_ROWS = 20_000
MAX_COLUMNS = 40
MAX_CELL_CHARS = 4000
MAX_ZIP_ENTRIES = 32
MAX_WORKBOOK_SHEETS = 32
MAX_XLSX_UNCOMPRESSED = 50_000_000
TEXT_LIMITS = {
    "catalog": {
        "item_internal_id": 64,
        "name": 200,
        "base_unit": 40,
        "description": 2000,
        "category": 100,
        "notes": 2000,
    },
    "variants": {"item_internal_id": 64, "variant_internal_id": 64, "notes": 2000},
    "locations": {"name": 200},
    "suppliers": {
        "name": 200,
        "supplier_type": 100,
        "contact_person": 200,
        "email": 254,
        "phone": 40,
        "address": 1000,
        "website": 300,
        "account_number": 100,
        "notes": 2000,
    },
    "units": {
        "item_internal_id": 64,
        "variant_internal_id": 64,
        "unit": 40,
    },
    "barcodes": {"code": 128, "item_internal_id": 64, "variant_internal_id": 64, "unit": 40},
    "opening_balances": {
        "opening_key": 160,
        "item_internal_id": 64,
        "variant_internal_id": 64,
        "lot": 100,
    },
    "thresholds": {"item_internal_id": 64, "variant_internal_id": 64},
    "receipts": {
        "receipt_key": 160,
        "supplier_name": 200,
        "source_text": 200,
        "receipt_type": 100,
        "reference": 200,
        "notes": 2000,
    },
    "receipt_lines": {
        "receipt_key": 160,
        "item_internal_id": 64,
        "variant_internal_id": 64,
        "lot": 100,
    },
    "counts": {
        "count_key": 160,
        "category": 100,
        "item_internal_id": 64,
        "variant_internal_id": 64,
        "title": 200,
        "note": 2000,
    },
    "count_lines": {
        "count_key": 160,
        "item_internal_id": 64,
        "variant_internal_id": 64,
        "lot": 100,
    },
    "supplier_prices": {
        "supplier_name": 200,
        "item_internal_id": 64,
        "variant_internal_id": 64,
        "supplier_item_code": 100,
    },
}


@dataclass(frozen=True)
class Source:
    sheet: str
    row: int


@dataclass(frozen=True)
class ImportRow:
    kind: str
    key: str
    values: dict[str, object]
    source: Source


@dataclass(frozen=True)
class RowError:
    kind: str
    source: Source
    code: str


@dataclass(frozen=True)
class ParsedImport:
    rows: tuple[ImportRow, ...]
    errors: tuple[RowError, ...]
    file_digest: str
    file_type: str
    formats: tuple[str, ...]

    @property
    def ok(self):
        return not self.errors


class RowInvalid(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, str):
        return value
    return str(value)


def _clean(value):
    return _text(value).strip()


def _json(value, code, *, kind=list, empty=None):
    value = _clean(value)
    if not value:
        return empty
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        raise RowInvalid(code) from None
    if not isinstance(parsed, kind):
        raise RowInvalid(code)
    return parsed


def _strings(value, code, *, allow_empty=False):
    if not isinstance(value, list):
        raise RowInvalid(code)
    result = []
    for item in value:
        if not isinstance(item, str):
            raise RowInvalid(code)
        item = item.strip()
        if not item:
            raise RowInvalid(code)
        if item not in result:
            result.append(item)
    if not allow_empty and not result:
        raise RowInvalid(code)
    return result


def _path(value, code, *, allow_empty=False):
    return tuple(_strings(value, code, allow_empty=allow_empty))


def _integer(value, code, *, minimum=1, maximum=1_000_000_000):
    value = _clean(value)
    if not value:
        raise RowInvalid(code)
    if not value.isascii() or not value.isdigit():
        raise RowInvalid(code)
    try:
        number = int(value)
    except ValueError:
        raise RowInvalid(code) from None
    if not minimum <= number <= maximum:
        raise RowInvalid(code)
    return number


def _optional_integer(value, code, *, minimum=0, maximum=10**12):
    value = _clean(value)
    if not value:
        return None
    return _integer(value, code, minimum=minimum, maximum=maximum)


def _boolean(value, code):
    value = _clean(value).upper()
    if value not in {"TRUE", "FALSE"}:
        raise RowInvalid(code)
    return value == "TRUE"


def _date(value, code):
    value = _clean(value)
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except ValueError:
        raise RowInvalid(code) from None


def _required_date(value, code):
    result = _date(value, code)
    if result is None:
        raise RowInvalid(code)
    return result


def _choice(value, choices, code, *, empty=False):
    value = _clean(value)
    if empty and not value:
        return ""
    if value not in choices:
        raise RowInvalid(code)
    return value


def _length(values, limits):
    for field, limit in limits.items():
        value = values.get(field)
        if isinstance(value, str) and len(value) > limit:
            raise RowInvalid(f"INVALID_{field.upper()}")


def _supplier_key(name):
    return unicodedata.normalize("NFC", " ".join(name.split())).casefold()


def _unit_key(name):
    return unicodedata.normalize("NFC", " ".join(name.split())).casefold()


def _path_text(path):
    return json.dumps(list(path), ensure_ascii=False, separators=(",", ":"))


def _key_text(*parts):
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def _decimal(value, code):
    value = _clean(value)
    if not value:
        return None
    if value.startswith(("=", "+", "@")):
        raise RowInvalid(code)
    try:
        whole, dot, fraction = value.partition(".")
    except AttributeError:
        raise RowInvalid(code) from None
    if (
        not whole.isascii()
        or not whole.isdigit()
        or (dot and (not fraction.isascii() or not fraction.isdigit() or len(fraction) > 4))
    ):
        raise RowInvalid(code)
    try:
        return str(Decimal(value).quantize(Decimal("0.0001")))
    except InvalidOperation:
        raise RowInvalid(code) from None


def _parse_values(kind, raw):
    limits = TEXT_LIMITS.get(kind, {})
    values = {column: _text(raw.get(column)) for column in COLUMNS[kind]}
    _length(values, limits)
    if kind == "catalog":
        values["alternate_names"] = _strings(
            _json(values["alternate_names"], "INVALID_ALTERNATE_NAMES", empty=[]),
            "INVALID_ALTERNATE_NAMES",
            allow_empty=True,
        )
        values["expiry_warning_days"] = _json(
            values["expiry_warning_days"], "INVALID_WARNING_DAYS", empty=None
        )
        if values["expiry_warning_days"] is not None and (
            not isinstance(values["expiry_warning_days"], list)
            or any(
                isinstance(item, bool) or not isinstance(item, int) or item < 0
                for item in values["expiry_warning_days"]
            )
        ):
            raise RowInvalid("INVALID_WARNING_DAYS")
        values["kind"] = _choice(
            values["kind"], {"INVENTORY", "NON_STOCK", "SERVICE"}, "INVALID_CATALOG_KIND"
        )
        if values["kind"] == "INVENTORY":
            for field in ("tracking_mode", "lot_policy", "expiry_policy"):
                if values[field]:
                    values[field] = _choice(
                        values[field],
                        {"CONSUMABLE", "RETURNABLE", "INDIVIDUAL"}
                        if field == "tracking_mode"
                        else {"NOT_TRACKED", "OPTIONAL", "REQUIRED"},
                        "INVALID_POLICY",
                    )
        if values["active"]:
            values["active"] = _boolean(values["active"], "INVALID_ACTIVE")
        else:
            values["active"] = True
        return values
    if kind == "variants":
        values["attributes"] = _json(
            values["attributes"], "INVALID_VARIANT_ATTRIBUTES", kind=dict, empty={}
        )
        if values["attributes"] and any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in values["attributes"].items()
        ):
            raise RowInvalid("INVALID_VARIANT_ATTRIBUTES")
        if values["active"]:
            values["active"] = _boolean(values["active"], "INVALID_ACTIVE")
        else:
            values["active"] = True
        return values
    if kind == "locations":
        values["parent_path"] = _path(
            _json(values["parent_path"], "INVALID_LOCATION_PATH", empty=[]),
            "INVALID_LOCATION_PATH",
            allow_empty=True,
        )
        values["kind"] = _choice(
            values["kind"] or "ORDINARY", {"ORDINARY", "QUARANTINE"}, "INVALID_LOCATION_KIND"
        )
        values["state"] = _choice(
            values["state"] or "ACTIVE", {"ACTIVE", "RETIRED"}, "INVALID_LOCATION_STATE"
        )
        return values
    if kind == "suppliers":
        if values["active"]:
            values["active"] = _boolean(values["active"], "INVALID_ACTIVE")
        else:
            values["active"] = True
        return values
    if kind == "units":
        values["base_quantity"] = _integer(
            values["base_quantity"], "INVALID_CONVERSION", maximum=1_000_000
        )
        values["state"] = _choice(
            values["state"] or "ACTIVE", {"ACTIVE", "RETIRED"}, "INVALID_UNIT_STATE"
        )
        return values
    if kind == "barcodes":
        values["state"] = _choice(
            values["state"] or "ACTIVE", {"ACTIVE", "RETIRED"}, "INVALID_BARCODE_STATE"
        )
        return values
    if kind == "opening_balances":
        values["location_path"] = _path(
            _json(values["location_path"], "INVALID_LOCATION_PATH"), "INVALID_LOCATION_PATH"
        )
        values["quantity"] = _integer(values["quantity"], "INVALID_QUANTITY")
        values["expiry"] = _date(values["expiry"], "INVALID_EXPIRY")
        values["unit_cost"] = _decimal(values["unit_cost"], "INVALID_COST")
        return values
    if kind == "thresholds":
        values["scope"] = _choice(
            values["scope"], {"DIRECT", "SUBTREE", "AGENCY"}, "INVALID_THRESHOLD_SCOPE"
        )
        if values["scope"] == "AGENCY":
            if _clean(values["location_path"]):
                raise RowInvalid("INVALID_THRESHOLD_SCOPE")
            values["location_path"] = ()
        else:
            values["location_path"] = _path(
                _json(values["location_path"], "INVALID_LOCATION_PATH"),
                "INVALID_LOCATION_PATH",
            )
        for field in ("minimum", "target", "maximum"):
            values[field] = _optional_integer(values[field], "INVALID_LEVELS")
        if values["clear"]:
            values["clear"] = _boolean(values["clear"], "INVALID_CLEAR")
        else:
            values["clear"] = False
        if values["clear"]:
            if any(values[field] is not None for field in ("minimum", "target", "maximum")):
                raise RowInvalid("INVALID_LEVELS")
        elif all(values[field] is None for field in ("minimum", "target", "maximum")):
            raise RowInvalid("NO_LEVEL_SET")
        elif any(
            first is not None and second is not None and first > second
            for first, second in (
                (values["minimum"], values["target"]),
                (values["target"], values["maximum"]),
                (values["minimum"], values["maximum"]),
            )
        ):
            raise RowInvalid("INVALID_LEVELS")
        return values
    if kind == "receipts":
        values["source_type"] = _choice(
            values["source_type"], {"SUPPLIER", "OTHER"}, "INVALID_SOURCE_TYPE"
        )
        values["received_on"] = _required_date(values["received_on"], "INVALID_RECEIVED_ON")
        if values["source_type"] == "SUPPLIER":
            if not _clean(values["supplier_name"]) or _clean(values["source_text"]):
                raise RowInvalid("SUPPLIER_REQUIRED")
        elif _clean(values["supplier_name"]) or not _clean(values["source_text"]):
            raise RowInvalid("SOURCE_TEXT_REQUIRED")
        return values
    if kind == "receipt_lines":
        values["line_number"] = _integer(values["line_number"], "INVALID_LINE_NUMBER")
        values["location_path"] = _path(
            _json(values["location_path"], "INVALID_LOCATION_PATH"), "INVALID_LOCATION_PATH"
        )
        values["quantity"] = _integer(values["quantity"], "INVALID_QUANTITY")
        values["expiry"] = _date(values["expiry"], "INVALID_EXPIRY")
        values["unit_cost"] = _decimal(values["unit_cost"], "INVALID_COST")
        return values
    if kind == "counts":
        values["scope_location_path"] = _path(
            _json(values["scope_location_path"], "INVALID_LOCATION_PATH"),
            "INVALID_LOCATION_PATH",
        )
        if _clean(values["category"]) and _clean(values["item_internal_id"]):
            raise RowInvalid("INVALID_SCOPE")
        return values
    if kind == "count_lines":
        values["line_number"] = _integer(values["line_number"], "INVALID_LINE_NUMBER")
        values["location_path"] = _path(
            _json(values["location_path"], "INVALID_LOCATION_PATH"), "INVALID_LOCATION_PATH"
        )
        values["counted_quantity"] = _integer(
            values["counted_quantity"], "INVALID_QUANTITY", minimum=0, maximum=10_000_000
        )
        values["expiry"] = _date(values["expiry"], "INVALID_EXPIRY")
        values["finding"] = _choice(
            values["finding"] or "COUNTED",
            {"COUNTED", "UNEXPECTED", "NOT_FOUND"},
            "INVALID_FINDING",
        )
        if values["finding"] == "NOT_FOUND" and values["counted_quantity"] != 0:
            raise RowInvalid("INVALID_FINDING")
        return values
    if kind == "supplier_prices":
        values["price"] = _decimal(values["price"], "INVALID_PRICE")
        if values["price"] is None:
            raise RowInvalid("INVALID_PRICE")
        values["quoted_on"] = _required_date(values["quoted_on"], "INVALID_QUOTE_DATE")
        return values
    raise AssertionError(kind)


def _key(kind, values):
    if kind == "catalog":
        return _key_text(values["item_internal_id"])
    if kind == "variants":
        return _key_text(values["variant_internal_id"])
    if kind == "locations":
        return _path_text((*values["parent_path"], values["name"]))
    if kind == "suppliers":
        return _key_text(_supplier_key(values["name"]))
    if kind == "units":
        return _key_text(
            values["item_internal_id"],
            values["variant_internal_id"],
            _unit_key(values["unit"]),
        )
    if kind == "barcodes":
        return _key_text(values["code"])
    if kind == "opening_balances":
        return _key_text(values["opening_key"])
    if kind == "thresholds":
        return _key_text(
            values["scope"],
            values["location_path"],
            values["item_internal_id"],
            values["variant_internal_id"],
        )
    if kind == "receipts":
        return _key_text(values["receipt_key"])
    if kind == "receipt_lines":
        return _key_text(values["receipt_key"], values["line_number"])
    if kind == "counts":
        return _key_text(values["count_key"])
    if kind == "count_lines":
        return _key_text(values["count_key"], values["line_number"])
    if kind == "supplier_prices":
        return _key_text(
            _supplier_key(values["supplier_name"]),
            values["item_internal_id"],
            values["variant_internal_id"],
            values["supplier_item_code"],
            values["quoted_on"],
            values["price"],
        )
    raise AssertionError(kind)


def _required(kind, values):
    fields = {
        "catalog": ("item_internal_id", "name", "base_unit", "kind"),
        "variants": ("item_internal_id", "variant_internal_id", "attributes"),
        "locations": ("name",),
        "suppliers": ("name",),
        "units": ("item_internal_id", "unit", "base_quantity"),
        "barcodes": ("code", "item_internal_id"),
        "opening_balances": ("opening_key", "item_internal_id", "location_path", "quantity"),
        "thresholds": ("scope", "item_internal_id"),
        "receipts": ("receipt_key", "source_type", "receipt_type", "received_on"),
        "receipt_lines": (
            "receipt_key",
            "line_number",
            "item_internal_id",
            "quantity",
            "location_path",
        ),
        "counts": ("count_key", "scope_location_path"),
        "count_lines": ("count_key", "line_number", "location_path", "item_internal_id"),
        "supplier_prices": ("supplier_name", "item_internal_id", "price", "quoted_on"),
    }[kind]
    for field in fields:
        value = values[field]
        if value is None or value == "" or value == () or value == {}:
            raise RowInvalid(f"{field.upper()}_REQUIRED")


def _source_name(kind):
    return kind


def _append_row(rows, errors, kind, raw, source):
    try:
        values = _parse_values(kind, raw)
        _required(kind, values)
        key = _key(kind, values)
    except RowInvalid as error:
        errors.append(RowError(kind, source, error.code))
        return
    for field, value in values.items():
        if isinstance(value, str) and len(value) > TEXT_LIMITS.get(kind, {}).get(
            field, MAX_CELL_CHARS
        ):
            errors.append(RowError(kind, source, f"INVALID_{field.upper()}"))
            return
    rows.append(ImportRow(kind, key, values, source))


def _cross_check(rows, errors):
    by_kind = {kind: [row for row in rows if row.kind == kind] for kind in IMPORT_ORDER}
    keys = set()
    for row in rows:
        identity = (row.kind, row.key)
        if identity in keys:
            errors.append(RowError(row.kind, row.source, "DUPLICATE_ROW"))
        keys.add(identity)
    item_ids = {row.values["item_internal_id"] for row in by_kind["catalog"]}
    variant_ids = {row.values["variant_internal_id"] for row in by_kind["variants"]}
    for row in rows:
        if row.kind == "variants":
            if row.values["variant_internal_id"] in item_ids:
                errors.append(RowError(row.kind, row.source, "INTERNAL_ID_EXISTS"))
            if row.values["item_internal_id"] not in item_ids:
                # Existing catalog records may supply this parent; the planner checks them.
                pass
        if row.kind == "catalog" and row.values["item_internal_id"] in variant_ids:
            errors.append(RowError(row.kind, row.source, "INTERNAL_ID_EXISTS"))
    headers = {row.values["receipt_key"] for row in by_kind["receipts"]}
    for row in by_kind["receipt_lines"]:
        if row.values["receipt_key"] not in headers:
            errors.append(RowError(row.kind, row.source, "RECEIPT_KEY_NOT_FOUND"))
    headers = {row.values["count_key"] for row in by_kind["counts"]}
    for row in by_kind["count_lines"]:
        if row.values["count_key"] not in headers:
            errors.append(RowError(row.kind, row.source, "COUNT_KEY_NOT_FOUND"))
    return [row for row in rows if not any(error.source == row.source for error in errors)]


def _csv_quotes_valid(text):
    """A quote may start a field or escape another quote, never sit in an unquoted field."""
    index = 0
    length = len(text)
    field_start = True
    quoted = False
    after_quote = False
    while index < length:
        char = text[index]
        if quoted:
            if char == '"':
                if index + 1 < length and text[index + 1] == '"':
                    index += 2
                    continue
                quoted = False
                after_quote = True
                index += 1
                continue
            index += 1
            continue
        if after_quote:
            if char == ",":
                field_start = True
                after_quote = False
                index += 1
                continue
            if char in "\r\n":
                field_start = True
                after_quote = False
                index += 2 if char == "\r" and index + 1 < length and text[index + 1] == "\n" else 1
                continue
            return False
        if char == '"':
            if not field_start:
                return False
            quoted = True
            field_start = False
            index += 1
            continue
        if char == ",":
            field_start = True
            index += 1
            continue
        if char in "\r\n":
            field_start = True
            index += 2 if char == "\r" and index + 1 < length and text[index + 1] == "\n" else 1
            continue
        field_start = False
        index += 1
    return not quoted


def _read_csv_bytes(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise RowInvalid("INVALID_UTF8") from None
    if "\x00" in text or not _csv_quotes_valid(text):
        raise RowInvalid("INVALID_CSV")
    try:
        return list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error:
        raise RowInvalid("INVALID_CSV") from None


def _parse_csv(kind, data, sheet):
    rows, errors = [], []
    try:
        records = _read_csv_bytes(data)
    except RowInvalid as error:
        return [], [RowError(kind, Source(sheet, 0), error.code)]
    if not records:
        return [], [RowError(kind, Source(sheet, 0), "EMPTY_FILE")]
    if len(records) > MAX_ROWS + 1:
        return [], [RowError(kind, Source(sheet, 0), "TOO_MANY_ROWS")]
    header = tuple(cell.strip() for cell in records[0])
    if header != COLUMNS[kind]:
        return [], [RowError(kind, Source(sheet, 1), "INVALID_HEADER")]
    for number, cells in enumerate(records[1:], start=2):
        if not cells or all(not cell.strip() for cell in cells):
            continue
        if len(cells) != len(COLUMNS[kind]) or any(len(cell) > MAX_CELL_CHARS for cell in cells):
            errors.append(RowError(kind, Source(sheet, number), "INVALID_ROW"))
            continue
        _append_row(
            rows,
            errors,
            kind,
            dict(
                zip(
                    COLUMNS[kind],
                    [_unneutralize(cell) for cell in cells],
                    strict=True,
                )
            ),
            Source(sheet, number),
        )
    return rows, errors


def _xlsx_cell(value):
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)


def _parse_xlsx(data):
    try:
        from openpyxl import load_workbook
    except ImportError:
        return [], [RowError("", Source("", 0), "XLSX_UNAVAILABLE")]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_XLSX_UNCOMPRESSED:
                return [], [RowError("", Source("", 0), "FILE_TOO_LARGE")]
    except zipfile.BadZipFile:
        return [], [RowError("", Source("", 0), "INVALID_XLSX")]
    try:
        workbook = load_workbook(
            io.BytesIO(data), read_only=True, data_only=False, keep_links=False, rich_text=False
        )
    except Exception:
        return [], [RowError("", Source("", 0), "INVALID_XLSX")]
    rows, errors = [], []
    try:
        if len(workbook.sheetnames) > MAX_WORKBOOK_SHEETS:
            return [], [RowError("", Source("", 0), "TOO_MANY_SHEETS")]
        for sheet in workbook.worksheets:
            if sheet.title not in COLUMNS:
                errors.append(RowError("", Source(sheet.title, 0), "UNKNOWN_SHEET"))
                continue
            kind = sheet.title
            if (sheet.max_row or 0) > MAX_ROWS + 1 or (sheet.max_column or 0) > MAX_COLUMNS:
                errors.append(RowError(kind, Source(sheet.title, 0), "TOO_MANY_ROWS"))
                continue
            values = sheet.iter_rows(values_only=False)
            try:
                header_cells = next(values)
            except StopIteration:
                errors.append(RowError(kind, Source(sheet.title, 0), "EMPTY_FILE"))
                continue
            header = tuple(_clean(cell.value) for cell in header_cells)
            if header != COLUMNS[kind]:
                errors.append(RowError(kind, Source(sheet.title, 1), "INVALID_HEADER"))
                continue
            for number, cells in enumerate(values, start=2):
                raw = {}
                formula = False
                for column, cell in zip(COLUMNS[kind], cells, strict=False):
                    if cell.data_type == "f":
                        formula = True
                    raw[column] = _unneutralize(_xlsx_cell(cell.value))
                if all(not value.strip() for value in raw.values()):
                    continue
                if formula:
                    errors.append(
                        RowError(kind, Source(sheet.title, number), "FORMULA_NOT_ALLOWED")
                    )
                    continue
                _append_row(rows, errors, kind, raw, Source(sheet.title, number))
    finally:
        workbook.close()
    return rows, errors


def _sort_rows(rows):
    order = {kind: index for index, kind in enumerate(IMPORT_ORDER)}
    return sorted(rows, key=lambda row: (order[row.kind], row.source.sheet, row.source.row))


def parse_upload(filename, data):
    """Parse one CSV, one .zip of named CSV templates, or one .xlsx workbook.

    The returned rows are typed and sorted by dependency order. ``errors`` includes file-level
    problems (sheet name empty, row 0) and every invalid/duplicate row with its sheet and row.
    """
    if not isinstance(data, bytes):
        raise TypeError("upload data must be bytes")
    if len(data) > MAX_FILE_BYTES:
        return ParsedImport(
            (),
            (RowError("", Source("", 0), "FILE_TOO_LARGE"),),
            hashlib.sha256(data).hexdigest(),
            "",
            (),
        )
    digest = hashlib.sha256(data).hexdigest()
    lower = (filename or "").lower()
    rows, errors = [], []
    file_type = ""
    formats = []
    if lower.endswith(".xlsx") or lower.endswith(".xlsm"):
        if lower.endswith(".xlsm"):
            return ParsedImport(
                (), (RowError("", Source("", 0), "MACRO_NOT_ALLOWED"),), digest, "xlsx", ()
            )
        file_type = "xlsx"
        formats = ["xlsx"]
        rows, errors = _parse_xlsx(data)
    elif lower.endswith(".zip"):
        file_type = "zip"
        formats = ["csv"]
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                infos = archive.infolist()
                if len(infos) > MAX_ZIP_ENTRIES:
                    raise RowInvalid("TOO_MANY_FILES")
                names = set()
                total = 0
                for info in infos:
                    if info.is_dir() or info.filename in names:
                        raise RowInvalid("INVALID_ZIP")
                    names.add(info.filename)
                    if info.filename.startswith(("/", "\\")) or ".." in info.filename.split("/"):
                        raise RowInvalid("INVALID_ZIP")
                    if info.flag_bits & 0x1:
                        raise RowInvalid("ENCRYPTED_ZIP")
                    name = info.filename.removesuffix(".csv")
                    if name not in COLUMNS or info.filename != f"{name}.csv":
                        raise RowInvalid("UNKNOWN_FILE")
                    total += info.file_size
                    if total > MAX_FILE_BYTES:
                        raise RowInvalid("FILE_TOO_LARGE")
                for info in infos:
                    kind = info.filename.removesuffix(".csv")
                    found, problems = _parse_csv(kind, archive.read(info), kind)
                    rows.extend(found)
                    errors.extend(problems)
        except RowInvalid as error:
            errors.append(RowError("", Source("", 0), error.code))
        except (OSError, ValueError, zipfile.BadZipFile):
            errors.append(RowError("", Source("", 0), "INVALID_ZIP"))
    elif lower.endswith(".csv"):
        file_type = "csv"
        formats = ["csv"]
        kind = (filename.rsplit("/", 1)[-1])[: -len(".csv")]
        if kind not in COLUMNS:
            errors.append(RowError("", Source(filename, 0), "UNKNOWN_FILE"))
        else:
            found, problems = _parse_csv(kind, data, kind)
            rows.extend(found)
            errors.extend(problems)
    else:
        errors.append(RowError("", Source("", 0), "UNSUPPORTED_FILE"))
    rows = _sort_rows(rows)
    if not errors and not rows:
        errors.append(RowError("", Source("", 0), "EMPTY_IMPORT"))
    kept = _cross_check(rows, errors)
    return ParsedImport(tuple(kept), tuple(errors), digest, file_type, tuple(formats))


def _rendered(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, list | tuple | dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def render_csv(kind, records):
    """One CSV template/type as UTF-8 bytes, with spreadsheet formula neutralization."""
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(COLUMNS[kind])
    for record in records:
        writer.writerow(
            [_neutralize(_rendered(record.get(column, ""))) for column in COLUMNS[kind]]
        )
    return output.getvalue().encode("utf-8")


def render_csv_zip(records_by_kind):
    """A .zip with one named CSV per record type, never extracting a path."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for kind in IMPORT_ORDER:
            if kind in records_by_kind:
                archive.writestr(f"{kind}.csv", render_csv(kind, records_by_kind[kind]))
    return output.getvalue()


def _column_name(number):
    name = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        name = chr(65 + remainder) + name
    return name


def _xlsx_text(value):
    from xml.sax.saxutils import escape

    return escape(_neutralize(_rendered(value)), {'"': "&quot;"})


def _render_xlsx_in_memory(records_by_kind):
    """A minimal XLSX writer for read-only frames, which forbid openpyxl's temp files."""
    from xml.sax.saxutils import quoteattr

    kinds = [kind for kind in IMPORT_ORDER if kind in records_by_kind]
    sheets = []
    for _index, kind in enumerate(kinds, start=1):
        rows = [list(COLUMNS[kind])]
        for record in records_by_kind[kind]:
            rows.append([record.get(column, "") for column in COLUMNS[kind]])
        cells = []
        for row_number, row in enumerate(rows, start=1):
            values = []
            for column_number, value in enumerate(row, start=1):
                reference = f"{_column_name(column_number)}{row_number}"
                values.append(
                    f'<c r="{reference}" t="inlineStr"><is><t xml:space="preserve">'
                    f"{_xlsx_text(value)}</t></is></c>"
                )
            cells.append(f'<row r="{row_number}">{"".join(values)}</row>')
        sheets.append(
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{''.join(cells)}</sheetData></worksheet>"
        )
    workbook_sheets = "".join(
        f'<sheet name={quoteattr(kind)} sheetId="{index}" r:id="rId{index}"/>'
        for index, kind in enumerate(kinds, start=1)
    )
    relationships = "".join(
        f'<Relationship Id="rId{index}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{index}.xml"/>'
        for index in range(1, len(kinds) + 1)
    )
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for index in range(1, len(kinds) + 1)
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f"{overrides}</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{workbook_sheets}</sheets></workbook>",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{relationships}</Relationships>",
        )
        for index, sheet in enumerate(sheets, start=1):
            archive.writestr(f"xl/worksheets/sheet{index}.xml", sheet)
    return output.getvalue()


def render_xlsx(records_by_kind, *, in_memory=False):
    """An .xlsx workbook with one sheet per exported type and no formulas or links.

    Read-only frames use the in-memory writer because openpyxl creates temporary files, which
    those frames forbid.
    """
    if in_memory:
        return _render_xlsx_in_memory(records_by_kind)
    from openpyxl import Workbook

    workbook = Workbook(write_only=True)
    for kind in IMPORT_ORDER:
        if kind.endswith("_lines") and kind not in records_by_kind:
            continue
        if kind not in records_by_kind:
            continue
        sheet = workbook.create_sheet(kind)
        sheet.append(list(COLUMNS[kind]))
        for record in records_by_kind[kind]:
            sheet.append(
                [_neutralize(_rendered(record.get(column, ""))) for column in COLUMNS[kind]]
            )
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def render_templates(kinds=(), fmt="xlsx", *, in_memory=False):
    """Blank templates in the chosen format; empty record sets keep their headers."""
    chosen = tuple(kind for kind in IMPORT_ORDER if kind in set(kinds) or not kinds)
    records = {kind: () for kind in chosen}
    if fmt == "xlsx":
        return render_xlsx(records, in_memory=in_memory)
    if fmt == "csv":
        if len(chosen) == 1:
            return render_csv(chosen[0], ())
        return render_csv_zip(records)
    raise ValueError("unsupported template format")
