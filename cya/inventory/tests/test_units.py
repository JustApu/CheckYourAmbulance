"""Packaging units and conversions (SPEC 10.6 CAT-6, CAT-7, CAT-9; issue #581)."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import catalog, units
from cya.inventory.catalog_views import catalog_item as item_page
from cya.inventory.catalog_views import catalog_list as list_page
from cya.inventory.models import CatalogBarcode, CatalogEvent, CatalogItem, UnitConversion
from cya.inventory.tests.test_catalog import GLOVES, CatalogCase
from cya.routing.modules import INVENTORY, test_agency_modules


class UnitCase(CatalogCase):
    def add_unit(self, item_id, unit, base_quantity, variant_id=None, actor=None):
        return self.invoke(
            units.add_unit,
            actor,
            item_id=item_id,
            unit=unit,
            base_quantity=base_quantity,
            variant_id=variant_id,
        ).body["unit_conversion_id"]

    def retire_unit(self, item_id, unit_conversion_id):
        return self.invoke(
            units.retire_unit, item_id=item_id, unit_conversion_id=unit_conversion_id
        )

    def item(self, item_id):
        return CatalogItem.objects.get(pk=item_id)


class UnitCommandTests(UnitCase):
    def test_packaging_units_keep_history_and_are_retired_never_edited(self):
        item_id = self.create_item()
        box = self.add_unit(item_id, "  Box ", 100)
        self.retire_unit(item_id, box)
        new_box = self.add_unit(item_id, "box", 50)

        old, new = UnitConversion.objects.get(pk=box), UnitConversion.objects.get(pk=new_box)
        self.assertEqual(
            (old.unit, old.base_quantity, old.base_unit, old.state, old.active_unit_key),
            ("Box", 100, "each", "RETIRED", None),
        )
        self.assertEqual((new.base_quantity, new.state, new.active_unit_key), (50, "ACTIVE", "box"))
        events = list(CatalogEvent.objects.filter(item_id=item_id).order_by("sequence"))
        self.assertEqual(
            [(event.event_type, event.command.command_type) for event in events],
            [
                ("ITEM_CREATED", "CATALOG_ITEM_CREATE"),
                ("UNIT_ADDED", "CATALOG_UNIT_ADD"),
                ("UNIT_RETIRED", "CATALOG_UNIT_RETIRE"),
                ("UNIT_ADDED", "CATALOG_UNIT_ADD"),
            ],
        )
        self.assertEqual(
            events[1].snapshot,
            {
                "unit": "Box",
                "base_quantity": 100,
                "base_unit": "each",
                "variant_id": None,
                "state": "ACTIVE",
            },
        )
        self.assertEqual(events[2].snapshot["state"], "RETIRED")
        self.assertEqual(str(events[2].unit_conversion_id), box)
        audit = AuditEvent.objects.get(command=events[1].command, outcome="SUCCEEDED")
        self.assertEqual((audit.target_type, str(audit.target_id)), ("CATALOG_ITEM", item_id))

        # CAT-7: a conversion is never edited, reactivated or deleted, even directly.
        for change in (
            {"base_quantity": 10},
            {"unit": "Crate"},
            {"base_unit": "pair"},
            {"state": "ACTIVE", "active_unit_key": "box"},
        ):
            with (
                self.subTest(change=change),
                transaction.atomic(),
                self.assertRaises(DatabaseError),
            ):
                UnitConversion.objects.filter(pk=new_box if "state" not in change else box).update(
                    **change
                )
        with connection.cursor() as cursor, self.assertRaises(DatabaseError):
            cursor.execute("DELETE FROM unit_conversion WHERE id=%s", [box])
        self.assertEqual(UnitConversion.objects.get(pk=new_box).base_quantity, 50)

    def test_a_quantity_keeps_the_unit_and_conversion_it_was_entered_in(self):
        item_id = self.create_item()
        box = self.add_unit(item_id, "box", 100)
        item = self.item(item_id)
        entered = units.entered_quantity(item=item, quantity=3, unit_conversion_id=box)
        self.assertEqual(
            entered,
            {
                "quantity": 3,
                "unit": "box",
                "unit_conversion_id": box,
                "base_per_unit": 100,
                "base_quantity": 300,
            },
        )
        self.assertEqual(
            units.entered_quantity(item=item, quantity=7),
            {
                "quantity": 7,
                "unit": "each",
                "unit_conversion_id": None,
                "base_per_unit": 1,
                "base_quantity": 7,
            },
        )
        recorded = dict(entered)

        # Replacing the conversion applies only to later quantities (CAT-7).
        self.retire_unit(item_id, box)
        new_box = self.add_unit(item_id, "box", 50)
        self.assertEqual(entered, recorded)
        self.assertEqual(UnitConversion.objects.get(pk=box).base_quantity, 100)
        with self.assertRaises(CommandRefused) as raised:
            units.entered_quantity(item=item, quantity=3, unit_conversion_id=box)
        self.assertEqual(raised.exception.reason_code, "UNIT_NOT_AVAILABLE")
        self.assertEqual(
            units.entered_quantity(item=item, quantity=3, unit_conversion_id=new_box)[
                "base_quantity"
            ],
            150,
        )
        # The largest line, in the largest packaging unit, still fits a signed 64-bit integer.
        huge = self.add_unit(item_id, "pallet", 1000000)
        largest = units.entered_quantity(
            item=item, quantity=units.MAX_ENTERED_QUANTITY, unit_conversion_id=huge
        )["base_quantity"]
        self.assertEqual(largest, 10**12)
        self.assertLess(largest, 2**63)
        for quantity in (0, -1, True, 1.5, "3", units.MAX_ENTERED_QUANTITY + 1, 10**30):
            with self.subTest(quantity=quantity), self.assertRaises(CommandRefused) as raised:
                units.entered_quantity(item=item, quantity=quantity)
            self.assertEqual(raised.exception.reason_code, "INVALID_QUANTITY")

    def test_variants_use_their_own_units_and_otherwise_the_items(self):
        item_id = self.create_item()
        small = self.add_variant(item_id, "GLV-1-S", {"Size": "S"})
        medium = self.add_variant(item_id, "GLV-1-M", {"Size": "M"})
        item_box = self.add_unit(item_id, "box", 100)
        small_case = self.add_unit(item_id, "case", 1000, variant_id=small)
        medium_box = self.add_unit(item_id, "Box", 50, variant_id=medium)
        item = self.item(item_id)
        small_row, medium_row = item.variants.get(pk=small), item.variants.get(pk=medium)

        def names(variant):
            return [
                (str(row.pk), row.base_quantity) for row in units.available_units(item, variant)
            ]

        self.assertEqual(names(None), [(item_box, 100)])
        self.assertEqual(names(small_row), [(item_box, 100), (small_case, 1000)])
        self.assertEqual(names(medium_row), [(medium_box, 50)])
        self.assertEqual(
            units.entered_quantity(
                item=item, variant=small_row, quantity=2, unit_conversion_id=item_box
            )["base_quantity"],
            200,
        )
        for variant, unit_id in (
            (medium_row, item_box),
            (None, small_case),
            (small_row, medium_box),
        ):
            with self.subTest(unit=unit_id), self.assertRaises(CommandRefused) as raised:
                units.entered_quantity(
                    item=item, variant=variant, quantity=1, unit_conversion_id=unit_id
                )
            self.assertEqual(raised.exception.reason_code, "UNIT_NOT_AVAILABLE")
        event = CatalogEvent.objects.get(unit_conversion_id=medium_box)
        self.assertEqual((str(event.variant_id), event.snapshot["variant_id"]), (medium, medium))

        # A variant of another item is not this item's.
        other_item = self.create_item(internal_id="GLV-2")
        other_variant = self.add_variant(other_item, "GLV-2-S", {"Size": "S"})
        self.assertEqual(
            self.refusal(
                units.add_unit,
                item_id=item_id,
                unit="pack",
                base_quantity=5,
                variant_id=other_variant,
            ),
            "CATALOG_VARIANT_NOT_FOUND",
        )
        with self.assertRaises(CommandRefused):
            units.entered_quantity(
                item=item, variant=self.item(other_item).variants.get(), quantity=1
            )

    def test_invalid_input_is_refused_with_a_reason(self):
        item_id = self.create_item()
        box = self.add_unit(item_id, "Box", 100)
        for unit, quantity, reason in (
            (" ", 10, "INVALID_UNIT"),
            ("x" * 41, 10, "INVALID_UNIT"),
            ("two\nlines", 10, "INVALID_UNIT"),
            (None, 10, "INVALID_UNIT"),
            ("pack", 0, "INVALID_CONVERSION"),
            ("pack", -5, "INVALID_CONVERSION"),
            ("pack", True, "INVALID_CONVERSION"),
            ("pack", "10", "INVALID_CONVERSION"),
            ("pack", 2.5, "INVALID_CONVERSION"),
            ("pack", 1000001, "INVALID_CONVERSION"),
            (" EACH ", 10, "UNIT_IS_BASE_UNIT"),
            ("box", 10, "UNIT_EXISTS"),
            ("Box", 20, "UNIT_EXISTS"),
        ):
            with self.subTest(unit=unit, quantity=quantity):
                self.assertEqual(
                    self.refusal(
                        units.add_unit, item_id=item_id, unit=unit, base_quantity=quantity
                    ),
                    reason,
                )
        self.assertTrue(self.add_unit(item_id, "pack", 1000000))
        self.assertEqual(
            self.refusal(units.retire_unit, item_id=item_id, unit_conversion_id=str(uuid4())),
            "UNIT_NOT_FOUND",
        )
        self.retire_unit(item_id, box)
        self.assertEqual(
            self.refusal(units.retire_unit, item_id=item_id, unit_conversion_id=box), "NO_CHANGE"
        )
        self.assertEqual(units.whole_number(" 12 "), 12)
        self.assertEqual(units.whole_number("1e3"), "1e3")
        self.assertEqual(units.whole_number("12345678"), "12345678")

    def test_the_base_unit_is_fixed_while_packaging_units_are_active(self):
        item_id = self.create_item()
        box = self.add_unit(item_id, "box", 100)
        self.assertEqual(
            self.refusal(
                catalog.update_item,
                item_id=item_id,
                revision=1,
                values={**GLOVES, "base_unit": "pair"},
            ),
            "BASE_UNIT_HAS_PACKAGING_UNITS",
        )
        with transaction.atomic(), self.assertRaises(DatabaseError):
            CatalogItem.objects.filter(pk=item_id).update(base_unit="pair")
        # A conversion must name the item's current base unit, even when written directly.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            UnitConversion.objects.create(
                organization=self.org,
                item_id=item_id,
                unit="crate",
                unit_key="crate",
                active_unit_key="crate",
                base_quantity=10,
                base_unit="pair",
            )

        self.retire_unit(item_id, box)
        self.invoke(
            catalog.update_item, item_id=item_id, revision=1, values={**GLOVES, "base_unit": "pair"}
        )
        pack = self.add_unit(item_id, "pack", 5)
        self.assertEqual(UnitConversion.objects.get(pk=pack).base_unit, "pair")
        self.assertEqual(UnitConversion.objects.get(pk=box).base_unit, "each")
        # Other item changes are unaffected by active packaging units.
        self.invoke(
            catalog.update_item,
            item_id=item_id,
            revision=2,
            values={**GLOVES, "base_unit": "pair", "category": "PPE"},
        )

    def test_a_packaging_unit_barcode_names_a_unit_its_item_or_variant_uses(self):
        item_id = self.create_item()
        small = self.add_variant(item_id, "GLV-1-S", {"Size": "S"})
        medium = self.add_variant(item_id, "GLV-1-M", {"Size": "M"})
        item_box = self.add_unit(item_id, "box", 100)
        medium_box = self.add_unit(item_id, "box", 50, variant_id=medium)

        def add(code, variant_id=None, unit_id=None):
            return self.invoke(
                catalog.add_barcode,
                item_id=item_id,
                code=code,
                variant_id=variant_id,
                unit_conversion_id=unit_id,
            ).body["barcode_id"]

        item_code = add("10000000000001", unit_id=item_box)
        small_code = add("10000000000002", variant_id=small, unit_id=item_box)
        medium_code = add("10000000000003", variant_id=medium, unit_id=medium_box)
        plain = add("10000000000004", variant_id=small)
        for variant_id, unit_id in ((medium, item_box), (None, medium_box), (small, medium_box)):
            with self.subTest(variant=variant_id, unit=unit_id):
                self.assertEqual(
                    self.refusal(
                        catalog.add_barcode,
                        item_id=item_id,
                        code="10000000000009",
                        variant_id=variant_id,
                        unit_conversion_id=unit_id,
                    ),
                    "UNIT_NOT_AVAILABLE",
                )
        self.assertEqual(
            self.refusal(
                catalog.add_barcode, item_id=item_id, code="1999", unit_conversion_id=str(uuid4())
            ),
            "UNIT_NOT_FOUND",
        )
        added = CatalogEvent.objects.get(barcode_id=small_code, event_type="BARCODE_ADDED")
        self.assertEqual(added.snapshot["unit_conversion_id"], item_box)
        # The unit a barcode names never changes, even directly.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            CatalogBarcode.objects.filter(pk=plain).update(unit_conversion_id=item_box)

        # A unit cannot be retired directly while an active barcode names it.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            UnitConversion.objects.filter(pk=item_box).update(state="RETIRED", active_unit_key=None)
        self.assertEqual(UnitConversion.objects.get(pk=item_box).state, "ACTIVE")

        # Retiring a unit retires its barcodes in the same command, so their codes are free.
        self.retire_unit(item_id, item_box)
        states = dict(CatalogBarcode.objects.values_list("id", "state"))
        self.assertEqual(
            {str(key): value for key, value in states.items()},
            {
                item_code: "RETIRED",
                small_code: "RETIRED",
                medium_code: "ACTIVE",
                plain: "ACTIVE",
            },
        )
        retire = CatalogEvent.objects.get(unit_conversion_id=item_box, event_type="UNIT_RETIRED")
        self.assertEqual(
            sorted(
                str(event.barcode_id)
                for event in CatalogEvent.objects.filter(
                    command=retire.command, event_type="BARCODE_RETIRED"
                )
            ),
            sorted([item_code, small_code]),
        )
        self.assertEqual(
            self.refusal(
                catalog.add_barcode,
                item_id=item_id,
                code="10000000000005",
                unit_conversion_id=item_box,
            ),
            "UNIT_NOT_AVAILABLE",
        )
        new_box = self.add_unit(item_id, "box", 200)
        add("10000000000001", unit_id=new_box)
        # Without a variant override, small now uses the new item box.
        small_new = add("10000000000006", variant_id=small, unit_id=new_box)

        # The database repeats the override rule: a direct barcode for medium cannot name the
        # item's box, which medium replaces with its own.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            CatalogBarcode.objects.create(
                organization=self.org,
                item_id=item_id,
                variant_id=medium,
                code="10000000000007",
                active_code="10000000000007",
                unit_conversion_id=new_box,
            )
        # Nor may small later replace the item's box while its barcode names that box.
        self.assertEqual(
            self.refusal(
                units.add_unit, item_id=item_id, unit="Box", base_quantity=10, variant_id=small
            ),
            "UNIT_REPLACES_BARCODED_UNIT",
        )
        with transaction.atomic(), self.assertRaises(DatabaseError):
            UnitConversion.objects.create(
                organization=self.org,
                item_id=item_id,
                variant_id=small,
                variant_key=small,
                unit="box",
                unit_key="box",
                active_unit_key="box",
                base_quantity=10,
                base_unit="each",
            )
        self.invoke(catalog.retire_barcode, item_id=item_id, barcode_id=small_new)
        self.add_unit(item_id, "box", 10, variant_id=small)

    def test_barcodes_compare_exactly_by_case(self):
        item_id = self.create_item()
        self.invoke(catalog.add_barcode, item_id=item_id, code="abc-123")
        self.invoke(catalog.add_barcode, item_id=item_id, code="ABC-123")
        self.assertEqual(
            self.refusal(catalog.add_barcode, item_id=item_id, code="abc-123"), "BARCODE_ASSIGNED"
        )
        self.assertEqual(
            sorted(CatalogBarcode.objects.values_list("active_code", flat=True)),
            ["ABC-123", "abc-123"],
        )

    def test_unit_changes_need_the_agency_root_catalog_grant(self):
        item_id = self.create_item()
        box = self.add_unit(item_id, "box", 100)
        for command, kwargs in (
            (units.add_unit, {"unit": "case", "base_quantity": 10}),
            (units.retire_unit, {"unit_conversion_id": box}),
        ):
            with self.subTest(command=command.__name__), self.assertRaises(CommandDenied):
                self.invoke(command, self.supervisor, item_id=item_id, **kwargs)
        self.assertEqual(
            AuditEvent.objects.filter(
                action__in=["CATALOG_UNIT_ADD", "CATALOG_UNIT_RETIRE"],
                outcome="DENIED",
                actor_user=self.supervisor,
            ).count(),
            2,
        )
        self.assertEqual(UnitConversion.objects.get().state, "ACTIVE")
        with test_agency_modules(set()), self.assertRaises(CommandDenied):
            units.add_unit(item_id=item_id, unit="case", base_quantity=10, **self.context())

    def test_another_agencys_item_and_units_are_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = CatalogItem.objects.create(
            organization=other,
            internal_id="GLV-1",
            name="Other glove",
            base_unit="each",
            kind="SERVICE",
        )
        foreign_unit = UnitConversion.objects.create(
            organization=other,
            item=foreign,
            unit="box",
            unit_key="box",
            active_unit_key="box",
            base_quantity=10,
            base_unit="each",
        )
        item_id = self.create_item()
        self.assertEqual(
            self.refusal(units.add_unit, item_id=str(foreign.pk), unit="box", base_quantity=10),
            "CATALOG_ITEM_NOT_FOUND",
        )
        self.assertEqual(
            self.refusal(
                units.retire_unit, item_id=item_id, unit_conversion_id=str(foreign_unit.pk)
            ),
            "UNIT_NOT_FOUND",
        )
        self.assertEqual(
            self.refusal(
                catalog.add_barcode,
                item_id=item_id,
                code="ZZZ",
                unit_conversion_id=str(foreign_unit.pk),
            ),
            "UNIT_NOT_FOUND",
        )
        # The database refuses a cross-agency unit too.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            UnitConversion.objects.create(
                organization=self.org,
                item=foreign,
                unit="crate",
                unit_key="crate",
                active_unit_key="crate",
                base_quantity=10,
                base_unit="each",
            )

    def test_concurrent_adds_of_one_unit_have_one_winner(self):
        self.grant(self.supervisor, "ADMINISTRATOR")
        item_id = self.create_item()

        def add(actor):
            try:
                return self.add_unit(item_id, "box", 100, actor=actor)
            except Exception as error:  # noqa: BLE001 - the loser's refusal is the result
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(add, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, str) for result in results), 1)
        self.assertEqual(UnitConversion.objects.filter(state="ACTIVE").count(), 1)


class UnitRaceTests(UnitCase):
    """Direct SQL from two connections at once: the unit triggers serialize on the item row.

    The second writer starts its transaction and reads first, so it has an older snapshot. It then
    writes while the first writer's row is uncommitted, waits for it, and must be refused.
    """

    def race(self, first, second):
        started, written = threading.Event(), threading.Event()

        def run_first():
            try:
                started.wait(10)
                with transaction.atomic():
                    first()
                    written.set()
                    time.sleep(1)
            finally:
                written.set()
                connection.close()

        def run_second():
            try:
                with transaction.atomic():
                    list(CatalogItem.objects.all())  # takes the snapshot before the first write
                    started.set()
                    written.wait(10)
                    second()
                return None
            except DatabaseError as error:
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_done, outcome = pool.submit(run_first), pool.submit(run_second)
            first_done.result()
            return outcome.result()

    def direct_unit(self, item_id, unit="box", variant_id=None, base_unit="each"):
        return UnitConversion.objects.create(
            organization=self.org,
            item_id=item_id,
            variant_id=variant_id,
            variant_key=variant_id or "",
            unit=unit,
            unit_key=unit,
            active_unit_key=unit,
            base_quantity=10,
            base_unit=base_unit,
        )

    def direct_barcode(self, item_id, unit_id, code, variant_id=None):
        return CatalogBarcode.objects.create(
            organization=self.org,
            item_id=item_id,
            variant_id=variant_id,
            code=code,
            active_code=code,
            unit_conversion_id=unit_id,
        )

    def test_a_variant_unit_and_a_barcode_on_the_unit_it_replaces(self):
        item_id = self.create_item()
        small = self.add_variant(item_id, "GLV-1-S", {"Size": "S"})
        item_box = self.add_unit(item_id, "box", 100)
        # The override commits first: the barcode naming the replaced item box is refused.
        outcome = self.race(
            lambda: self.direct_unit(item_id, variant_id=small),
            lambda: self.direct_barcode(item_id, item_box, "10000000000001", small),
        )
        self.assertIsInstance(outcome, DatabaseError)
        self.assertFalse(CatalogBarcode.objects.filter(variant_id=small).exists())

        medium = self.add_variant(item_id, "GLV-1-M", {"Size": "M"})
        # The barcode commits first: the override that would strand it is refused.
        outcome = self.race(
            lambda: self.direct_barcode(item_id, item_box, "10000000000002", medium),
            lambda: self.direct_unit(item_id, variant_id=medium),
        )
        self.assertIsInstance(outcome, DatabaseError)
        self.assertFalse(UnitConversion.objects.filter(variant_id=medium).exists())

    def test_a_unit_and_a_base_unit_change(self):
        item_id = self.create_item()
        outcome = self.race(
            lambda: CatalogItem.objects.filter(pk=item_id).update(base_unit="pair"),
            lambda: self.direct_unit(item_id, base_unit="each"),
        )
        self.assertIsInstance(outcome, DatabaseError)
        self.assertFalse(UnitConversion.objects.exists())

        outcome = self.race(
            lambda: self.direct_unit(item_id, base_unit="pair"),
            lambda: CatalogItem.objects.filter(pk=item_id).update(base_unit="each"),
        )
        self.assertIsInstance(outcome, DatabaseError)
        self.assertEqual(self.item(item_id).base_unit, "pair")

    def test_retiring_a_unit_and_a_barcode_on_it(self):
        item_id = self.create_item()
        box = self.add_unit(item_id, "box", 100)
        outcome = self.race(
            lambda: UnitConversion.objects.filter(pk=box).update(
                state="RETIRED", active_unit_key=None
            ),
            lambda: self.direct_barcode(item_id, box, "10000000000003"),
        )
        self.assertIsInstance(outcome, DatabaseError)
        self.assertFalse(CatalogBarcode.objects.exists())

        crate = self.add_unit(item_id, "crate", 200)
        outcome = self.race(
            lambda: self.direct_barcode(item_id, crate, "10000000000004"),
            lambda: UnitConversion.objects.filter(pk=crate).update(
                state="RETIRED", active_unit_key=None
            ),
        )
        self.assertIsInstance(outcome, DatabaseError)
        self.assertEqual(UnitConversion.objects.get(pk=crate).state, "ACTIVE")


class UnitPageTests(UnitCase):
    def post(self, user, item_id, data):
        request = RequestFactory().post(
            f"/inventory/catalog/{item_id}/", {"operation_id": str(uuid4()), **data}
        )
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return item_page(request, item_id=item_id)

    def get(self, user, item_id):
        request = RequestFactory().get(f"/inventory/catalog/{item_id}/")
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return item_page(request, item_id=item_id)

    def test_add_list_retire_and_history_on_the_item_page(self):
        item_id = self.create_item()
        variant_id = self.add_variant(item_id, "GLV-1-S", {"Size": "S"})
        response = self.post(
            self.admin, item_id, {"action": "add_unit", "unit": "Box", "base_quantity": "100"}
        )
        self.assertEqual(response.status_code, 302)
        self.post(
            self.admin,
            item_id,
            {
                "action": "add_unit",
                "unit": "Case",
                "base_quantity": "1000",
                "variant_id": variant_id,
            },
        )
        box = UnitConversion.objects.get(unit="Box")
        self.post(
            self.admin,
            item_id,
            {"action": "add_barcode", "code": "BOX-1", "unit_conversion_id": str(box.pk)},
        )
        page = self.get(self.admin, item_id)
        self.assertContains(page, '<h2 id="item-units-heading">Packaging units</h2>', html=False)
        self.assertContains(page, '<table aria-labelledby="item-units-heading">', html=False)
        self.assertContains(page, "<td>100 each</td>", html=False)
        self.assertContains(page, "<td>Synthetic exam glove · Size: S · each</td>", html=True)
        self.assertContains(page, "BOX-1, one Box of 100 each")
        self.assertContains(page, "One Box (100 each)")
        self.assertContains(page, "Packaging unit added")

        self.assertEqual(
            self.post(
                self.admin,
                item_id,
                {"action": "retire_unit", "unit_conversion_id": str(box.pk)},
            ).status_code,
            302,
        )
        box.refresh_from_db()
        self.assertEqual(box.state, "RETIRED")
        self.assertEqual(CatalogBarcode.objects.get(code="BOX-1").state, "RETIRED")
        page = self.get(self.admin, item_id)
        self.assertContains(page, "Packaging unit retired")
        self.assertContains(page, "Base units in one")

    def test_bad_unit_input_is_explained_and_changes_nothing(self):
        item_id = self.create_item()
        for quantity in ("ten", "0", "", "2.5", "12345678"):
            with self.subTest(quantity=quantity):
                self.assertContains(
                    self.post(
                        self.admin,
                        item_id,
                        {"action": "add_unit", "unit": "Box", "base_quantity": quantity},
                    ),
                    "Enter how many base units one packaging unit holds",
                    status_code=409,
                )
        self.assertContains(
            self.post(
                self.admin, item_id, {"action": "add_unit", "unit": "each", "base_quantity": "5"}
            ),
            "That is the item&#x27;s base unit.",
            status_code=409,
        )
        self.assertFalse(UnitConversion.objects.exists())

    def test_catalog_search_finds_a_barcode_exactly(self):
        item_id = self.create_item()
        self.invoke(catalog.add_barcode, item_id=item_id, code="Case-7")
        request = RequestFactory().get("/inventory/catalog/", {"q": "case-7"})
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            self.assertNotContains(list_page(request), "Synthetic exam glove")
        for query in ("Case-7", "café"):
            request = RequestFactory().get("/inventory/catalog/", {"q": query})
            request.cya_user = self.admin
            with test_agency_modules({INVENTORY}):
                response = list_page(request)
            self.assertEqual(response.status_code, 200)
            if query == "Case-7":
                self.assertContains(response, "Synthetic exam glove")

    def test_another_agencys_item_page_is_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = CatalogItem.objects.create(
            organization=other, internal_id="X-1", name="Other", base_unit="each", kind="SERVICE"
        )
        with self.assertRaises(Http404):
            self.post(
                self.admin,
                str(foreign.pk),
                {"action": "add_unit", "unit": "box", "base_quantity": "5"},
            )
        self.assertFalse(UnitConversion.objects.exists())
