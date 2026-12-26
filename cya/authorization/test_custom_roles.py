"""Receipt-backed custom Inventory role and membership history tests."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("inventory")

from uuid import uuid4

from django.db import DatabaseError
from django.test import RequestFactory

from cya.authorization.custom_roles import (
    assign_custom_role,
    create_custom_role,
    rename_custom_role,
    retire_custom_role,
)
from cya.authorization.models import CustomRole, CustomRoleAssignment, CustomRoleEvent
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.inventory.facade import set_inventory_grant
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup, ids


class CustomRoleCommandTests(InventoryAuditCleanup, AgencyCase):
    def setUp(self):
        super().setUp()
        from cya.authorization.inventory_bootstrap import bootstrap_inventory_access

        bootstrap_inventory_access(str(self.org.pk))

    def run_role_command(self, command, actor=None, **values):
        with test_agency_modules({INVENTORY}):
            return command(
                **values,
                organization_id=str(self.org.pk),
                actor_id=str((actor or self.admin).pk),
                **ids(),
            )

    def test_a_later_maintenance_module_does_not_undo_a_removed_grant(self):
        """SPEC 19.0.0 MAZ-5: its starting catalog grant is only for a role that never had one."""
        from cya.authorization.inventory_bootstrap import bootstrap_supplier_access
        from cya.inventory.facade import InventoryGrant

        self.run_role_command(
            set_inventory_grant,
            built_in_role="ADMINISTRATOR",
            permission="catalog",
            location_id=None,
            effect="NONE",
        )
        bootstrap_supplier_access(str(self.org.pk))
        latest = (
            InventoryGrant.objects.filter(built_in_role="ADMINISTRATOR", permission="catalog")
            .order_by("-revision")
            .first()
        )
        self.assertEqual((latest.effect, latest.revision), ("NONE", 2))

    def test_custom_role_lifecycle_and_membership_keep_receipt_history(self):
        created = self.run_role_command(create_custom_role, name="Inventory readers")
        role_id = created.body["custom_role_id"]
        role = CustomRole.objects.get(pk=role_id)
        self.assertTrue(role.active)
        self.assertEqual(
            list(
                CustomRoleEvent.objects.filter(custom_role=role).values_list(
                    "event_type", flat=True
                )
            ),
            ["CREATED"],
        )
        with self.assertRaises(DatabaseError):
            CustomRole.objects.filter(pk=role_id).update(name="Unaudited rename", revision=2)

        self.run_role_command(
            assign_custom_role,
            custom_role_id=role_id,
            user_id=str(self.crew.pk),
            assigned=True,
        )
        self.assertIn(role_id, current_custom_role_ids(self.crew))
        self.run_role_command(
            assign_custom_role,
            custom_role_id=role_id,
            user_id=str(self.crew.pk),
            assigned=False,
        )
        self.assertNotIn(role_id, current_custom_role_ids(self.crew))
        self.assertEqual(
            list(
                CustomRoleAssignment.objects.filter(custom_role=role)
                .order_by("sequence")
                .values_list("action", flat=True)
            ),
            ["GRANT", "REVOKE"],
        )

        self.run_role_command(rename_custom_role, role_id=role_id, name="Inventory team")
        self.run_role_command(retire_custom_role, role_id=role_id)
        role.refresh_from_db()
        self.assertEqual(role.name, "Inventory team")
        self.assertFalse(role.active)
        self.assertEqual(
            list(
                CustomRoleEvent.objects.filter(custom_role=role)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED", "RENAMED", "RETIRED"],
        )

    def test_only_administrators_can_create_custom_roles(self):
        with test_agency_modules({INVENTORY}):
            with self.assertRaises(CommandDenied):
                create_custom_role(
                    name="Unauthorized",
                    **self.context(self.supervisor),
                )

    def test_custom_role_assignment_does_not_reveal_target_user_existence(self):
        from cya.authorization.views import roles

        created = self.run_role_command(create_custom_role, name="Assignment target probe")
        custom_role_id = created.body["custom_role_id"]

        def post(actor, target_id):
            request = RequestFactory().post(
                "/administration/roles/",
                {
                    "stage": "custom_role",
                    "role_action": "ASSIGN",
                    "operation_id": str(uuid4()),
                    "custom_role_id": custom_role_id,
                    "user_id": target_id,
                },
            )
            request.cya_user = actor
            return roles(request)

        existing_target = post(self.supervisor, str(self.crew.pk))
        missing_target = post(self.supervisor, str(uuid4()))
        admin_missing_target = post(self.admin, str(uuid4()))

        self.assertEqual(existing_target.status_code, 403)
        self.assertEqual(missing_target.status_code, 403)
        self.assertEqual(admin_missing_target.status_code, 404)

    def test_custom_role_revoke_and_retire_remain_available_without_inventory(self):
        created = self.run_role_command(create_custom_role, name="Core role")
        role_id = created.body["custom_role_id"]
        self.run_role_command(
            assign_custom_role,
            custom_role_id=role_id,
            user_id=str(self.crew.pk),
            assigned=True,
        )

        with test_agency_modules(set()):
            assign_custom_role(
                custom_role_id=role_id,
                user_id=str(self.crew.pk),
                assigned=False,
                **self.context(self.admin),
            )
            retire_custom_role(role_id=role_id, **self.context(self.admin))

        self.assertNotIn(role_id, current_custom_role_ids(self.crew))
        self.assertFalse(CustomRole.objects.get(pk=role_id).active)

    def test_invalid_custom_role_name_is_refused(self):
        with test_agency_modules({INVENTORY}):
            with self.assertRaises(CommandRefused):
                create_custom_role(name="  ", **self.context())

    def test_revoking_or_retiring_the_last_root_access_role_is_refused(self):
        created = self.run_role_command(create_custom_role, name="Inventory managers")
        role_id = created.body["custom_role_id"]
        self.run_role_command(
            assign_custom_role,
            custom_role_id=role_id,
            user_id=str(self.crew.pk),
            assigned=True,
        )
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                custom_role_id=role_id,
                permission="manage_access",
                effect="ALLOW",
                **self.context(self.admin),
            )
            set_inventory_grant(
                built_in_role="ADMINISTRATOR",
                permission="manage_access",
                effect="NONE",
                **self.context(self.admin),
            )

        with self.assertRaises(CommandRefused) as revoke_error:
            self.run_role_command(
                assign_custom_role,
                custom_role_id=role_id,
                user_id=str(self.crew.pk),
                assigned=False,
            )
        self.assertEqual(revoke_error.exception.reason_code, "LAST_ROOT_ACCESS_MANAGER")
        with self.assertRaises(CommandRefused) as retire_error:
            self.run_role_command(retire_custom_role, role_id=role_id)
        self.assertEqual(retire_error.exception.reason_code, "LAST_ROOT_ACCESS_MANAGER")
        self.assertIn(role_id, current_custom_role_ids(self.crew))
        self.assertTrue(CustomRole.objects.get(pk=role_id).active)
