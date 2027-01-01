"""Changing an agency's modules in the console (SPEC 16.0.0 TEN-7, issue #541).

Covers the service and the console page: who may change modules, the "at least one" rule, the
routing audit event with its agency copy, the append-only change
row, a retry that changes nothing, and that a change takes effect at the agency's next read.
Inventory can be subscribed independently of Ambulance checks.
"""

from unittest import mock

from django.db import connections
from django.test import TransactionTestCase

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.routing import module_changes, names
from cya.routing.audit import RoutingActor
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    MODULE_EQUIPMENT_MAINTENANCE,
    MODULE_INVENTORY,
    MODULE_KEYS,
    MODULE_VEHICLE_CHECKS,
    MODULE_VEHICLE_MAINTENANCE,
    Agency,
    AgencyModuleChange,
    RoutingAuditEvent,
    RoutingAuditOutbox,
)
from cya.routing.modules import subscribed_modules
from cya.routing.schema import code_migrations
from cya.routing.test_troubleshoot_scope import admin_client, make_admin
from cya.routing.tests import RoutingAuditCleanup, subscribe_for_test
from cya.testing.agency import TEST_AGENCY_ID
from cya.testing.installed import requires_full_install, requires_module

REASON = "The agency starts using Inventory."
ALL_AVAILABLE = mock.patch.object(module_changes, "SUBSCRIBABLE_MODULES", frozenset(MODULE_KEYS))


class ModuleChangeCase(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        Organization.objects.create(
            id=TEST_AGENCY_ID, name="Agency 541 tenant database", station_zone="UTC"
        )
        self.agency = Agency.objects.using(ROUTING_ALIAS).create(
            id=TEST_AGENCY_ID,
            name="Agency 541 for tests",
            database_name=names.database_name(TEST_AGENCY_ID),
            applied_migrations=[list(pair) for pair in sorted(code_migrations())],
        )
        subscribe_for_test(TEST_AGENCY_ID)
        self.admin = make_admin()

    def change(self, module, subscribed, *, actor=None, operation_id=None, reason=REASON):
        return module_changes.change_module(
            agency_id=TEST_AGENCY_ID,
            module=module,
            subscribed=subscribed,
            reason=reason,
            actor=actor or RoutingActor.system_admin(str(self.admin.pk)),
            operation_id=operation_id or new_id(),
        )

    def writes(self):
        return (
            AgencyModuleChange.objects.using(ROUTING_ALIAS).count(),
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).count(),
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).count(),
        )

    def refused(self, code, *args, **kwargs):
        before = self.writes()
        with self.assertRaises(module_changes.ModuleChangeRefused) as caught:
            self.change(*args, **kwargs)
        self.assertEqual(caught.exception.args[0], code)
        self.assertEqual(self.writes(), before)


class ModuleChangeServiceTests(ModuleChangeCase):
    @requires_module("inventory")
    def test_subscribing_records_the_change_its_event_and_the_agency_copy(self):
        with ALL_AVAILABLE:
            result = self.change(MODULE_INVENTORY, True)
        self.assertFalse(result.replayed)
        self.assertEqual(result.modules, {MODULE_VEHICLE_CHECKS, MODULE_INVENTORY})
        self.assertEqual(
            subscribed_modules(TEST_AGENCY_ID), {MODULE_VEHICLE_CHECKS, MODULE_INVENTORY}
        )
        row = AgencyModuleChange.objects.using(ROUTING_ALIAS).get(source=AgencyModuleChange.CONSOLE)
        self.assertEqual((row.module, row.subscribed, row.reason), (MODULE_INVENTORY, True, REASON))
        event = row.audit_event
        self.assertEqual(event.action, AgencyModuleChange.SUBSCRIBE)
        self.assertEqual(str(event.actor_id), str(self.admin.pk))
        self.assertEqual(str(event.agency_id), TEST_AGENCY_ID)
        self.assertEqual(event.recorded_at, row.recorded_at)
        self.assertTrue(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(event=event).exists()
        )
        from cya.inventory.facade import InventoryGrant

        grants = InventoryGrant.objects.filter(organization_id=TEST_AGENCY_ID)
        self.assertEqual(grants.count(), 13)
        self.assertEqual(
            set(grants.values_list("permission", flat=True)),
            {
                "view_stock",
                "withdraw",
                "manage_stock",
                "adjust",
                "manage_storage",
                "manage_access",
                "catalog",
                "financial_view",
                "financial_manage",
                "property",
                "directory",
                "inventory_settings",
                "backdate_beyond_window",
            },
        )

    def test_a_maintenance_module_starts_with_its_grants_and_a_retry_adds_none(self):
        from cya.maintenance.models import MaintenanceGrant

        self.change(MODULE_VEHICLE_MAINTENANCE, True)
        grants = MaintenanceGrant.objects.filter(organization_id=TEST_AGENCY_ID)
        self.assertEqual(
            sorted(grants.values_list("module", "built_in_role").distinct()),
            [
                (MODULE_VEHICLE_MAINTENANCE, "ADMINISTRATOR"),
                (MODULE_VEHICLE_MAINTENANCE, "SUPERVISOR"),
                (MODULE_VEHICLE_MAINTENANCE, "VEHICLE_OFFICER"),
            ],
        )
        recorded = set(grants.values_list("pk", flat=True))
        # MNT-11: ending keeps the data, and subscribing again finds it unchanged.
        self.change(MODULE_VEHICLE_MAINTENANCE, False)
        self.assertEqual(set(grants.values_list("pk", flat=True)), recorded)
        self.change(MODULE_VEHICLE_MAINTENANCE, True)
        self.assertEqual(set(grants.values_list("pk", flat=True)), recorded)
        self.change(MODULE_EQUIPMENT_MAINTENANCE, True)
        self.assertEqual(
            set(grants.values_list("module", flat=True)),
            {MODULE_VEHICLE_MAINTENANCE, MODULE_EQUIPMENT_MAINTENANCE},
        )

    @requires_module("inventory")
    def test_an_agency_reaches_every_combination_of_the_modules(self):
        """SPEC 20.0.0 TEN-7: 31 combinations, each reached by one change from the one before."""
        keys = sorted(MODULE_KEYS)
        now = {MODULE_VEHICLE_CHECKS}
        reached = {frozenset(now)}
        # A Gray code changes one module at a time; the empty set is skipped (at least one).
        codes = [number ^ (number >> 1) for number in range(2 ** len(keys))]
        sets = [{key for bit, key in enumerate(keys) if code >> bit & 1} for code in codes]
        start = sets.index(now)
        for wanted in sets[start + 1 :] + sets[1:start]:
            for key in sorted(wanted - now) + sorted(now - wanted):
                # Purchasing is not offered yet (issue #622), but every service can hold it.
                with ALL_AVAILABLE:
                    result = self.change(key, key in wanted)
                now ^= {key}
                self.assertEqual(result.modules, now)
                self.assertEqual(subscribed_modules(TEST_AGENCY_ID), now)
                reached.add(frozenset(now))
        self.assertEqual(len(reached), 31)

    def test_a_module_that_is_not_available_is_refused(self):
        with mock.patch.object(
            module_changes, "SUBSCRIBABLE_MODULES", frozenset({MODULE_VEHICLE_CHECKS})
        ):
            self.refused("module_not_available", MODULE_VEHICLE_MAINTENANCE, True)

    @requires_module("inventory")
    def test_inventory_and_maintenance_may_be_subscribed_in_either_order(self):
        """MAZ-5: maintenance brings catalog management, and Inventory adds only the rest."""
        from cya.inventory.facade import InventoryGrant

        grants = InventoryGrant.objects.filter(organization_id=TEST_AGENCY_ID)
        with ALL_AVAILABLE:
            self.change(MODULE_EQUIPMENT_MAINTENANCE, True)
            self.assertEqual(
                list(grants.values_list("built_in_role", "permission", "effect")),
                [("ADMINISTRATOR", "catalog", "ALLOW")],
            )
            self.change(MODULE_INVENTORY, True)
            self.assertEqual(grants.count(), 13)
            self.change(MODULE_VEHICLE_MAINTENANCE, True)
        self.assertEqual(grants.count(), 13)
        self.assertEqual(set(grants.values_list("revision", flat=True)), {1})

    def test_no_subscription_is_recorded_when_the_starting_grants_fail(self):
        with mock.patch(
            "cya.maintenance.bootstrap.bootstrap_maintenance_access", side_effect=OSError
        ):
            self.refused("maintenance_access_bootstrap_failed", MODULE_VEHICLE_MAINTENANCE, True)

    def test_ending_keeps_another_module_and_the_latest_change_decides(self):
        with ALL_AVAILABLE:
            self.change(MODULE_INVENTORY, True)
            result = self.change(MODULE_VEHICLE_CHECKS, False)
            self.assertEqual(result.modules, {MODULE_INVENTORY})
            self.assertEqual(subscribed_modules(TEST_AGENCY_ID), {MODULE_INVENTORY})
            self.change(MODULE_VEHICLE_CHECKS, True)
        self.assertEqual(
            subscribed_modules(TEST_AGENCY_ID), {MODULE_VEHICLE_CHECKS, MODULE_INVENTORY}
        )
        end = AgencyModuleChange.objects.using(ROUTING_ALIAS).get(subscribed=False)
        self.assertEqual(end.audit_event.action, AgencyModuleChange.END)

    def test_an_agency_keeps_at_least_one_module(self):
        self.refused("last_module", MODULE_VEHICLE_CHECKS, False)

    def test_inventory_can_be_subscribed_without_ambulance_checks(self):
        with ALL_AVAILABLE:
            self.change(MODULE_INVENTORY, True)
            result = self.change(MODULE_VEHICLE_CHECKS, False)
        self.assertEqual(result.modules, {MODULE_INVENTORY})

    def test_no_change_and_bad_input_are_refused(self):
        self.refused("already_subscribed", MODULE_VEHICLE_CHECKS, True)
        self.refused("not_subscribed", MODULE_INVENTORY, False)
        self.refused("invalid_module", "paper", True)
        self.refused("invalid_reason", MODULE_VEHICLE_CHECKS, True, reason="   ")
        self.refused("invalid_reason", MODULE_VEHICLE_CHECKS, True, reason="x" * 501)

    def test_only_an_active_system_administrator_changes_modules(self):
        from django.utils import timezone

        self.admin.active = False
        self.admin.deactivated_at = timezone.now()
        self.admin.save(using=ROUTING_ALIAS, update_fields=["active", "deactivated_at"])
        with ALL_AVAILABLE:
            self.refused("system_admin_actor_inactive", MODULE_INVENTORY, True)
            self.refused(
                "system_admin_actor_inactive",
                MODULE_INVENTORY,
                True,
                actor=RoutingActor.operator("not a system administrator"),
            )

    def test_a_suspended_agency_is_refused(self):
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(state=Agency.SUSPENDED)
        with ALL_AVAILABLE:
            self.refused("agency_not_active", MODULE_INVENTORY, True)

    def test_a_retry_changes_nothing_and_a_reused_id_is_refused(self):
        operation_id = new_id()
        with ALL_AVAILABLE:
            self.change(MODULE_INVENTORY, True, operation_id=operation_id)
            before = self.writes()
            again = self.change(MODULE_INVENTORY, True, operation_id=operation_id)
            self.assertTrue(again.replayed)
            self.assertEqual(self.writes(), before)
            self.refused(
                "operation_id_conflict",
                MODULE_VEHICLE_CHECKS,
                False,
                operation_id=operation_id,
            )

    def open_access(self, **kwargs):
        from cya.routing import troubleshoot
        from cya.routing.models import TroubleshootAccess

        return troubleshoot.open_access(
            administrator_id=str(self.admin.pk),
            agency_id=TEST_AGENCY_ID,
            scope_kind=TroubleshootAccess.CONFIGURATION,
            scope_ids=[],
            reason="Looking at a reported problem.",
            operation_id=new_id(),
            **kwargs,
        )

    def test_nothing_changes_while_the_administrator_has_troubleshooting_access_open(self):
        self.open_access()
        with ALL_AVAILABLE:
            self.refused("troubleshooting_access_open", MODULE_INVENTORY, True)
            self.refused("troubleshooting_access_open", MODULE_VEHICLE_CHECKS, False)
        self.assertEqual(subscribed_modules(TEST_AGENCY_ID), {MODULE_VEHICLE_CHECKS})
        # Another administrator, with no access open, still can.
        with ALL_AVAILABLE:
            self.change(
                MODULE_INVENTORY, True, actor=RoutingActor.system_admin(str(make_admin().pk))
            )
        self.assertEqual(
            subscribed_modules(TEST_AGENCY_ID), {MODULE_VEHICLE_CHECKS, MODULE_INVENTORY}
        )

    def test_an_expired_access_is_recorded_as_ended_and_does_not_refuse(self):
        from datetime import timedelta

        from django.utils import timezone

        from cya.routing.models import TroubleshootEnd

        expired = self.open_access(now=timezone.now() - timedelta(hours=5))
        with ALL_AVAILABLE:
            result = self.change(MODULE_INVENTORY, True)
        self.assertFalse(result.replayed)
        self.assertTrue(
            TroubleshootEnd.objects.using(ROUTING_ALIAS).filter(access_id=expired.pk).exists()
        )

    def test_a_retry_after_a_later_change_reports_the_current_modules(self):
        operation_id = new_id()
        with ALL_AVAILABLE:
            self.change(MODULE_INVENTORY, True, operation_id=operation_id)
            self.change(MODULE_INVENTORY, False)
            again = self.change(MODULE_INVENTORY, True, operation_id=operation_id)
        self.assertTrue(again.replayed)
        self.assertFalse(again.subscribed)
        self.assertEqual(again.modules, {MODULE_VEHICLE_CHECKS})

    def test_the_runtime_cannot_insert_a_console_change_without_its_event(self):
        from django.db import OperationalError

        with self.assertRaises(OperationalError), connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(
                "INSERT INTO routing_agency_module_change "
                "(id, agency_id, module, subscribed, source, reason, recorded_at) "
                "VALUES (%s, %s, 'inventory', 1, 'CONSOLE', 'forged', UTC_TIMESTAMP(6))",
                [new_id().replace("-", ""), TEST_AGENCY_ID.replace("-", "")],
            )


class ModuleConsoleTests(ModuleChangeCase):
    def setUp(self):
        super().setUp()
        self.client = admin_client(self.admin)
        self.path = f"/system-admin/agencies/{TEST_AGENCY_ID}/modules/"

    def test_the_agency_page_links_the_modules_page_which_says_what_a_change_does(self):
        self.assertContains(self.client.get(f"/system-admin/agencies/{TEST_AGENCY_ID}/"), self.path)
        page = self.client.get(self.path)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "<h1>", count=1)
        self.assertContains(page, "only module, so it cannot be ended")
        self.assertContains(page, "Catalog, suppliers, station stock, accountable property")
        self.assertContains(page, "Chosen at setup")

    def test_submitting_changes_the_module_and_resubmitting_changes_nothing(self):
        data = {
            "module": MODULE_INVENTORY,
            "change": "subscribe",
            "reason": REASON,
            "operation_id": new_id(),
        }
        with ALL_AVAILABLE:
            response = self.client.post(self.path, data)
            self.assertContains(response, "Recorded.")
            self.assertContains(response, "now has")
            before = self.writes()
            again = self.client.post(self.path, data)
            self.assertContains(again, "This request was already recorded.")
            self.assertNotContains(again, "now has")
        self.assertEqual(self.writes(), before)
        self.assertIn(MODULE_INVENTORY, subscribed_modules(TEST_AGENCY_ID))

    def test_a_refusal_shows_the_form_again_with_the_same_operation(self):
        operation_id = new_id()
        with ALL_AVAILABLE:
            response = self.client.post(
                self.path,
                {
                    "module": MODULE_INVENTORY,
                    "change": "subscribe",
                    "reason": "   ",
                    "operation_id": operation_id,
                },
            )
        self.assertContains(response, "Enter a reason", status_code=409)
        self.assertContains(response, operation_id, status_code=409)
        self.assertEqual(subscribed_modules(TEST_AGENCY_ID), {MODULE_VEHICLE_CHECKS})

    def test_ending_the_last_module_is_refused(self):
        response = self.client.post(
            self.path,
            {
                "module": MODULE_VEHICLE_CHECKS,
                "change": "end",
                "reason": REASON,
                "operation_id": new_id(),
            },
        )
        self.assertContains(response, "at least one module", status_code=409)
        self.assertEqual(subscribed_modules(TEST_AGENCY_ID), {MODULE_VEHICLE_CHECKS})

    def test_a_missing_operation_or_unknown_agency_is_refused(self):
        response = self.client.post(
            self.path, {"module": MODULE_INVENTORY, "change": "subscribe", "reason": REASON}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            self.client.get(f"/system-admin/agencies/{new_id()}/modules/").status_code, 404
        )

    def test_an_agency_session_cannot_reach_the_page(self):
        from django.test import Client

        self.assertNotEqual(Client().get(self.path).status_code, 200)


@requires_full_install
class ResumedModuleJobTests(ModuleChangeCase):
    """OQ-98: after an agency subscribes to a module again, its jobs create, generate and
    escalate nothing for the time the module was off."""

    def test_resumed_at_is_the_latest_subscription_after_an_end(self):
        from cya.routing.modules import resumed_at

        self.assertIsNone(resumed_at(TEST_AGENCY_ID, MODULE_VEHICLE_CHECKS))
        with ALL_AVAILABLE:
            self.change(MODULE_INVENTORY, True)
            self.assertIsNone(resumed_at(TEST_AGENCY_ID, MODULE_INVENTORY))
            self.change(MODULE_VEHICLE_CHECKS, False)
            self.assertIsNone(resumed_at(TEST_AGENCY_ID, MODULE_VEHICLE_CHECKS))
            self.change(MODULE_VEHICLE_CHECKS, True)
        again = AgencyModuleChange.objects.using(ROUTING_ALIAS).filter(
            module=MODULE_VEHICLE_CHECKS, subscribed=True, source=AgencyModuleChange.CONSOLE
        )
        self.assertEqual(resumed_at(TEST_AGENCY_ID, MODULE_VEHICLE_CHECKS), again.get().recorded_at)

    def test_breaks_are_all_the_times_without_the_module(self):
        from cya.routing.modules import breaks

        self.assertEqual(breaks(TEST_AGENCY_ID, MODULE_VEHICLE_CHECKS), ())
        with ALL_AVAILABLE:
            self.change(MODULE_INVENTORY, True)
            for subscribed in (False, True, False):
                self.change(MODULE_VEHICLE_CHECKS, subscribed)
        off, on, off_again = (
            AgencyModuleChange.objects.using(ROUTING_ALIAS)
            .filter(module=MODULE_VEHICLE_CHECKS, source=AgencyModuleChange.CONSOLE)
            .order_by("recorded_at", "id")
            .values_list("recorded_at", flat=True)
        )
        self.assertEqual(
            breaks(TEST_AGENCY_ID, MODULE_VEHICLE_CHECKS), ((off, on), (off_again, None))
        )

    def test_the_test_agency_has_no_resumption(self):
        from cya.routing.modules import VEHICLE_CHECKS, current_breaks, current_resumed_at

        self.assertIsNone(current_resumed_at(VEHICLE_CHECKS))
        self.assertEqual(current_breaks(VEHICLE_CHECKS), ())

    def test_generation_starts_no_earlier_than_the_resumption(self):
        from datetime import timedelta

        from django.utils import timezone

        from cya.obligations import generation

        since = timezone.now() - timedelta(hours=1)
        with mock.patch.object(generation, "_reconcile_vehicles") as reconcile:
            generation.run_generation(TEST_AGENCY_ID, lookback=48, horizon=1, not_before=since)
            self.assertEqual(reconcile.call_args.args[2], since)
            generation.run_generation(TEST_AGENCY_ID, lookback=48, horizon=1)
            self.assertLess(reconcile.call_args.args[2], since - timedelta(hours=40))

    def test_each_job_passes_the_resumption(self):
        import io

        from django.core.management import call_command

        from cya.accounts.models import Organization

        Organization.objects.get_or_create(
            id=TEST_AGENCY_ID, defaults={"name": "Agency 541", "station_zone": "UTC"}
        )
        since = object()
        for command, target in (
            (
                "generate_obligations",
                "cya.obligations.management.commands.generate_obligations.run_generation",
            ),
            (
                "notify_overdue",
                "cya.deficiencies.management.commands.notify_overdue.notify_overdue",
            ),
            (
                "notify_check_due",
                "cya.operations.management.commands.notify_check_due.notify_check_due",
            ),
            (
                "notify_expiration_warnings",
                "cya.operations.management.commands.notify_expiration_warnings"
                ".notify_expiration_warnings",
            ),
        ):
            module = target.rsplit(".", 1)[0]
            with (
                self.subTest(command),
                mock.patch(f"{module}.current_resumed_at", return_value=since),
                mock.patch(target) as job,
            ):
                job.return_value = mock.MagicMock(changed=[], failed=[])
                args = (
                    ["--organization", TEST_AGENCY_ID] if command == "generate_obligations" else []
                )
                try:
                    call_command(command, *args, stdout=io.StringIO())
                except Exception:  # noqa: BLE001 - only the call matters here
                    pass
                self.assertIs(job.call_args.kwargs["not_before"], since)
