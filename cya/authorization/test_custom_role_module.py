"""Custom-role commands belong to Inventory, even though their history models are core."""

from unittest import mock

from django.test import SimpleTestCase

from cya.authorization import custom_roles
from cya.routing import modules


class CustomRoleModuleBoundaryTests(SimpleTestCase):
    def test_custom_role_command_is_gated_by_inventory_subscription(self):
        with mock.patch.object(
            custom_roles,
            "run_command",
            side_effect=lambda **command: modules.command_module(command["prepare"]),
        ):
            result = custom_roles.create_custom_role(
                name="Inventory readers",
                organization_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c41",
                actor_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c01",
                operation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c11",
                correlation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c12",
                request_attempt_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c13",
            )
        self.assertEqual(result, modules.INVENTORY)
