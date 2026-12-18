"""Offline parsing and rendering for inventory imports (SPEC IRP-4, issue #605)."""

import io
import zipfile

from django.test import SimpleTestCase

from cya.inventory.imports import (
    COLUMNS,
    IMPORT_ORDER,
    parse_upload,
    render_csv,
    render_templates,
    render_xlsx,
)


def record(sheet, **overrides):
    values = {column: "" for column in COLUMNS[sheet]}
    values.update(overrides)
    return values


def csv_bytes(kind, *rows):
    import csv

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(COLUMNS[kind])
    for row in rows:
        writer.writerow([row.get(column, "") for column in COLUMNS[kind]])
    return output.getvalue().encode()


class ImportParserTests(SimpleTestCase):
    def test_csv_rows_are_typed_and_sorted_by_dependency(self):
        catalog = record(
            "catalog",
            item_internal_id="GLV-1",
            name="Synthetic glove",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="OPTIONAL",
            expiry_policy="REQUIRED",
            alternate_names='["Nitrile", "Glove"]',
            active="TRUE",
        )
        variant = record(
            "variants",
            item_internal_id="GLV-1",
            variant_internal_id="GLV-1-S",
            attributes='{"Size":"S"}',
            lot_policy="",
            expiry_policy="NOT_TRACKED",
            active="TRUE",
        )
        variant_file = csv_bytes("variants", variant)
        parsed = parse_upload("variants.csv", variant_file)
        self.assertTrue(parsed.ok, parsed.errors)
        self.assertEqual(parsed.rows[0].key, '["GLV-1-S"]')
        self.assertEqual(parsed.rows[0].values["lot_policy"], "")

        parsed = parse_upload("catalog.csv", csv_bytes("catalog", catalog))
        self.assertTrue(parsed.ok, parsed.errors)
        self.assertEqual(parsed.rows[0].values["alternate_names"], ["Nitrile", "Glove"])
        self.assertIsNone(parsed.rows[0].values["expiry_warning_days"])

    def test_duplicate_rows_and_missing_receipt_headers_are_errors(self):
        first = record(
            "receipts",
            receipt_key="R1",
            source_type="OTHER",
            source_text="Synthetic donor",
            receipt_type="Donation",
            received_on="2026-12-01",
        )
        line = record(
            "receipt_lines",
            receipt_key="R2",
            line_number="1",
            item_internal_id="GLV-1",
            quantity="2",
            location_path='["Main", "Shelf"]',
        )
        parsed = parse_upload("receipts.csv", csv_bytes("receipts", first, first))
        self.assertFalse(parsed.ok)
        self.assertIn("DUPLICATE_ROW", {error.code for error in parsed.errors})
        parsed = parse_upload("receipt_lines.csv", csv_bytes("receipt_lines", line))
        self.assertFalse(parsed.ok)
        self.assertIn("RECEIPT_KEY_NOT_FOUND", {error.code for error in parsed.errors})

    def test_invalid_header_row_and_bounds_are_reported_with_locations(self):
        parsed = parse_upload("catalog.csv", b"not,the,header\n1,2,3\n")
        self.assertEqual(parsed.errors[0].code, "INVALID_HEADER")
        self.assertEqual(
            (parsed.errors[0].source.sheet, parsed.errors[0].source.row), ("catalog", 1)
        )
        row = record(
            "catalog",
            item_internal_id="X",
            name="bad",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="BOGUS",
            expiry_policy="OPTIONAL",
        )
        parsed = parse_upload("catalog.csv", csv_bytes("catalog", row))
        self.assertEqual({error.code for error in parsed.errors}, {"INVALID_POLICY"})
        self.assertEqual(parsed.errors[0].source.row, 2)
        parsed = parse_upload("unknown.csv", b"")
        self.assertEqual(parsed.errors[0].code, "UNKNOWN_FILE")
        parsed = parse_upload("x.exe", b"")
        self.assertEqual(parsed.errors[0].code, "UNSUPPORTED_FILE")

    def test_zip_has_only_named_csvs_and_no_paths(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("catalog.csv", csv_bytes("catalog", record("catalog")))
            archive.writestr("../evil.csv", b"x")
        parsed = parse_upload("import.zip", output.getvalue())
        self.assertEqual({error.code for error in parsed.errors}, {"INVALID_ZIP"})
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("unknown.csv", b"x")
        parsed = parse_upload("import.zip", output.getvalue())
        self.assertEqual({error.code for error in parsed.errors}, {"UNKNOWN_FILE"})

    def test_xlsx_reads_values_and_refuses_formulas_and_macros(self):
        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "catalog"
        sheet.append(COLUMNS["catalog"])
        values = record(
            "catalog",
            item_internal_id="GLV-1",
            name="Synthetic glove",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="OPTIONAL",
            expiry_policy="OPTIONAL",
        )
        sheet.append([values[column] for column in COLUMNS["catalog"]])
        output = io.BytesIO()
        workbook.save(output)
        workbook.close()
        parsed = parse_upload("catalog.xlsx", output.getvalue())
        self.assertTrue(parsed.ok, parsed.errors)
        self.assertEqual(parsed.rows[0].values["name"], "Synthetic glove")

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "catalog"
        sheet.append(COLUMNS["catalog"])
        values["name"] = "=1+1"
        sheet.append([values[column] for column in COLUMNS["catalog"]])
        output = io.BytesIO()
        workbook.save(output)
        workbook.close()
        parsed = parse_upload("catalog.xlsx", output.getvalue())
        self.assertEqual({error.code for error in parsed.errors}, {"FORMULA_NOT_ALLOWED"})
        parsed = parse_upload("catalog.xlsm", output.getvalue())
        self.assertEqual({error.code for error in parsed.errors}, {"MACRO_NOT_ALLOWED"})

    def test_xlsx_date_cells_are_read_as_dates(self):
        import datetime

        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "receipts"
        sheet.append(COLUMNS["receipts"])
        values = record(
            "receipts",
            receipt_key="R1",
            source_type="OTHER",
            source_text="Synthetic donor",
            receipt_type="Donation",
            received_on=datetime.date(2026, 12, 1),
        )
        sheet.append([values[column] for column in COLUMNS["receipts"]])
        output = io.BytesIO()
        workbook.save(output)
        workbook.close()
        parsed = parse_upload("receipts.xlsx", output.getvalue())
        self.assertTrue(parsed.ok, parsed.errors)
        self.assertEqual(parsed.rows[0].values["received_on"], "2026-12-01")

    def test_csv_row_limit_strict_quotes_and_ascii_numbers(self):
        import csv

        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(COLUMNS["suppliers"])
        for number in range(20_001):
            row = record("suppliers", name=f"Supplier {number}")
            writer.writerow([row[column] for column in COLUMNS["suppliers"]])
        parsed = parse_upload("suppliers.csv", output.getvalue().encode())
        self.assertIn("TOO_MANY_ROWS", {error.code for error in parsed.errors})

        parsed = parse_upload(
            "catalog.csv",
            b"item_internal_id,name,base_unit,description,category,alternate_names,notes,kind,"
            b"tracking_mode,lot_policy,expiry_policy,expiry_warning_days,active\n"
            b'X,"unterminated,each,INVENTORY,CONSUMABLE,NOT_TRACKED,NOT_TRACKED,TRUE\n',
        )
        self.assertIn("INVALID_CSV", {error.code for error in parsed.errors})

        row = record(
            "opening_balances",
            opening_key="OPEN-1",
            item_internal_id="GLV-1",
            location_path='["Shelf"]',
            quantity="²",
        )
        parsed = parse_upload("opening_balances.csv", csv_bytes("opening_balances", row))
        self.assertIn("INVALID_QUANTITY", {error.code for error in parsed.errors})

    def test_export_neutralizes_formula_cells_and_round_trips(self):
        original = record(
            "catalog",
            item_internal_id="X",
            name="=SUM(A1:A2)",
            base_unit="each",
            description="'=already marked",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="OPTIONAL",
            expiry_policy="OPTIONAL",
        )
        rendered = render_csv("catalog", [original])
        parsed = parse_upload("catalog.csv", rendered)
        self.assertTrue(parsed.ok, parsed.errors)
        self.assertEqual(parsed.rows[0].values["name"], "=SUM(A1:A2)")
        self.assertEqual(parsed.rows[0].values["description"], "'=already marked")
        workbook = render_xlsx({"catalog": [original]})
        parsed = parse_upload("export.xlsx", workbook)
        self.assertTrue(parsed.ok, parsed.errors)
        self.assertEqual(parsed.rows[0].values["name"], "=SUM(A1:A2)")
        self.assertEqual(parsed.rows[0].values["description"], "'=already marked")

    def test_templates_have_every_sheet_and_header(self):
        parsed = parse_upload("templates.xlsx", render_templates())
        self.assertEqual({error.code for error in parsed.errors}, {"EMPTY_IMPORT"})
        archive = zipfile.ZipFile(io.BytesIO(render_templates(fmt="csv")))
        self.assertEqual(set(archive.namelist()), {f"{kind}.csv" for kind in IMPORT_ORDER})
        self.assertEqual(
            archive.read("catalog.csv").decode().splitlines()[0],
            ",".join(COLUMNS["catalog"]),
        )
        self.assertTrue(render_templates(("catalog",), fmt="csv").startswith(b"item_internal_id,"))
