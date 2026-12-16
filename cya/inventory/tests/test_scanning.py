"""Barcode and QR scanning and labels (SPEC 10.6 CAT-9, VW-4; issue #583). Synthetic data only."""

import datetime
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory, SimpleTestCase

from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.inventory import catalog, scanning
from cya.inventory.commands import create_location, retire_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import CatalogBarcode, CatalogItem, ScanLabel
from cya.inventory.scan_views import labels, scan
from cya.inventory.tests.test_units import UnitCase
from cya.routing.modules import INVENTORY, test_agency_modules

TODAY = datetime.date(2026, 12, 16)
GTIN = "09506000134352"  # a valid synthetic GTIN-14 (check digit 2)
UPC = "012345678905"  # a valid synthetic UPC-A
GS = scanning.GS


class Gs1AndCode128Tests(SimpleTestCase):
    def test_gtins_are_checked_and_equivalent_forms_match(self):
        for value in (GTIN, UPC, "4006381333931", "96385074"):
            with self.subTest(value=value):
                self.assertTrue(scanning.gtin_valid(value))
        for value in ("09506000134353", "12345", "0950600013435A", "", None):
            with self.subTest(value=value):
                self.assertFalse(scanning.gtin_valid(value))
        self.assertEqual(
            scanning.gtin_forms(UPC), ["00012345678905", "0012345678905", "012345678905"]
        )
        self.assertEqual(
            scanning.gtin_forms("96385074"),
            ["00000096385074", "0000096385074", "000096385074", "96385074"],
        )

    def test_gs1_product_lot_and_expiry_are_read_in_every_form(self):
        expected = scanning.Gs1Data(gtin=GTIN, lot="AB-12", expiry=datetime.date(2027, 12, 31))
        for raw in (
            f"]C101{GTIN}17271231" + "10AB-12",
            f"]d201{GTIN}10AB-12{GS}17271231",
            f"{GS}01{GTIN}10AB-12{GS}17271231",
            f"(01){GTIN}(17)271231(10)AB-12",
            f"]Q301{GTIN}3103000150" + "17271231" + "10AB-12",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(scanning.parse_gs1(raw, today=TODAY), expected)
        # A lot or an expiry alone; day 00 is the month's last day.
        self.assertEqual(
            scanning.parse_gs1(f"]C101{GTIN}17280200", today=TODAY),
            scanning.Gs1Data(gtin=GTIN, lot="", expiry=datetime.date(2028, 2, 29)),
        )
        self.assertEqual(scanning.parse_gs1(f"(01){GTIN}(10)L 7", today=TODAY).lot, "L 7")
        # GS1's sliding century window.
        self.assertEqual(
            scanning.parse_gs1("(17)761231", today=TODAY).expiry, datetime.date(2076, 12, 31)
        )
        self.assertEqual(
            scanning.parse_gs1("(17)771231", today=TODAY).expiry, datetime.date(1977, 12, 31)
        )
        # Not GS1: plain codes are left to the catalog.
        for raw in (GTIN, "ABC-123", f"01{GTIN}17271231"):
            with self.subTest(raw=raw):
                self.assertIsNone(scanning.parse_gs1(raw, today=TODAY))

    def test_malformed_gs1_is_refused_never_guessed(self):
        for raw in (
            f"]C101{GTIN[:-1]}3",  # wrong check digit
            f"]C101{GTIN}17271331",  # month 13
            f"]C101{GTIN}17270230",  # 30 February
            f"]C101{GTIN}172712",  # truncated date
            f"]C101{GTIN}10" + "X" * 21,  # lot longer than 20
            f"]C101{GTIN}10{GS}",  # empty lot
            f"]C189{GTIN}",  # unknown application identifier
            f"(01){GTIN}(17)271231(17)281231",  # one AI with two values
            "(01)123",
            "(01)",
        ):
            with self.subTest(raw=raw), self.assertRaises(scanning.ScanError) as raised:
                scanning.parse_gs1(raw, today=TODAY)
            self.assertEqual(raised.exception.reason_code, "INVALID_GS1")

    def test_code128_encodes_set_b_with_its_check_symbol(self):
        # Published patterns: value 0, START A/B/C and STOP (ISO/IEC 15417).
        self.assertEqual(
            [scanning.CODE128[value] for value in (0, 103, 104, 105, 106)],
            ["212222", "211412", "211214", "211232", "2331112"],
        )
        self.assertEqual(len(set(scanning.CODE128)), 107)
        self.assertTrue(all(sum(map(int, pattern)) == 11 for pattern in scanning.CODE128[:106]))
        decode = {pattern: value for value, pattern in enumerate(scanning.CODE128)}
        for text in ("CYA7K2MQQXP", "A", "a b~!"):
            with self.subTest(text=text):
                widths = scanning.code128_modules(text)
                symbols = [
                    decode["".join(map(str, widths[i : i + 6]))]
                    for i in range(0, len(widths) - 7, 6)
                ]
                self.assertEqual("".join(map(str, widths[-7:])), scanning.CODE128[106])
                start, *data, check = symbols
                self.assertEqual(start, 104)
                self.assertEqual("".join(chr(value + 32) for value in data), text)
                weighted = start + sum(i * value for i, value in enumerate(data, 1))
                self.assertEqual(check, weighted % 103)
        svg = scanning.code128_svg("CYA7K2MQQXP")
        self.assertTrue(svg.startswith("<svg") and 'aria-label="Barcode CYA7K2MQQXP"' in svg)
        for text in ("", "é", "a\tb"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                scanning.code128_symbols(text)

    def test_label_codes_are_short_and_reserved(self):
        codes = {scanning.new_code() for _ in range(50)}
        self.assertEqual(len(codes), 50)
        self.assertTrue(all(scanning.LABEL_CODE.match(code) for code in codes))
        self.assertTrue(scanning.reserved("cya7k2mqqxp"))
        self.assertFalse(scanning.reserved("CYA7K2M9QX"))


class ScanCase(UnitCase):
    def setUp(self):
        super().setUp()
        self.item_id = self.create_item()
        self.shelf = self.location("Synthetic supply shelf")
        self.cabinet = self.location("Synthetic cabinet")

    def location(self, name, kind="ORDINARY"):
        return self.invoke(create_location, name=name, kind=kind).body["location_id"]

    def issue(self, kind, actor=None, **target):
        return self.invoke(scanning.issue_label, actor, kind=kind, **target).body["code"]

    def barcode(self, item_id, code, **extra):
        return self.invoke(catalog.add_barcode, item_id=item_id, code=code, **extra)

    def resolve(self, raw, user=None):
        return scanning.resolve(user or self.admin, raw, today=TODAY)

    def allow(self, permission, location_id=None, role="SUPERVISOR"):
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role=role,
                permission=permission,
                location_id=location_id,
                effect="ALLOW",
                **self.context(self.admin),
            )


class LabelTests(ScanCase):
    def test_each_kind_of_target_gets_one_label_that_reads_back(self):
        item = self.create_item(internal_id="SYN-KIT", name="Synthetic kit", lot_policy="OPTIONAL")
        parent = self.create_item(internal_id="SYN-GLV", name="Synthetic glove")
        small = self.add_variant(parent, "SYN-GLV-S", {"Size": "S"})
        box = self.add_unit(parent, "box", 100, variant_id=small)
        expiry = datetime.date(2030, 1, 31)
        targets = {
            "ITEM": {"item_id": item},
            "VARIANT": {"item_id": parent, "variant_id": small},
            "PACKAGING": {"item_id": parent, "variant_id": small, "unit_conversion_id": box},
            "LOCATION": {"location_id": self.shelf},
            "STOCK_GROUP": {
                "item_id": item,
                "location_id": self.shelf,
                "lot": "  L1 ",
                "expiry": expiry.isoformat(),
            },
        }
        codes = {kind: self.issue(kind, **target) for kind, target in targets.items()}
        self.assertEqual(len(set(codes.values())), 5)
        for kind, code in codes.items():
            with self.subTest(kind=kind):
                result = self.resolve(code.lower())
                self.assertEqual((result.kind, result.source, result.code), (kind, "LABEL", code))
        group = self.resolve(codes["STOCK_GROUP"])
        self.assertEqual(
            (str(group.item.pk), str(group.location.pk), group.lot, group.expiry),
            (item, self.shelf, "L1", expiry),
        )
        packaging = self.resolve(codes["PACKAGING"])
        self.assertEqual(
            (str(packaging.variant.pk), str(packaging.unit_conversion.pk)), (small, box)
        )
        # One target, one label; a second request is refused and changes nothing.
        self.assertEqual(
            self.refusal(scanning.issue_label, kind="ITEM", item_id=item), "LABEL_EXISTS"
        )
        self.assertEqual(ScanLabel.objects.count(), 5)
        row = ScanLabel.objects.get(code=codes["ITEM"])
        self.assertEqual(row.command.command_type, "SCAN_LABEL_ISSUE")
        audit = AuditEvent.objects.get(command=row.command, outcome="SUCCEEDED")
        self.assertEqual((audit.target_type, str(audit.target_id)), ("SCAN_LABEL", str(row.pk)))
        # A label stays readable after its record is retired, and says so.
        self.invoke(retire_location, location_id=self.shelf)
        self.assertEqual(self.resolve(codes["LOCATION"]).location.state, "RETIRED")

    def test_invalid_label_requests_are_refused(self):
        parent = self.create_item(internal_id="SYN-GLV", name="Synthetic glove")
        small = self.add_variant(parent, "SYN-GLV-S", {"Size": "S"})
        other = self.create_item(internal_id="SYN-OTHER", name="Synthetic other")
        other_unit = self.add_unit(other, "case", 10)
        service = self.create_item(
            internal_id="SYN-SVC",
            name="Synthetic service",
            kind="SERVICE",
            tracking_mode=None,
            lot_policy=None,
            expiry_policy=None,
        )
        lot_required = self.create_item(internal_id="SYN-LOT", lot_policy="REQUIRED")
        untracked = self.create_item(
            internal_id="SYN-PLAIN", lot_policy="NOT_TRACKED", expiry_policy="NOT_TRACKED"
        )
        for kind, target, reason in (
            ("SHELF", {"location_id": self.shelf}, "INVALID_LABEL"),
            ("ITEM", {"item_id": parent, "variant_id": small}, "INVALID_LABEL"),
            ("ITEM", {"item_id": parent, "location_id": self.shelf}, "INVALID_LABEL"),
            ("VARIANT", {"item_id": parent}, "INVALID_LABEL"),
            ("PACKAGING", {"item_id": parent}, "INVALID_LABEL"),
            ("PACKAGING", {"item_id": parent, "unit_conversion_id": other_unit}, "UNIT_NOT_FOUND"),
            ("VARIANT", {"item_id": other, "variant_id": small}, "CATALOG_VARIANT_NOT_FOUND"),
            ("ITEM", {"item_id": str(uuid4())}, "CATALOG_ITEM_NOT_FOUND"),
            ("LOCATION", {"location_id": str(uuid4())}, "LOCATION_NOT_FOUND"),
            ("LOCATION", {"location_id": self.shelf, "lot": "L1"}, "INVALID_LABEL"),
            ("STOCK_GROUP", {"item_id": parent, "location_id": self.shelf}, "VARIANT_REQUIRED"),
            # GLOVES require an expiry; a lot-required item requires a lot (LOT-1).
            (
                "STOCK_GROUP",
                {"item_id": self.item_id, "location_id": self.shelf, "lot": "L1"},
                "EXPIRY_REQUIRED",
            ),
            (
                "STOCK_GROUP",
                {"item_id": lot_required, "location_id": self.shelf, "expiry": "2030-01-31"},
                "LOT_REQUIRED",
            ),
            ("STOCK_GROUP", {"item_id": service, "location_id": self.shelf}, "ITEM_NOT_STOCKED"),
            (
                "STOCK_GROUP",
                {"item_id": untracked, "location_id": self.shelf, "lot": "L1"},
                "LOT_NOT_TRACKED",
            ),
            (
                "STOCK_GROUP",
                {"item_id": untracked, "location_id": self.shelf, "expiry": "2030-01-31"},
                "EXPIRY_NOT_TRACKED",
            ),
            (
                "STOCK_GROUP",
                {"item_id": self.item_id, "location_id": self.shelf, "expiry": "31/01/2030"},
                "INVALID_EXPIRY",
            ),
            (
                "STOCK_GROUP",
                {"item_id": self.item_id, "location_id": self.shelf, "lot": "L" * 101},
                "INVALID_LOT",
            ),
            (
                "STOCK_GROUP",
                {"item_id": self.item_id, "location_id": self.shelf, "lot": "L\n1"},
                "INVALID_LOT",
            ),
        ):
            with self.subTest(kind=kind, target=target):
                self.assertEqual(self.refusal(scanning.issue_label, kind=kind, **target), reason)
        self.assertFalse(ScanLabel.objects.exists())

    def test_issuing_needs_the_permission_for_its_kind_and_a_refusal_is_audited(self):
        for kind, target in (
            ("ITEM", {"item_id": self.item_id}),
            ("LOCATION", {"location_id": self.shelf}),
            ("STOCK_GROUP", {"item_id": self.item_id, "location_id": self.shelf}),
        ):
            with self.subTest(kind=kind), self.assertRaises(CommandDenied):
                self.issue(kind, actor=self.supervisor, **target)
        self.assertEqual(
            AuditEvent.objects.filter(
                action="SCAN_LABEL_ISSUE", outcome="DENIED", actor_user=self.supervisor
            ).count(),
            3,
        )
        self.allow("catalog")
        self.allow("manage_storage", self.shelf)
        self.allow("view_stock", self.cabinet)
        self.issue("ITEM", actor=self.supervisor, item_id=self.item_id)
        self.issue("LOCATION", actor=self.supervisor, location_id=self.shelf)
        self.issue(
            "STOCK_GROUP",
            actor=self.supervisor,
            item_id=self.item_id,
            location_id=self.cabinet,
            expiry="2030-01-31",
        )
        # The permission is at the location: not where it is not granted.
        with self.assertRaises(CommandDenied):
            self.issue("LOCATION", actor=self.supervisor, location_id=self.cabinet)

    def test_the_database_keeps_labels_consistent_unique_and_unchanged(self):
        code = self.issue("LOCATION", location_id=self.shelf)
        row = ScanLabel.objects.get()
        values = {
            field.attname: getattr(row, field.attname)
            for field in ScanLabel._meta.concrete_fields
            if field.attname != "id"
        }
        for change in (
            {"code": scanning.new_code()},  # the same target again
            {"code": code, "target_key": "0" * 64, "location_id": self.cabinet},
            {"code": scanning.new_code(), "location_id": self.cabinet},  # key not recomputed
            {"code": "CYA0000000O"},  # not base32
            {"code": scanning.new_code(), "kind": "ITEM", "item_id": self.item_id},
        ):
            with (
                self.subTest(change=change),
                transaction.atomic(),
                self.assertRaises(DatabaseError),
            ):
                ScanLabel.objects.create(**{**values, **change})
        with transaction.atomic(), self.assertRaises(DatabaseError):
            ScanLabel.objects.filter(pk=row.pk).update(lot="L9")
        with connection.cursor() as cursor, transaction.atomic(), self.assertRaises(DatabaseError):
            cursor.execute("DELETE FROM scan_label WHERE id=%s", [row.pk])
        # A label never takes a code the catalog assigns.
        CatalogBarcode.objects.create(
            organization=self.org,
            item_id=self.item_id,
            code="CYAAAAAAAAA",
            active_code="CYAAAAAAAAA",
        )
        cabinet_values = {
            **values,
            "code": "CYAAAAAAAAA",
            "location_id": self.cabinet,
            "target_key": scanning.target_key("LOCATION", location_id=self.cabinet),
        }
        with transaction.atomic(), self.assertRaises(DatabaseError):
            ScanLabel.objects.create(**cabinet_values)
        self.assertEqual(ScanLabel.objects.count(), 1)

    def test_another_agencys_records_are_not_labeled_or_read(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = CatalogItem.objects.create(
            organization=other,
            internal_id="SYN-FOREIGN",
            name="Other agency item",
            base_unit="each",
            kind="SERVICE",
        )
        self.assertEqual(
            self.refusal(scanning.issue_label, kind="ITEM", item_id=str(foreign.pk)),
            "CATALOG_ITEM_NOT_FOUND",
        )
        code = self.issue("ITEM", item_id=self.item_id)
        row = ScanLabel.objects.get()
        with transaction.atomic(), self.assertRaises(DatabaseError):
            ScanLabel.objects.filter(pk=row.pk).update(organization=other)
        # Another agency's user does not find this agency's label.
        stranger = User.objects.create(
            organization=other, email="stranger@example.test", display_name="Stranger"
        )
        self.assertIsNone(scanning.resolve(stranger, code))

    def test_concurrent_requests_for_one_target_issue_one_label(self):
        self.grant(self.supervisor, "ADMINISTRATOR")

        def issue(user):
            try:
                return self.issue("LOCATION", actor=user, location_id=self.shelf)
            except Exception as error:  # noqa: BLE001 (the loser's refusal is the result)
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(issue, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, str) for result in results), 1)
        self.assertEqual(ScanLabel.objects.count(), 1)


class ResolveTests(ScanCase):
    def test_catalog_codes_match_exactly_and_gtins_match_their_equivalent_forms(self):
        parent = self.create_item(internal_id="SYN-GLV", name="Synthetic glove")
        small = self.add_variant(parent, "SYN-GLV-S", {"Size": "S"})
        box = self.add_unit(self.item_id, "box", 100)
        self.barcode(self.item_id, UPC)
        self.barcode(parent, GTIN, variant_id=small)
        self.barcode(self.item_id, "Box-QR-7", unit_conversion_id=box)
        for raw, kind in (
            (UPC, "ITEM"),
            ("00012345678905", "ITEM"),
            ("0012345678905", "ITEM"),
            (GTIN, "VARIANT"),
            ("Box-QR-7", "PACKAGING"),
            (f"  {UPC}\n", "ITEM"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(self.resolve(raw).kind, kind)
        # Exact: case and partial codes do not match.
        for raw in ("box-qr-7", "Box-QR", "12345678905", "CYA7K2MQQXP"):
            with self.subTest(raw=raw):
                self.assertIsNone(self.resolve(raw))
        # GS1: the GTIN finds the record; lot and expiry come from the code.
        result = self.resolve(f"]C101{GTIN}17271231" + "10AB-12")
        self.assertEqual(
            (result.kind, result.source, str(result.variant.pk), result.lot, result.expiry),
            ("VARIANT", "GS1", small, "AB-12", datetime.date(2027, 12, 31)),
        )
        # A keyboard scanner that drops the identifier: read as GS1 when it parses as GS1.
        # Without separators the lot's end is unknown: fixed fields before it are read, the lot
        # and anything after it are not, and the result says so.
        expiry = datetime.date(2027, 12, 31)
        for raw, read, incomplete in (
            (f"01{GTIN}17271231" + "10AB-12", expiry, True),
            (f"01{GTIN}10AB-12" + "17271231", None, True),
            (f"01{GTIN}17271231", expiry, False),
        ):
            with self.subTest(raw=raw):
                dropped = self.resolve(raw)
                self.assertEqual(
                    (dropped.source, dropped.kind, dropped.lot, dropped.expiry, dropped.incomplete),
                    ("GS1", "VARIANT", "", read, incomplete),
                )
        # A GS1 code whose GTIN no record has is unknown, never matched to something else.
        self.assertIsNone(self.resolve(f"(01){'4006381333931'.zfill(14)}(10)L1"))
        # A retired barcode no longer reads.
        barcode = CatalogBarcode.objects.get(code="Box-QR-7")
        self.invoke(catalog.retire_barcode, item_id=self.item_id, barcode_id=str(barcode.pk))
        self.assertIsNone(self.resolve("Box-QR-7"))

    def test_unreadable_and_ambiguous_codes_are_refused(self):
        for raw, reason in (
            ("", "INVALID_CODE"),
            ("   ", "INVALID_CODE"),
            ("A" * 513, "INVALID_CODE"),
            ("AB\x00C", "INVALID_CODE"),
            (None, "INVALID_CODE"),
            (f"]C101{GTIN[:-1]}3", "INVALID_GS1"),
        ):
            with self.subTest(raw=raw), self.assertRaises(scanning.ScanError) as raised:
                self.resolve(raw)
            self.assertEqual(raised.exception.reason_code, reason)
        # Two records whose codes are equivalent GTIN forms (assigned before this rule) are
        # never chosen between.
        other = self.create_item(internal_id="SYN-OTHER", name="Synthetic other")
        self.barcode(self.item_id, UPC)
        CatalogBarcode.objects.create(
            organization=self.org, item_id=other, code="0012345678905", active_code="0012345678905"
        )
        with self.assertRaises(scanning.ScanError) as raised:
            self.resolve(UPC)
        self.assertEqual(raised.exception.reason_code, "AMBIGUOUS_CODE")
        # A user who may not see catalog items learns nothing about it: the code is unknown.
        self.allow("manage_storage", self.shelf)
        self.assertIsNone(self.resolve(UPC, self.supervisor))

    def test_a_user_reads_only_what_they_may_see(self):
        location_code = self.issue("LOCATION", location_id=self.shelf)
        group_code = self.issue(
            "STOCK_GROUP", item_id=self.item_id, location_id=self.shelf, expiry="2030-01-31"
        )
        item_code = self.issue("ITEM", item_id=self.item_id)
        self.barcode(self.item_id, UPC)
        # No grant: nothing reads.
        for raw in (location_code, group_code, item_code, UPC):
            with self.subTest(raw=raw):
                self.assertIsNone(self.resolve(raw, self.supervisor))
        # Storage at the cabinet only: the shelf stays absent.
        self.allow("manage_storage", self.cabinet)
        self.assertIsNone(self.resolve(location_code, self.supervisor))
        self.assertIsNone(self.resolve(item_code, self.supervisor))
        # Viewing stock at the shelf shows the shelf, its stock groups and items.
        self.allow("view_stock", self.shelf)
        for raw in (location_code, group_code, item_code, UPC):
            with self.subTest(raw=raw):
                self.assertIsNotNone(self.resolve(raw, self.supervisor))


class CatalogBarcodeRuleTests(ScanCase):
    def test_label_shaped_and_equivalent_gtin_codes_are_refused(self):
        other = self.create_item(internal_id="SYN-OTHER", name="Synthetic other")
        self.barcode(self.item_id, UPC)
        for code, reason in (
            ("CYA7K2MQQXP", "BARCODE_RESERVED"),
            ("cya7k2mqqxp", "BARCODE_RESERVED"),
            ("0012345678905", "BARCODE_ASSIGNED"),
            ("00012345678905", "BARCODE_ASSIGNED"),
            (UPC, "BARCODE_ASSIGNED"),
        ):
            with self.subTest(code=code):
                self.assertEqual(
                    self.refusal(catalog.add_barcode, item_id=other, code=code), reason
                )
        # Not a valid GTIN: only the exact code is taken.
        self.barcode(other, "012345678906")
        self.assertEqual(CatalogBarcode.objects.filter(state="ACTIVE").count(), 2)


class ScanPageTests(ScanCase):
    def call(self, view, user, method="get", data=None, path="/inventory/scan/"):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request)

    def test_scan_page_reports_known_unknown_and_unreadable_codes(self):
        self.barcode(self.item_id, UPC)
        page = self.call(scan, self.admin)
        self.assertContains(page, 'id="scan-code"')
        self.assertContains(page, "Use the camera")
        known = self.call(scan, self.admin, "post", {"code": UPC})
        self.assertContains(known, "Catalog item")
        self.assertContains(known, "a barcode assigned in the catalog")
        unknown = self.call(scan, self.admin, "post", {"code": "NO-SUCH-CODE"})
        self.assertContains(unknown, "Unknown code")
        self.assertContains(unknown, "Nothing was guessed")
        bad = self.call(scan, self.admin, "post", {"code": f"]C101{GTIN[:-1]}3"})
        self.assertContains(bad, "could not be read", status_code=400)
        shown = self.call(scan, self.admin, "post", {"code": f"]d201{GTIN}10A{GS}17271231"})
        self.assertContains(shown, "⟨GS⟩")

    def test_pages_need_an_inventory_permission_and_a_refusal_is_audited(self):
        for view, action in ((scan, "SCAN_INVENTORY_CODE"), (labels, "PRINT_INVENTORY_LABEL")):
            with self.subTest(action=action):
                response = self.call(view, self.supervisor)
                self.assertEqual(response.status_code, 403)
                self.assertTrue(
                    AuditEvent.objects.filter(
                        action=action, outcome="DENIED", actor_user=self.supervisor
                    ).exists()
                )
        self.allow("view_stock", self.shelf)
        self.assertEqual(self.call(scan, self.supervisor).status_code, 200)
        self.assertEqual(self.call(labels, self.supervisor).status_code, 200)
        # Labeling a location needs manage storage there.
        response = self.call(
            labels, self.supervisor, "get", {"kind": "LOCATION", "location": self.shelf}
        )
        self.assertEqual(response.status_code, 403)

    def test_labels_page_issues_shows_and_reprints_a_label(self):
        query = {"kind": "LOCATION", "location": self.shelf}
        before = self.call(labels, self.admin, "get", query, path="/inventory/labels/")
        self.assertContains(before, "Create the label")
        issued = self.call(labels, self.admin, "post", query, path="/inventory/labels/")
        code = ScanLabel.objects.get().code
        self.assertContains(issued, code)
        self.assertContains(issued, "<svg")
        self.assertContains(issued, "Synthetic supply shelf")
        again = self.call(labels, self.admin, "post", query, path="/inventory/labels/")
        self.assertContains(again, code)
        self.assertEqual(ScanLabel.objects.count(), 1)
        # A stock group is chosen by the item's internal ID.
        group = {
            "kind": "STOCK_GROUP",
            "internal_id": CatalogItem.objects.get(pk=self.item_id).internal_id,
            "location": self.cabinet,
            "lot": "L1",
            "expiry": "2030-01-31",
        }
        self.call(labels, self.admin, "post", group, path="/inventory/labels/")
        label = ScanLabel.objects.get(kind="STOCK_GROUP")
        self.assertEqual((label.lot, label.expiry), ("L1", datetime.date(2030, 1, 31)))
        missing = self.call(
            labels,
            self.admin,
            "get",
            {**group, "internal_id": "NO-SUCH-ID"},
            path="/inventory/labels/",
        )
        self.assertContains(
            missing, "No catalog item or variant has that internal ID.", status_code=409
        )
        bad = self.call(
            labels,
            self.admin,
            "get",
            {"kind": "LOCATION", "location": "x"},
            path="/inventory/labels/",
        )
        self.assertEqual(bad.status_code, 400)
