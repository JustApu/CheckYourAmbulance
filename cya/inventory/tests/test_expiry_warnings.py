"""Expiration warning configuration in Inventory (SPEC 18.0.0 EXW-1 to EXW-5; issue #601)."""

import datetime
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.test import RequestFactory
from django.utils import timezone

from cya.core.audit_commands import CommandDenied
from cya.core.expiry_warnings import (
    DEFAULT,
    INVENTORY,
    VEHICLE_CHECKS,
    effective_days,
    set_expiry_warnings,
)
from cya.core.models import ExpiryWarningSetting
from cya.inventory import catalog, stock
from cya.inventory.catalog_views import catalog_item
from cya.inventory.models import CatalogEvent, CatalogItem
from cya.inventory.stock_views import stock_list
from cya.inventory.tests.test_catalog import GLOVES
from cya.inventory.tests.test_lots import LotCase
from cya.routing.modules import INVENTORY as MODULE_INVENTORY
from cya.routing.modules import VEHICLE_CHECKS as MODULE_VEHICLE_CHECKS
from cya.routing.modules import test_agency_modules


class WarningCase(LotCase):
    def set_scope(self, actor=None, modules=(MODULE_INVENTORY,), **kwargs):
        with test_agency_modules(set(modules)):
            return set_expiry_warnings(**kwargs, **self.context(actor or self.admin))

    def item_days(self, days):
        """Set the item's own intervals (None: use Inventory's) through the catalog command."""
        row = CatalogItem.objects.get(pk=self.item_id)
        self.invoke(
            catalog.update_item,
            item_id=self.item_id,
            revision=row.revision,
            values={**GLOVES, "expiry_warning_days": days},
        )

    def warnings(self, user=None):
        """Each shown group's lot and its warning interval (EXW-2)."""
        groups, _more = stock.stock_groups(user or self.admin)
        return {group.lot: group.warning_days for group in groups}


class InventoryOverrideTests(WarningCase):
    def test_inventory_overrides_the_default_for_itself_only(self):
        org = str(self.org.pk)
        self.set_scope(scope=DEFAULT, days=[7, 30])
        self.assertEqual(effective_days(org, INVENTORY), [30, 7])
        result = self.set_scope(scope=INVENTORY, days=[14])
        self.assertEqual((result.body["scope"], result.body["days"]), (INVENTORY, [14]))
        # AC-54: an override replaces the default set for its module and no other (EXW-4).
        self.assertEqual(effective_days(org, INVENTORY), [14])
        self.assertEqual(effective_days(org, VEHICLE_CHECKS), [30, 7])
        self.set_scope(scope=INVENTORY, use_default=True)
        self.assertEqual(effective_days(org, INVENTORY), [30, 7])
        # An empty list of its own turns Inventory's warnings off.
        self.set_scope(scope=INVENTORY, days=[])
        self.assertEqual(effective_days(org, INVENTORY), [])
        self.assertEqual(
            list(
                ExpiryWarningSetting.objects.filter(scope=INVENTORY)
                .order_by("revision")
                .values_list("revision", "use_default", "days")
            ),
            [(1, False, [14]), (2, True, []), (3, False, [])],
        )

    def test_only_an_administrator_of_an_agency_with_inventory_sets_it(self):
        self.allow("view_stock")
        with self.assertRaises(CommandDenied):
            self.set_scope(scope=INVENTORY, days=[14], actor=self.supervisor)
        # The module gate refuses Inventory's override while the agency lacks Inventory.
        with self.assertRaises(CommandDenied):
            self.set_scope(scope=INVENTORY, days=[14], modules=(MODULE_VEHICLE_CHECKS,))
        self.assertFalse(ExpiryWarningSetting.objects.filter(scope=INVENTORY).exists())


class ItemOverrideTests(WarningCase):
    def test_an_item_keeps_its_own_intervals_in_its_history(self):
        self.item_days([7, 60])
        row = CatalogItem.objects.get(pk=self.item_id)
        self.assertEqual(row.expiry_warning_days, [60, 7])
        event = CatalogEvent.objects.filter(item_id=self.item_id).order_by("-sequence").first()
        self.assertEqual(event.snapshot["expiry_warning_days"], [60, 7])
        self.item_days([])
        self.assertEqual(CatalogItem.objects.get(pk=self.item_id).expiry_warning_days, [])
        self.item_days(None)
        self.assertIsNone(CatalogItem.objects.get(pk=self.item_id).expiry_warning_days)

    def test_invalid_intervals_and_non_inventory_items_are_refused(self):
        revision = CatalogItem.objects.get(pk=self.item_id).revision
        for days in ([0], [366], [7, 7], [1, 2, 3, 4, 5, 6], ["7"], [True], [7.5], "7", {}):
            with self.subTest(days=days):
                self.assertEqual(
                    self.refusal(
                        catalog.update_item,
                        item_id=self.item_id,
                        revision=revision,
                        values={**GLOVES, "expiry_warning_days": days},
                    ),
                    "INVALID_WARNING_DAYS",
                )
        service = {
            "internal_id": "SVC-1",
            "name": "Synthetic service",
            "base_unit": "each",
            "kind": "SERVICE",
        }
        for days in ([], [7]):
            with self.subTest(service=days):
                self.assertEqual(
                    self.refusal(
                        catalog.create_item, values={**service, "expiry_warning_days": days}
                    ),
                    "SETTINGS_NEED_INVENTORY_KIND",
                )

    def test_the_database_keeps_item_intervals_to_inventory_items_and_valid_lists(self):
        service_id = self.create_item(
            internal_id="SVC-2",
            kind="SERVICE",
            tracking_mode=None,
            lot_policy=None,
            expiry_policy=None,
        )
        for item_id, days in (
            (self.item_id, {"days": 7}),
            (self.item_id, [6, 5, 4, 3, 2, 1]),
            (self.item_id, "7"),
            (self.item_id, [0]),
            (self.item_id, [366]),
            (self.item_id, [-7]),
            (self.item_id, ["7"]),
            (self.item_id, [7.5]),
            (self.item_id, [None]),
            (self.item_id, [[7]]),
            (self.item_id, [7, 7]),
            (self.item_id, [7, 30]),
            (self.item_id, [60, 30, 7, 14]),
            (service_id, [7]),
        ):
            with self.subTest(days=days), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    CatalogItem.objects.filter(pk=item_id).update(expiry_warning_days=days)
        for days in ([], [30], [365, 180, 60, 7, 1]):
            CatalogItem.objects.filter(pk=self.item_id).update(expiry_warning_days=days)
            self.assertEqual(CatalogItem.objects.get(pk=self.item_id).expiry_warning_days, days)


class ClassificationTests(WarningCase):
    def setUp(self):
        super().setUp()
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 1, **self.dated(0, "D0")),
                self.line(self.shelf, 1, **self.dated(5, "D5")),
                self.line(self.shelf, 1, **self.dated(20, "D20")),
                self.line(self.shelf, 1, **self.dated(40, "D40")),
            ],
        )
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 1, **self.dated(-1, "OLD"))],
            effective_at=timezone.now() - datetime.timedelta(days=2),
            reason="Synthetic receipt entered late",
        )

    def test_no_intervals_classify_nothing(self):
        self.assertEqual(set(self.warnings().values()), {None})

    def test_each_group_takes_the_smallest_interval_it_is_within(self):
        self.set_scope(scope=DEFAULT, days=[30, 7])
        # EXW-2: usable through the expiration date, so a group expiring today is within 7;
        # expired stock is LOT-3's, never a warning.
        self.assertEqual(self.warnings(), {"D0": 7, "D5": 7, "D20": 30, "D40": None, "OLD": None})
        # EXW-5: a warning changes no usability.
        groups = {group.lot: group for group in stock.stock_groups(self.admin)[0]}
        self.assertTrue(all(groups[lot].usable for lot in ("D0", "D5", "D20")))
        self.assertFalse(groups["OLD"].usable)

    def test_inventory_and_then_the_item_override_the_intervals(self):
        self.set_scope(scope=DEFAULT, days=[30, 7])
        self.set_scope(scope=INVENTORY, days=[10])
        self.assertEqual(
            self.warnings(), {"D0": 10, "D5": 10, "D20": None, "D40": None, "OLD": None}
        )
        # EXW-1: an item's own intervals replace Inventory's for that item.
        self.item_days([60])
        self.assertEqual(self.warnings(), {"D0": 60, "D5": 60, "D20": 60, "D40": 60, "OLD": None})
        self.item_days([])
        self.assertEqual(set(self.warnings().values()), {None})
        self.item_days(None)
        self.assertEqual(self.warnings()["D5"], 10)

    def test_unknown_expiry_is_never_classified(self):
        item = CatalogItem.objects.get(pk=self.item_id)
        today = self.today()
        self.assertIsNone(stock.expiry_warning(None, today, item=item, inventory_days=[365]))
        self.assertEqual(stock.expiry_warning(today, today, item=item, inventory_days=[365]), 365)

    def test_the_stock_page_shows_the_warning(self):
        self.set_scope(scope=DEFAULT, days=[30, 7])
        request = RequestFactory().get("/inventory/stock/")
        request.cya_user = self.admin
        with test_agency_modules({MODULE_INVENTORY}):
            response = stock_list(request)
        page = response.content.decode()
        self.assertEqual(page.count("expiring within 7 days"), 2)
        self.assertEqual(page.count("expiring within 30 days"), 1)

    def test_the_expiration_filter_shows_expired_or_warning_classified_stock(self):
        self.set_scope(scope=DEFAULT, days=[30, 7])
        request = RequestFactory().get("/inventory/stock/", {"expiry": "attention"})
        request.cya_user = self.admin
        with test_agency_modules({MODULE_INVENTORY}):
            response = stock_list(request)
        page = response.content.decode()
        for lot in ("D0", "D5", "D20", "OLD"):
            self.assertIn(lot, page)
        self.assertNotIn("D40", page)


class CatalogPageWarningTests(WarningCase):
    def submit(self, **fields):
        row = CatalogItem.objects.get(pk=self.item_id)
        data = {
            **{key: value for key, value in GLOVES.items()},
            "operation_id": str(uuid4()),
            "action": "update_item",
            "revision": str(row.revision),
            **fields,
        }
        request = RequestFactory().post(f"/inventory/catalog/{self.item_id}/", data)
        request.cya_user = self.admin
        with test_agency_modules({MODULE_INVENTORY}):
            return catalog_item(request, item_id=self.item_id)

    def test_the_item_page_sets_and_clears_the_items_own_intervals(self):
        self.submit(warning_source="own", warning_days="7, 60")
        self.assertEqual(CatalogItem.objects.get(pk=self.item_id).expiry_warning_days, [60, 7])
        request = RequestFactory().get(f"/inventory/catalog/{self.item_id}/")
        request.cya_user = self.admin
        with test_agency_modules({MODULE_INVENTORY}):
            page = catalog_item(request, item_id=self.item_id).content.decode()
        self.assertIn("This item's own: 60, 7 days before expiry", page)
        self.submit(warning_source="inventory", warning_days="7, 60")
        self.assertIsNone(CatalogItem.objects.get(pk=self.item_id).expiry_warning_days)

    def test_bad_days_are_refused_and_change_nothing(self):
        for days in ("soon", "0", "7, 7", "-7"):
            with self.subTest(days=days):
                response = self.submit(warning_source="own", warning_days=days)
                self.assertIn(response.status_code, (400, 409))
                self.assertIn("expiration warnings", response.content.decode())
        self.assertIsNone(CatalogItem.objects.get(pk=self.item_id).expiry_warning_days)
