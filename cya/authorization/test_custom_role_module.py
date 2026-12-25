"""Custom-role identity and Inventory grants are core TEN-7 authorization data."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("inventory")

from unittest import mock

from django.test import SimpleTestCase

from cya.authorization import custom_roles
from cya.inventory.facade import inventory_grants
from cya.routing import modules


class CustomRoleModuleBoundaryTests(SimpleTestCase):
    def test_custom_role_command_is_core_without_inventory_subscription(self):
        with mock.patch.object(
            custom_roles,
            "run_command",
            side_effect=lambda **command: modules.command_module(command["prepare"]),
        ):
            with modules.test_agency_modules(set()):
                result = custom_roles.create_custom_role(
                    name="Inventory readers",
                    organization_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c41",
                    actor_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c01",
                    operation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c11",
                    correlation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c12",
                    request_attempt_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c13",
                )
        self.assertEqual(result, modules.CORE)

    def test_inventory_access_route_is_core(self):
        self.assertEqual(modules.route_module("inventory-access"), modules.CORE)

    def test_inventory_grant_command_is_core(self):
        with mock.patch.object(
            inventory_grants,
            "run_command",
            side_effect=lambda **command: modules.command_module(command["prepare"]),
        ):
            with modules.test_agency_modules(set()):
                result = inventory_grants.set_inventory_grant(
                    built_in_role="ADMINISTRATOR",
                    permission="view_stock",
                    effect="ALLOW",
                    organization_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c41",
                    actor_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c01",
                    operation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c11",
                    correlation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c12",
                    request_attempt_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c13",
                )
        self.assertEqual(result, modules.CORE)
