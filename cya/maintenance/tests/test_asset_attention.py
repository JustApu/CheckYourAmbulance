"""Equipment that needs someone: on Home and on the page of its vehicle (EQC-10, EQC-16, #842)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from unittest.mock import patch

from django.db import DatabaseError
from django.test import override_settings
from django.urls import reverse

from cya.checklists.models import Vehicle
from cya.equipment_maintenance import asset_attention
from cya.maintenance import assets, check_gate
from cya.maintenance.tests.test_asset_states import StatesCase
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_CHECKS,
    test_agency_modules,
)
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

SECTION = "Equipment maintenance checks need attention"


@override_settings(**real_collaborator_settings())
class AttentionCase(RoutingAuditCleanup, StatesCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)

    def modules(self, *modules):
        self.enterContext(test_agency_modules(set(modules), agency_id=str(self.org.pk)))
        self.enterContext(test_agency_modules(set(modules)))

    def page(self, url, user=None, *when):
        client = self.harness.sign_in((user or self.crew).idp_subject)[0]
        with self.at(*(when or (0, 9))):
            return client.get(url)

    def attention(self, *when, user=None):
        return asset_attention.attention(user or self.crew, self.when(*when))


class HomeTests(AttentionCase):
    def test_one_entry_for_each_asset_and_due_time_as_long_as_items_are_left(self):
        self.generate(0, 5, 30)
        self.assertEqual(self.attention(0, 5, 45)["due_total"], 1)  # the weekly one's long window
        found = self.attention(0, 9)
        self.assertEqual(found["due_total"], 4)
        mine = [row for row in found["due_rows"] if self.asset_id in row["url"]]
        self.assertEqual([row["due"].left for row in mine], [2])
        self.check(0, 9)
        self.check(0, 9, pin=self.leads)
        self.assertEqual(self.attention(0, 10)["due_total"], 3)

    def test_what_is_overdue_comes_first_then_what_is_due_longest(self):
        self.generate(0, 5, 30)
        for pump in self.pumps:
            self.check(0, 6, pin=self.pin(pump))
        self.check(0, 6)
        self.check(0, 6, pin=self.leads)
        self.generate(4, 7, 30)
        rows = self.attention(4, 7, 30)["due_rows"]
        order = [(row["due"].overdue, row["due"].due_at) for row in rows]
        self.assertEqual(order, sorted(order, key=lambda each: (not each[0], each[1])))

    def test_dates_that_expire_are_entries_of_their_own(self):
        flares = self.flares(0, 5)
        with self.at(0, 6):
            self.record(self.pin(flares), observed_date=self.first_day.isoformat())
        [row] = self.attention(1, 6)["date_rows"]
        self.assertEqual((row["asset"], row["date"].name), ("FLARE-1 — Flares", "Flare date"))
        page = self.page("/", None, 1, 6)
        self.assertContains(page, SECTION)
        self.assertContains(page, f"Expired · <time>{self.first_day.isoformat()}</time>")

    def test_only_those_with_check_equipment_have_the_section(self):
        self.generate(0, 5, 30)
        self.assertContains(self.page("/"), SECTION)
        # Someone who may only view the equipment reads its state in the list (MAL-2).
        self.groups("SUPPLY_OFFICER", "view")
        self.assertEqual(self.attention(0, 9, user=self.officer)["due_total"], 0)
        page = self.page("/", self.officer)
        self.assertContains(page, reverse("equipment-maintenance"))
        self.assertNotContains(page, SECTION)

    def test_nothing_while_closed_or_without_the_module(self):
        self.generate(0, 5, 30)
        with patch.object(check_gate, "_OPEN", False):
            self.assertNotContains(self.page("/"), SECTION)
        self.modules(INVENTORY, VEHICLE_CHECKS)
        self.assertNotContains(self.page("/"), SECTION)

    def test_home_opens_when_the_state_cannot_be_calculated(self):
        self.generate(0, 5, 30)
        for error in (DatabaseError("x"), assets.TooManyStatusChanges("x")):
            target = "cya.vehicle_checks.facade.asset_newest_due_times"
            with self.subTest(error=type(error).__name__), patch(target, side_effect=error):
                page = self.page("/")
                self.assertContains(page, "Equipment maintenance checks due information is unavail")
                self.assertContains(page, "Good ")

    def test_the_list_on_home_is_short_and_says_how_many_there_are(self):
        self.generate(0, 5, 30)
        with patch.object(asset_attention, "MAX_ROWS", 2):
            page = self.page("/")
        self.assertContains(page, "The first 2 of 4 due checks are shown.")
        self.assertContains(page, reverse("equipment-assets"))


class VehiclePageTests(AttentionCase):
    def setUp(self):
        super().setUp()
        self.vehicle = Vehicle.objects.filter(organization=self.org, active=True).first()
        self.url = reverse("status-vehicle", args=[self.vehicle.pk])

    def put_on(self, asset_id, vehicle):
        record = assets.asset_contexts(self.admin, [asset_id])[asset_id]
        with self.at(0, 5):
            assets.move_equipment_asset(
                asset_id=asset_id,
                revision=record.revision,
                place_kind="VEHICLE",
                vehicle_id=str(vehicle.pk),
                **self.context(self.admin),
            )

    def test_the_vehicle_lists_its_assets_with_their_state_and_a_link(self):
        self.generate(0, 5, 30)
        self.assertContains(self.page(self.url), "No equipment is recorded on this vehicle.")
        self.put_on(self.pumps[0], self.vehicle)
        page = self.page(self.url)
        self.assertContains(page, "PUMP-7")
        self.assertContains(page, reverse("equipment-asset", args=[self.pumps[0]]))
        self.assertContains(page, "1 item left, due ")
        self.assertNotContains(page, "PUMP-8")

    def test_readiness_does_not_read_the_equipment(self):
        self.generate(0, 5, 30)
        self.put_on(self.pumps[0], self.vehicle)
        # Signing in leads to Home, which does read it.
        client = self.harness.sign_in(self.admin.idp_subject)[0]
        panel = reverse("status-vehicle-panel", args=[self.vehicle.pk])
        with (
            self.at(0, 9),
            patch("cya.equipment_maintenance.asset_attention.asset_states") as read,
        ):
            self.assertEqual(client.get(reverse("fleet-readiness")).status_code, 200)
            self.assertNotContains(client.get(panel), "PUMP-7")
        read.assert_not_called()

    def test_someone_who_may_not_see_equipment_checks_has_no_such_section(self):
        self.put_on(self.pumps[0], self.vehicle)
        self.groups("CREW")
        self.assertNotContains(self.page(self.url), "Equipment on this vehicle")
        with patch.object(check_gate, "_OPEN", False):
            self.assertNotContains(self.page(self.url, self.admin), "Equipment on this vehicle")
        self.modules(VEHICLE_CHECKS)
        self.assertNotContains(self.page(self.url, self.admin), "Equipment on this vehicle")

    def test_a_retired_asset_is_left_out_and_a_failed_read_leaves_the_page(self):
        self.put_on(self.pumps[0], self.vehicle)
        self.set_status(self.pumps[0], assets.retire_equipment_asset, 0, 6)
        self.assertNotContains(self.page(self.url), "PUMP-7")
        target = "cya.equipment_maintenance.asset_attention.asset_states"
        with patch(target, side_effect=DatabaseError("x")):
            page = self.page(self.url)
        self.assertContains(page, "The equipment on this vehicle is unavailable right now.")


class ModuleOnlyTests(AttentionCase):
    def test_home_of_an_agency_with_only_this_module_has_the_section(self):
        self.generate(0, 5, 30)
        self.modules(EQUIPMENT_MAINTENANCE)
        self.assertContains(self.page("/"), SECTION)
