"""The module as core sees it, and who may do what in it (SPEC 20.0.0 PUR-1, PAZ-1, PAZ-8)."""

from django.test import SimpleTestCase

from cya.purchasing import registry
from cya.purchasing.access import GROUPS, has_group, user_groups
from cya.purchasing.tests.support import PurchasingCase
from cya.routing import modules
from cya.routing.registries import REGISTRIES


class PurchasingRegistryTests(SimpleTestCase):
    def test_core_collects_this_registry(self):
        self.assertIs(dict(REGISTRIES)["purchasing"], registry)

    def test_the_module_alone_brings_no_other_module(self):
        with modules.test_agency_modules({"purchasing"}):
            available = {mark for mark in modules.MARKS if modules.available(mark)}
        self.assertEqual(available, {modules.CORE, "purchasing"})


class StartingGrantTests(PurchasingCase):
    def test_the_administrator_role_starts_with_every_group_and_no_other_role_has_any(self):
        self.assertEqual(len(GROUPS), 10)
        self.assertEqual(user_groups(self.admin), set(GROUPS))
        for user in (self.crew, self.supervisor):
            self.assertEqual(user_groups(user), frozenset())
        with self.assertRaises(ValueError):
            has_group(self.admin, "everything")

    def test_nobody_has_a_group_while_the_agency_lacks_the_module(self):
        with self.having(modules.INVENTORY, modules.VEHICLE_CHECKS):
            self.assertEqual(user_groups(self.admin), frozenset())

    def test_an_inactive_user_has_no_group(self):
        self.admin.active = False
        self.assertEqual(user_groups(self.admin), frozenset())
