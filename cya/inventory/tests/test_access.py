"""Location-scoped Inventory grant resolution (SPEC 10.5 IAZ-4; issue #579)."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from django.test import RequestFactory

from cya.accounts.fields import new_id
from cya.authorization.commands import change_role, change_roles, set_user_active
from cya.authorization.persistence import current_role_codes
from cya.checklists.tests.support import ChecklistCase, InventoryAuditCleanup
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory.access import (
    AccessDecision,
    GrantEntry,
    RoleDecision,
    current_entries,
    require_grant_change,
    require_transfer_access,
    resolve_access,
)
from cya.inventory.access_views import _page, access as inventory_access
from cya.inventory.commands import create_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import InventoryGrant
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.view_as.context import ViewAsContext
from cya.view_as.middleware import ViewAsMiddleware


class ResolveAccessTests(TestCase):
    path = ("location", "parent", None)

    def entry(self, role, location, effect, entry_id):
        return GrantEntry(role, "view_stock", location, effect, entry_id)

    def test_nearest_entry_wins_within_a_role(self):
        result = resolve_access(
            role_ids={"SUPERVISOR"},
            permission="view_stock",
            location_path=self.path,
            entries=(
                self.entry("SUPERVISOR", None, "ALLOW", "root"),
                self.entry("SUPERVISOR", "parent", "DENY", "parent-deny"),
            ),
        )

        self.assertFalse(result.allowed)
        self.assertEqual(
            result.role_decisions[0],
            RoleDecision("SUPERVISOR", "DENY", "parent", "parent-deny"),
        )

    def test_allow_in_any_role_wins_over_another_roles_deny(self):
        result = resolve_access(
            role_ids={"SUPERVISOR", "custom-role"},
            permission="view_stock",
            location_path=self.path,
            entries=(
                self.entry("SUPERVISOR", "location", "DENY", "local-deny"),
                self.entry("custom-role", None, "ALLOW", "custom-root-allow"),
            ),
        )

        self.assertTrue(result.allowed)
        self.assertEqual(result.allowing_roles, ("custom-role",))

    def test_missing_entries_default_to_denied_and_agency_root_is_a_location(self):
        result = resolve_access(
            role_ids={"CREW"},
            permission="manage_storage",
            location_path=(None,),
            entries=(),
        )

        self.assertFalse(result.allowed)
        self.assertEqual(result.role_decisions, ())

    def test_duplicate_current_entries_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "multiple current grants"):
            resolve_access(
                role_ids={"SUPERVISOR"},
                permission="view_stock",
                location_path=self.path,
                entries=(
                    self.entry("SUPERVISOR", None, "ALLOW", "allow"),
                    self.entry("SUPERVISOR", None, "DENY", "deny"),
                ),
            )

    def test_malformed_evidence_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "malformed inventory grant"):
            resolve_access(
                role_ids={"SUPERVISOR"},
                permission="view_stock",
                location_path=self.path,
                entries=(GrantEntry("SUPERVISOR", "view_stock", "parent", "ALLOW", ""),),
            )

    def test_permissions_outside_inventory_cannot_be_granted(self):
        with self.assertRaisesRegex(ValueError, "malformed inventory grant"):
            resolve_access(
                role_ids={"SUPERVISOR"},
                permission="catalog",
                location_path=(None,),
                entries=(GrantEntry("SUPERVISOR", "catalog", "parent", "ALLOW", "local-catalog"),),
            )

    def test_unknown_permissions_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "unknown Inventory permission"):
            resolve_access(
                role_ids={"SUPERVISOR"},
                permission="manage_everything",
                location_path=self.path,
                entries=(),
            )

    def test_removing_a_deny_that_restores_inherited_access_requires_that_permission(self):
        entries = (
            GrantEntry("ADMINISTRATOR", "manage_access", None, "ALLOW", "admin-access"),
            GrantEntry("SUPERVISOR", "withdraw", None, "ALLOW", "supervisor-withdraw"),
            GrantEntry("SUPERVISOR", "withdraw", "location", "DENY", "local-deny"),
        )
        with self.assertRaisesRegex(PermissionError, "cannot grant a permission"):
            require_grant_change(
                actor_role_ids={"ADMINISTRATOR"},
                target_role_id="SUPERVISOR",
                permission="withdraw",
                location_path=self.path,
                effect="NONE",
                entries=entries,
            )

    def test_removing_a_deny_without_inherited_access_does_not_require_that_permission(self):
        entries = (
            GrantEntry("ADMINISTRATOR", "manage_access", None, "ALLOW", "admin-access"),
            GrantEntry("SUPERVISOR", "withdraw", "location", "DENY", "local-deny"),
        )
        require_grant_change(
            actor_role_ids={"ADMINISTRATOR"},
            target_role_id="SUPERVISOR",
            permission="withdraw",
            location_path=self.path,
            effect="NONE",
            entries=entries,
        )

    def test_transfer_requires_manage_stock_at_both_endpoints(self):
        allowed = AccessDecision(True, (), ("SUPERVISOR",))
        denied = AccessDecision(False, (), ())
        with patch("cya.inventory.access.effective_access", side_effect=(allowed, denied)) as check:
            with self.assertRaisesRegex(PermissionError, "both transfer endpoints"):
                require_transfer_access(
                    user=object(),
                    source_location_id="source",
                    destination_location_id="destination",
                )
        self.assertEqual(
            [call.kwargs["location_id"] for call in check.call_args_list],
            ["source", "destination"],
        )


class InventoryGrantCommandTests(InventoryAuditCleanup, ChecklistCase):
    def setUp(self):
        super().setUp()
        from cya.authorization.inventory_bootstrap import bootstrap_inventory_access

        bootstrap_inventory_access(str(self.org.pk))

    def grant_inventory(self, **values):
        defaults = {
            "built_in_role": "SUPERVISOR",
            "permission": "manage_storage",
            "location_id": None,
            "effect": "ALLOW",
        }
        defaults.update(values)
        with test_agency_modules({INVENTORY}):
            return set_inventory_grant(**defaults, **self.context(self.admin))

    def _make_supervisor_last_root_access_manager(self):
        self.grant_inventory(built_in_role="SUPERVISOR", permission="manage_access", effect="ALLOW")
        self.grant_inventory(
            built_in_role="ADMINISTRATOR", permission="manage_access", effect="NONE"
        )

    def test_core_root_grants_remain_manageable_without_inventory_but_location_grants_do_not(self):
        with test_agency_modules({INVENTORY}):
            location_id = create_location(name="Stored Cabinet", **self.context(self.admin)).body[
                "location_id"
            ]
        with test_agency_modules(set()):
            self.assertEqual(
                set_inventory_grant(
                    built_in_role="SUPERVISOR",
                    permission="view_stock",
                    effect="ALLOW",
                    **self.context(self.admin),
                ).body["code"],
                "INVENTORY_GRANT_SET",
            )
            with self.assertRaises(CommandRefused) as caught:
                set_inventory_grant(
                    built_in_role="SUPERVISOR",
                    permission="view_stock",
                    location_id=location_id,
                    effect="ALLOW",
                    **self.context(self.admin),
                )
        self.assertEqual(caught.exception.reason_code, "INVENTORY_NOT_SUBSCRIBED")

    def test_access_search_never_exposes_unmanaged_location_names_or_counts(self):
        with test_agency_modules({INVENTORY}):
            for index in range(101):
                create_location(
                    name=f"Secret Cabinet {index:03d}", **self.context(self.admin)
                )
            manageable_id = create_location(
                name="Managed Cabinet", **self.context(self.admin)
            ).body["location_id"]
            self.grant_inventory(
                built_in_role="SUPERVISOR",
                permission="manage_access",
                location_id=manageable_id,
                effect="ALLOW",
            )

            request = RequestFactory().get("/inventory/access/")
            request.cya_user = self.supervisor
            response = _page(request, self.supervisor)

            unprivileged_request = RequestFactory().get(
                "/inventory/access/", {"location_q": "Secret Cabinet"}
            )
            unprivileged_request.cya_user = self.crew
            unprivileged_response = _page(unprivileged_request, self.crew)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Managed Cabinet")
        self.assertNotContains(response, "Secret Cabinet")
        self.assertNotContains(response, "Next 100 locations")
        self.assertEqual(unprivileged_response.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="MANAGE_INVENTORY_ACCESS", outcome="DENIED", actor_user=self.crew
            ).exists()
        )

    def test_explain_request_without_manage_scope_is_denied_and_audited(self):
        request = RequestFactory().post(
            "/inventory/access/",
            {
                "stage": "explain",
                "location_id": "root",
                "permission": "view_stock",
                "subject_email": self.admin.email,
            },
        )
        request.cya_user = self.supervisor
        with test_agency_modules({INVENTORY}):
            response = inventory_access(request)

        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="MANAGE_INVENTORY_ACCESS", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )

    def test_explain_request_rejects_an_unknown_permission_as_bad_input(self):
        request = RequestFactory().post(
            "/inventory/access/",
            {
                "stage": "explain",
                "location_id": "root",
                "permission": "manage_everything",
                "subject_email": self.crew.email,
            },
        )
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            response = inventory_access(request)

        self.assertEqual(response.status_code, 400)

    def test_inventory_off_access_page_hides_locations_and_keeps_root_scope(self):
        request = RequestFactory().get(
            "/inventory/access/",
            {"location_q": "Confidential Cabinet", "location_offset": "100"},
        )
        request.cya_user = self.admin
        with test_agency_modules(set()):
            response = _page(request, self.admin)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Only agency-root grants are available")
        self.assertContains(response, 'value="root"')
        self.assertNotContains(response, 'name="location_q"')
        self.assertNotContains(response, "Confidential Cabinet")

    def test_view_as_refuses_a_pending_access_page_bootstrap_and_records_the_refusal(self):
        from cya.inventory import access_views

        request = RequestFactory().get("/inventory/access/")
        request.resolver_match = SimpleNamespace(
            url_name="inventory-access", view_name="inventory-access", kwargs={}
        )
        request.cya_user = self.admin
        request.cya_view_as_context = ViewAsContext(
            str(new_id()), str(self.admin.pk), str(self.admin.pk), str(self.org.pk)
        )
        selection = SimpleNamespace(
            routed=True,
            agency_id=str(self.org.pk),
            offboarding_id=None,
        )

        with (
            patch("cya.inventory.access_views.selected", return_value=selection),
            patch("cya.inventory.access_views.module_is_subscribed", return_value=True),
            patch(
                "cya.authorization.inventory_bootstrap.inventory_access_bootstrap_pending",
                return_value=True,
            ),
            patch(
                "cya.authorization.inventory_bootstrap.ensure_inventory_access_bootstrap"
            ) as ensure_bootstrap,
            patch("cya.routing.troubleshoot.record_request") as record_request,
            patch("cya.view_as.context._audit_refusal") as audit_refusal,
        ):
            response = ViewAsMiddleware(access_views.access)(request)

        self.assertEqual(response.status_code, 403)
        ensure_bootstrap.assert_not_called()
        record_request.assert_called_once()
        self.assertEqual(record_request.call_args.kwargs["outcome"], "REFUSED")
        audit_refusal.assert_called_once()

    def test_builtin_role_revocation_cannot_remove_last_root_access_manager(self):
        self._make_supervisor_last_root_access_manager()
        with self.assertRaises(CommandRefused) as caught:
            change_role(
                role="SUPERVISOR",
                action="REVOKE",
                **(self.context(self.admin) | {"target_id": str(self.supervisor.pk)}),
            )
        self.assertEqual(caught.exception.reason_code, "LAST_ROOT_ACCESS_MANAGER")

    def test_bulk_role_change_cannot_remove_last_root_access_manager(self):
        self._make_supervisor_last_root_access_manager()
        current = set(current_role_codes(self.supervisor))
        selected = current - {"SUPERVISOR"}
        with self.assertRaises(CommandRefused) as caught:
            change_roles(
                **(self.context(self.admin) | {"target_id": str(self.supervisor.pk)}),
                expected_roles=current,
                selected_roles=selected,
            )
        self.assertEqual(caught.exception.reason_code, "LAST_ROOT_ACCESS_MANAGER")

    def test_deactivation_cannot_remove_last_root_access_manager(self):
        self._make_supervisor_last_root_access_manager()
        with self.assertRaises(CommandRefused) as caught:
            set_user_active(
                active=False,
                **(self.context(self.admin) | {"target_id": str(self.supervisor.pk)}),
            )
        self.assertEqual(caught.exception.reason_code, "LAST_ROOT_ACCESS_MANAGER")
        self.supervisor.refresh_from_db()
        self.assertTrue(self.supervisor.active)

    def test_removing_a_root_manager_succeeds_with_another_manager(self):
        self._make_supervisor_last_root_access_manager()
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="ADMINISTRATOR",
                permission="manage_access",
                effect="ALLOW",
                **self.context(self.supervisor),
            )

        result = change_role(
            role="SUPERVISOR",
            action="REVOKE",
            **(self.context(self.admin) | {"target_id": str(self.supervisor.pk)}),
        )

        self.assertEqual(result.body["code"], "SAVED")

    def test_post_rerender_preserves_location_and_role_search_pages(self):
        request = RequestFactory().post(
            "/inventory/access/",
            {
                "location_q": "Cabinet",
                "location_offset": "100",
                "role_q": "Response",
                "role_offset": "200",
            },
        )
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            response = _page(request, self.admin)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="location_offset" value="100"')
        self.assertContains(response, 'name="role_q" value="Response"')
        self.assertContains(response, 'name="role_offset" value="200"')

    def test_grant_revision_and_tombstone_are_receipt_linked(self):
        first = self.grant_inventory()
        second = self.grant_inventory(effect="NONE")
        rows = list(InventoryGrant.objects.filter(built_in_role="SUPERVISOR").order_by("revision"))
        self.assertEqual([row.effect for row in rows], ["ALLOW", "NONE"])
        self.assertEqual([row.revision for row in rows], [1, 2])
        self.assertIsNone(rows[0].prior_grant_id)
        self.assertEqual(rows[1].prior_grant_id, rows[0].pk)
        self.assertEqual(str(first.body["grant_id"]), str(rows[0].pk))
        self.assertEqual(str(second.body["grant_id"]), str(rows[1].pk))
        self.assertEqual(rows[0].command.command_type, "INVENTORY_GRANT_SET")

    def test_current_entries_reads_only_the_latest_revision_per_scope(self):
        first = self.grant_inventory()
        latest = self.grant_inventory(effect="DENY")

        entries = current_entries(organization_id=self.org.pk, role_ids={"SUPERVISOR"})

        matching = [
            entry
            for entry in entries
            if entry.permission == "manage_storage" and entry.location_id is None
        ]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0].effect, "DENY")
        self.assertEqual(matching[0].entry_id, str(latest.body["grant_id"]))
        self.assertNotEqual(matching[0].entry_id, str(first.body["grant_id"]))

        self.grant_inventory(effect="NONE")
        entries = current_entries(organization_id=self.org.pk, role_ids={"SUPERVISOR"})
        self.assertFalse(
            any(
                entry.permission == "manage_storage" and entry.location_id is None
                for entry in entries
            )
        )

    def test_legacy_subscriber_backfill_does_not_restore_changed_starting_grants(self):
        from cya.authorization.inventory_bootstrap import ensure_inventory_access_bootstrap

        changed = self.grant_inventory(
            built_in_role="ADMINISTRATOR", permission="view_stock", effect="DENY"
        )
        self.assertIsNone(ensure_inventory_access_bootstrap(str(self.org.pk)))
        entries = current_entries(organization_id=self.org.pk, role_ids={"ADMINISTRATOR"})
        view_stock = next(entry for entry in entries if entry.permission == "view_stock")
        self.assertEqual(view_stock.effect, "DENY")
        self.assertEqual(view_stock.entry_id, str(changed.body["grant_id"]))

    def test_actor_cannot_grant_a_permission_the_actor_does_not_hold(self):
        self.grant_inventory(built_in_role="ADMINISTRATOR", permission="adjust", effect="DENY")
        with self.assertRaises(CommandDenied):
            self.grant_inventory(permission="adjust", effect="ALLOW")

    def test_actor_without_manage_access_is_denied(self):
        context = self.context(self.supervisor)
        with test_agency_modules({INVENTORY}), self.assertRaises(CommandDenied):
            set_inventory_grant(
                built_in_role="CREW",
                permission="view_stock",
                location_id=None,
                effect="ALLOW",
                **context,
            )

    def test_actor_without_manage_access_cannot_probe_custom_role_ids(self):
        context = self.context(self.supervisor)
        with test_agency_modules({INVENTORY}), self.assertRaises(CommandDenied):
            set_inventory_grant(
                custom_role_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c21",
                permission="view_stock",
                location_id=None,
                effect="ALLOW",
                **context,
            )

    def test_actor_without_manage_access_cannot_probe_location_ids(self):
        with test_agency_modules({INVENTORY}):
            location_id = create_location(name="Private", **self.context(self.admin)).body[
                "location_id"
            ]
            missing_location_id = str(new_id())
            for target_location_id in (location_id, missing_location_id):
                with (
                    self.subTest(location_id=target_location_id),
                    self.assertRaises(CommandDenied),
                ):
                    set_inventory_grant(
                        built_in_role="CREW",
                        permission="view_stock",
                        location_id=target_location_id,
                        effect="ALLOW",
                        **self.context(self.supervisor),
                    )

            with self.assertRaises(CommandRefused) as caught:
                set_inventory_grant(
                    built_in_role="CREW",
                    permission="view_stock",
                    location_id=missing_location_id,
                    effect="ALLOW",
                    **self.context(self.admin),
                )
        self.assertEqual(caught.exception.reason_code, "LOCATION_NOT_FOUND")

    def test_root_only_permissions_refuse_a_location_scope(self):
        with test_agency_modules({INVENTORY}):
            location_id = create_location(name="Catalog Scope", **self.context(self.admin)).body[
                "location_id"
            ]
            with self.assertRaises(CommandRefused) as caught:
                self.grant_inventory(permission="catalog", location_id=location_id)
        self.assertEqual(caught.exception.reason_code, "ROOT_PERMISSION_REQUIRED")
