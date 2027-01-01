"""Vehicles, assets and storage locations of the modules an agency has (PAL-1, PAL-4, PLK-3)."""

# ruff: noqa: E402
from cya.testing.installed import require_full_install_for_tests

require_full_install_for_tests()

import re
from decimal import Decimal as D

from django.db import DatabaseError, connection, transaction
from django.test import override_settings
from django.urls import reverse

from cya.authorization.inventory_bootstrap import bootstrap_inventory_access
from cya.inventory.facade import set_inventory_grant
from cya.inventory.testing import create_location, retire_location
from cya.maintenance import assets
from cya.maintenance.access import current_grants
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.grants import set_role_groups
from cya.purchasing import allocations, lists, references
from cya.purchasing.allocations import Allocation, Part
from cya.purchasing.tests.support import PurchasingCase
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    PURCHASING,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
)
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings
from cya.testing.vehicles import create_vehicle, set_vehicle_active


@override_settings(**real_collaborator_settings())
class StorageLocationTests(PurchasingCase):
    modules = frozenset({PURCHASING, INVENTORY})

    def setUp(self):
        super().setUp()
        bootstrap_inventory_access(self.organization_id)
        self.supply = self.do(create_location, name="Supply")["location_id"]
        self.shelf = self.do(create_location, name="Shelf", parent_id=self.supply)["location_id"]
        self.client = RoleHttpHarness(organization=self.org).sign_in("admin")[0]

    def hide_shelf(self):
        """The Administrator may no longer view stock there, nor manage it (IAZ-4)."""
        for permission in ("view_stock", "manage_stock"):
            set_inventory_grant(
                built_in_role="ADMINISTRATOR",
                permission=permission,
                location_id=self.shelf,
                effect="DENY",
                **self.context(),
            )

    def post(self, url, data):
        page = self.client.get(url).content.decode()
        form = re.findall(r"<form.*?</form>", page, re.S)
        form = next(f for f in form if 'name="operation_id"' in f)
        hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form))
        return self.client.post(url, {**hidden, **data})

    def test_a_purchasing_location_may_be_linked_to_one_the_user_may_see(self):
        self.assertEqual(
            references.storage_locations(self.admin),
            {self.supply: "Supply", self.shelf: "Supply / Shelf"},
        )
        self.assertEqual(references.storage_locations(self.crew), {})
        place = self.add("LOCATION", "Station 2", storage_location_id=self.shelf)
        self.assertEqual(self.values()[place].text.storage_location_id, self.shelf)
        page = self.client.get(reverse("purchasing-value", args=[place]))
        self.assertContains(
            page, f'<option value="{self.shelf}" selected>Supply / Shelf</option>', html=True
        )
        self.hide_shelf()
        self.refused(
            "STORAGE_LOCATION_NOT_FOUND",
            self.add,
            "LOCATION",
            "Station 3",
            storage_location_id=self.shelf,
        )

    def test_a_link_the_user_may_not_see_stays_unnamed_until_it_is_replaced(self):
        place = self.add("LOCATION", "Station 2", storage_location_id=self.shelf)
        self.hide_shelf()
        url = reverse("purchasing-value", args=[place])
        page = self.client.get(url)
        self.assertContains(page, "Keep the one it has")
        self.assertNotContains(page, self.shelf)
        self.assertNotContains(page, "Shelf")
        address = self.values()[place].text.address
        self.post(url, {"name": "Station 4", "address": address, "storage_location": "keep"})
        self.assertEqual(self.values()[place].text.storage_location_id, self.shelf)
        self.assertEqual(self.values()[place].name, "Station 4")
        self.post(url, {"name": "Station 4", "address": address, "storage_location": ""})
        self.assertIsNone(self.values()[place].text.storage_location_id)

    def test_a_link_is_kept_and_not_named_while_inventory_is_off(self):
        """PAL-3, PLK-3."""
        place = self.add("LOCATION", "Station 2", storage_location_id=self.shelf)
        url = reverse("purchasing-value", args=[place])
        with self.having(PURCHASING):
            page = self.client.get(url)
            self.assertContains(page, "a module the agency does not have")
            self.assertNotContains(page, "Shelf")
            self.assertNotContains(page, self.shelf)
            address = self.values()[place].text.address
            self.post(url, {"name": "Station 4", "address": address, "storage_location": "keep"})
            self.assertEqual(self.values()[place].text.storage_location_id, self.shelf)
            self.refused("NO_INVENTORY", self.change, place, storage_location_id=None)
            self.refused("NO_INVENTORY", self.change, place, storage_location_id=self.supply)
        self.assertContains(self.client.get(url), "Supply / Shelf")

    def test_a_storage_location_that_is_not_in_use_cannot_be_chosen(self):
        self.do(retire_location, location_id=self.shelf)
        self.assertEqual(references.storage_locations(self.admin), {self.supply: "Supply"})

    def test_an_allocation_names_a_storage_location(self):
        part = Part(D(100), storage_location_id=self.shelf)
        cleaned = allocations.clean(self.admin, "PERCENT", [part])
        self.assertEqual(cleaned.parts[0].storage_location_name, "Supply / Shelf")
        self.refused("RECORD_NOT_FOUND", allocations.clean, self.crew, "PERCENT", [part])
        with self.having(PURCHASING):
            self.refused("RECORD_NOT_FOUND", allocations.clean, self.admin, "PERCENT", [part])
            kept = allocations.clean(self.admin, "PERCENT", [part], kept=[cleaned])
            self.assertEqual(kept, cleaned)

    def test_the_database_holds_the_link_to_a_location_of_the_agency(self):
        place = self.add("LOCATION", "Station 2")
        row = lists.history(self.organization_id, place)[0]
        with (
            self.assertRaisesRegex(DatabaseError, "purch_val_v_storage_org_fk|append-only"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "UPDATE purchasing_list_value_version SET storage_location_id=UUID() WHERE id=%s",
                [row.pk],
            )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT CONSTRAINT_NAME FROM information_schema.REFERENTIAL_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA=DATABASE() AND CONSTRAINT_NAME IN "
                "('purch_val_v_storage_org_fk','purch_part_vehicle_org_fk',"
                "'purch_part_asset_org_fk','purch_part_storage_org_fk')"
            )
            self.assertEqual(len(cursor.fetchall()), 4)


class RecordTests(PurchasingCase):
    """Vehicles and assets, for each module that uses them."""

    def setUp(self):
        super().setUp()
        for module in (VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE):
            bootstrap_maintenance_access(self.organization_id, module)
        with self.having(VEHICLE_CHECKS, EQUIPMENT_MAINTENANCE):
            self.medic = str(
                create_vehicle(
                    organization=self.org,
                    user=self.admin,
                    vin="1FDXE4FS0ADA00001",
                    display_name="Medic 1",
                )
            )
            self.monitor = assets.create_equipment_asset(
                values={"asset_tag": "A-7", "name": "Synthetic monitor", "category": "Medical"},
                **self.context(),
            ).body["asset_id"]

    def named(self, user, *modules):
        with self.having(PURCHASING, *modules):
            return (
                references.find(user, "vehicle", [self.medic]).get(self.medic),
                references.find(user, "asset", [self.monitor]).get(self.monitor),
            )

    def test_a_record_can_be_chosen_only_where_the_user_may_see_it(self):
        both = ("Medic 1", "A-7 — Synthetic monitor")
        for user, modules, expected in (
            (self.admin, (), (None, None)),
            (self.admin, (INVENTORY,), (None, None)),  # not in Inventory, and no property grant
            (self.admin, (EQUIPMENT_MAINTENANCE,), both),
            (self.admin, (VEHICLE_MAINTENANCE,), ("Medic 1", None)),
            (self.supervisor, (EQUIPMENT_MAINTENANCE,), both),
            (self.crew, (EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE), (None, both[1])),
            (self.crew, (VEHICLE_CHECKS,), ("Medic 1", None)),
        ):
            with self.subTest(user=user.email, modules=modules):
                self.assertEqual(self.named(user, *modules), expected)

    def test_the_groups_for_checking_equipment_show_assets_and_no_vehicles(self):
        """MAZ-1: neither brings view, which is what shows the agency's vehicles."""
        monitor = "A-7 — Synthetic monitor"
        for groups, expected in (
            ((), (None, None)),
            (("check_equipment",), (None, monitor)),
            (("manage_checks",), (None, monitor)),
            (("view",), ("Medic 1", monitor)),
        ):
            with self.subTest(groups=groups):
                grants = current_grants(self.organization_id, EQUIPMENT_MAINTENANCE)
                with self.having(EQUIPMENT_MAINTENANCE):
                    set_role_groups(
                        module=EQUIPMENT_MAINTENANCE,
                        role_id="CREW",
                        expected_groups={group for group in grants if "CREW" in grants[group]},
                        groups=groups,
                        **self.context(),
                    )
                self.assertEqual(self.named(self.crew, EQUIPMENT_MAINTENANCE), expected)

    def test_an_inactive_vehicle_or_a_retired_asset_stays_only_where_it_was(self):
        """PAL-3."""
        modules = (PURCHASING, VEHICLE_CHECKS, EQUIPMENT_MAINTENANCE)
        part = Part(D(100), vehicle_id=self.medic, asset_id=self.monitor)
        with self.having(*modules):
            earlier = allocations.clean(self.admin, "PERCENT", [part])
            self.assertIsInstance(earlier, Allocation)
            set_vehicle_active(
                organization=self.org, user=self.admin, vehicle_id=self.medic, active=False
            )
            refusal = self.refused(
                "RECORD_NOT_FOUND", allocations.clean, self.admin, "PERCENT", [part]
            )
            self.assertEqual(refusal.field, "vehicle")
            asset = assets.asset_contexts(self.admin, [self.monitor])[self.monitor]
            assets.retire_equipment_asset(
                asset_id=self.monitor,
                revision=asset.revision,
                reason="Synthetic",
                **self.context(),
            )
            self.assertEqual(references.find(self.admin, "asset", [self.monitor]), {})
        for having in (modules, (PURCHASING,)):
            with self.subTest(modules=having), self.having(*having):
                kept = allocations.clean(self.admin, "PERCENT", [part], kept=[earlier])
                self.assertEqual(kept, earlier)

    def test_only_a_kind_of_record_it_knows_is_looked_up(self):
        with self.assertRaises(ValueError):
            references.find(self.admin, "supplier", [self.medic])
