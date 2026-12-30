"""Agency modules (SPEC 16.0.0 TEN-7, §3.3a; issue #541; first gate issue #367).

The required test: every URL route, WebSocket route, §3.3 action, command and recurring per-agency
job has a module mark, and an agency without a module is refused at each layer.
"""

import ast
import io
import re
from contextlib import nullcontext
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase
from django.urls import URLPattern, URLResolver, get_resolver

from cya.authorization import policy
from cya.authorization.policy import POLICY, ROW_PARTS, permitted
from cya.core import audit_commands
from cya.routing import modules, provisioning, registries
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS, no_agency, use_agency
from cya.routing.models import (
    MODULE_KEYS,
    MODULES_FIELD_MAX,
    MODULES_FIELD_PATTERN,
    Agency,
    AgencyModuleChange,
    RoutingAuditOutbox,
)
from cya.routing.names import database_name
from cya.routing.tests import RoutingAuditCleanup
from cya.shell import navigation
from cya.testing.agency import TEST_AGENCY_ID, TEST_SELECTION
from cya.testing.equipment_checks import open_equipment_checks
from cya.testing.installed import requires_full_install, requires_module
from cya.view_as.context import ViewAsContext
from cya.view_as.middleware import ViewAsMiddleware
from cya.view_as.routes import WEBSOCKET_ROUTE_NAMES

REPO = Path(settings.BASE_DIR)
ACTOR = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c01"
AGENCY = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c41"
NONE = ()


def url_names(patterns=None):
    names = set()
    for pattern in get_resolver().url_patterns if patterns is None else patterns:
        if isinstance(pattern, URLResolver):
            names |= url_names(pattern.url_patterns)
        elif isinstance(pattern, URLPattern) and pattern.name:
            names.add(pattern.name)
    return names


def application_files():
    for path in sorted((REPO / "cya").rglob("*.py")):
        relative = path.relative_to(REPO).as_posix()
        if "/migrations/" in relative or "/tests/" in relative or path.name.startswith("test"):
            continue
        yield relative, path


def run_command_calls():
    """(file, line, command type or None) for every run_command call in the application."""
    for relative, path in application_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name != "run_command":
                continue
            kind = next(
                (
                    keyword.value.value
                    for keyword in node.keywords
                    if keyword.arg == "command_type" and isinstance(keyword.value, ast.Constant)
                ),
                None,
            )
            yield relative, node.lineno, kind


def recurring_jobs():
    """The command each recurring per-agency job runs, from every deployment's service units."""
    jobs = {}
    for unit in sorted((REPO / "deploy").glob("*/*.service")):
        for match in re.finditer(r"for_agencies [^\n]*?-- ([a-z_]+)", unit.read_text()):
            jobs.setdefault(match.group(1), []).append(unit.relative_to(REPO).as_posix())
    return jobs


@requires_full_install
class RequiredModuleMarkTests(SimpleTestCase):
    """SPEC 16.0.0 TEN-7, Required test: no route, action, command or job is left unmarked."""

    def test_every_url_and_websocket_route_has_exactly_one_module_mark(self):
        routes = url_names() | WEBSOCKET_ROUTE_NAMES
        self.assertEqual(set(modules.ROUTE_MODULES), routes)
        self.assertLessEqual(set(modules.ROUTE_MODULES.values()), modules.MARKS)
        self.assertEqual(modules.route_module("vehicle-live-updates"), modules.VEHICLE_CHECKS)
        self.assertEqual(modules.route_module("inventory-home"), modules.INVENTORY)
        self.assertEqual(modules.route_module("inspection-item-catalog-map"), modules.BOTH)

    def test_every_notification_event_has_an_explicit_module_mark(self):
        from cya.notifications.recipients import defaults

        self.assertEqual(set(modules.NOTIFICATION_MODULES), set(defaults()))
        # Each event is owned by the module that produces it: inventory events (SPEC IRP-1,
        # issue #602) by Inventory, every other event by Ambulance checks.
        self.assertEqual(
            dict(modules.NOTIFICATION_MODULES),
            {
                event: (
                    modules.INVENTORY
                    if event.startswith("inventory.")
                    else modules.EQUIPMENT_MAINTENANCE
                    if event.startswith(
                        ("maintenance.equipment_", "equipment_problem.", "equipment_asset.")
                    )
                    else modules.VEHICLE_MAINTENANCE
                    if event.startswith("maintenance.")
                    else modules.VEHICLE_CHECKS
                )
                for event in defaults()
            },
        )
        self.assertEqual(
            {event for event in defaults() if event.startswith("inventory.")},
            {
                "inventory.discrepancy_opened",
                "inventory.discrepancy_assigned",
                "inventory.count_opened",
                "inventory.count_awaiting_review",
                "inventory.hold_placed",
                "inventory.hold_released",
                "inventory.transfer_dispatched",
                "inventory.transfer_received_short",
                "inventory.asset_assigned",
                "inventory.assignment_returned",
                "inventory.incident_reported",
                "inventory.incident_resolved",
                "inventory.stock_below_minimum",
                "inventory.stock_above_maximum",
                "inventory.expiry_warning",
                "inventory.stock_expired",
                "inventory.property_audit_due",
                "inventory.property_audit_overdue",
                "inventory.property_confirmation_requested",
                "inventory.property_confirmation_reminder",
                "inventory.property_confirmation_missed",
            },
        )

    def test_every_permission_action_has_exactly_one_module_mark(self):
        groups = (
            modules.CORE_ACTIONS,
            modules.VEHICLE_CHECKS_ACTIONS,
            modules.INVENTORY_ACTIONS,
            modules.MAINTENANCE_ACTIONS,
            modules.BOTH_ACTIONS,
            frozenset(modules.SHARED_ACTIONS),
        )
        self.assertEqual(set().union(*groups), set(POLICY) | set(ROW_PARTS))
        self.assertEqual(sum(len(group) for group in groups), len(POLICY) + len(ROW_PARTS))
        self.assertEqual(modules.action_module("configure_notifications"), modules.CORE)
        self.assertEqual(
            modules.action_module("configure_schedules_thresholds_notifications"),
            modules.VEHICLE_CHECKS,
        )
        self.assertEqual(
            ROW_PARTS["configure_notifications"], "configure_schedules_thresholds_notifications"
        )
        self.assertEqual(modules.action_module("map_inspection_item_catalog_items"), modules.BOTH)
        for module in (modules.VEHICLE_MAINTENANCE, modules.EQUIPMENT_MAINTENANCE):
            self.assertEqual(modules.action_module(f"configure_{module}_expiry_warnings"), module)
        self.assertTrue(policy._module_gate is not None, "the module gate is not installed")

    def test_every_command_is_marked_by_the_application_that_runs_it(self):
        calls = list(run_command_calls())
        self.assertTrue(calls)
        for relative, line, kind in calls:
            app = ".".join(relative.removesuffix(".py").split("/")[:2])
            with self.subTest(file=relative, line=line, command_type=kind):
                self.assertIn(app, modules.COMMAND_APPS)
        self.assertLessEqual(set(modules.COMMAND_APPS.values()), modules.MARKS)
        self.assertEqual(
            modules.command_module(SimpleNamespace(__module__="cya.kits.commands")),
            modules.VEHICLE_CHECKS,
        )
        self.assertIsNone(modules.command_module(SimpleNamespace(__module__="elsewhere")))
        # SPEC §10.16 INT-1 (issue #610): the mapping commands in cya.inventory name BOTH.
        self.assertEqual(
            modules.command_module(
                SimpleNamespace(
                    __module__="cya.inventory.item_catalog_map", cya_module=modules.BOTH
                )
            ),
            modules.BOTH,
        )

    def test_every_recurring_agency_job_has_a_module_mark(self):
        jobs = recurring_jobs()
        self.assertTrue(jobs)
        self.assertEqual(set(jobs), set(modules.JOB_MODULES))
        self.assertLessEqual(set(modules.JOB_MODULES.values()), modules.MARKS)
        # Core delivery runs, but a module's queued notices pause while that module is inactive.
        self.assertEqual(modules.JOB_MODULES["deliver_notifications"], modules.CORE)
        self.assertEqual(modules.JOB_MODULES["notify_maintenance_due_alerts"], modules.MAINTENANCE)
        for selected, expected in (
            ({modules.VEHICLE_MAINTENANCE}, True),
            ({modules.EQUIPMENT_MAINTENANCE}, True),
            ({modules.VEHICLE_MAINTENANCE, modules.EQUIPMENT_MAINTENANCE}, True),
            (set(), False),
        ):
            with self.subTest(selected=selected):
                self.assertEqual(
                    modules.has_module(
                        selected, modules.JOB_MODULES["notify_maintenance_due_alerts"]
                    ),
                    expected,
                )
        # Photo retention, purge propagation and recovery must continue for retained data
        # after an agency ends Ambulance checks.
        photo_lifecycle_jobs = {
            "acknowledge_deficiency_photo_purges",
            "archive_deficiency_photos",
            "cleanup_purged_deficiency_photo_copies",
            "export_deficiency_photo_purges",
            "prune_closed_deficiency_photo_copies",
            "restore_open_deficiency_photo_copies",
            "sweep_deficiency_photo_orphans",
        }
        self.assertEqual(
            {name: modules.CORE for name in photo_lifecycle_jobs},
            {name: modules.JOB_MODULES[name] for name in photo_lifecycle_jobs},
        )


class SelectedAgencyModuleTests(SimpleTestCase):
    @requires_full_install
    def test_the_test_agency_has_ambulance_checks_by_default(self):
        with use_agency(TEST_AGENCY_ID, TEST_SELECTION.database_name):
            self.assertTrue(modules.module_is_subscribed(modules.VEHICLE_CHECKS))
            self.assertFalse(modules.module_is_subscribed(modules.INVENTORY))
            self.assertFalse(modules.module_is_subscribed("parking"))

    @requires_module("inventory")
    def test_inventory_only_subscription_does_not_enable_vehicle_notifications(self):
        with modules.test_agency_modules({modules.INVENTORY}):
            events = modules.current_notification_events()
            self.assertTrue(events)
            self.assertTrue(all(event.startswith("inventory.") for event in events))
            self.assertTrue(navigation.route_available("inventory-home"))
            self.assertFalse(navigation.route_available("inspection"))

    @requires_module("inventory")
    def test_navigation_shows_only_the_subscribed_module(self):
        with mock.patch.object(navigation, "roles_for", return_value=navigation.ALL_ROLES):
            with modules.test_agency_modules({modules.INVENTORY}):
                nav = navigation.app_navigation(object(), "/inventory/")
            self.assertEqual([tab["key"] for tab in nav["tabs"]], ["home", "inventory"])
            self.assertTrue(nav["tabs"][1]["current"])

    def test_a_module_route_fails_closed_without_an_agency(self):
        @modules.require_module(modules.VEHICLE_CHECKS)
        def checklist_view(request):
            return HttpResponse("checklist")

        with no_agency():
            response = checklist_view(RequestFactory().get("/checklist/"))
        self.assertEqual(response.status_code, 404)

    @requires_full_install
    def test_an_unavailable_module_is_hidden_by_the_server(self):
        @modules.require_module(modules.INVENTORY)
        def inventory_view(request):
            return HttpResponse("inventory")

        response = inventory_view(RequestFactory().get("/inventory/"))
        self.assertEqual(response.status_code, 404)


class BothModulesMarkTests(SimpleTestCase):
    """SPEC §10.16 INT-1, §3.3a (issue #610): a mark available only with both modules."""

    def view(self, name):
        request = RequestFactory().get("/x/")
        request.resolver_match = SimpleNamespace(url_name=name)
        return modules.ModuleMiddleware(lambda r: HttpResponse()).process_view(
            request, None, (), {}
        )

    def test_the_mark_is_not_a_subscribable_module(self):
        self.assertIn(modules.BOTH, modules.MARKS)
        self.assertNotIn(modules.BOTH, provisioning.SUBSCRIBABLE_MODULES)
        self.assertEqual(
            modules.COMBINED[modules.BOTH], frozenset({modules.INVENTORY, modules.VEHICLE_CHECKS})
        )

    def test_has_module_needs_every_combined_module(self):
        both = {modules.INVENTORY, modules.VEHICLE_CHECKS}
        self.assertTrue(modules.has_module(both, modules.BOTH))
        self.assertFalse(modules.has_module({modules.INVENTORY}, modules.BOTH))
        self.assertFalse(modules.has_module({modules.VEHICLE_CHECKS}, modules.BOTH))
        self.assertFalse(modules.has_module(set(), modules.BOTH))
        self.assertTrue(modules.has_module(both, modules.INVENTORY))
        self.assertFalse(modules.has_module(both, "parking"))
        self.assertFalse(modules.has_module(both, None))

    @requires_module("inventory")
    def test_route_action_and_command_need_both_modules(self):
        for subscribed, expected in (
            (NONE, False),
            ({modules.INVENTORY}, False),
            ({modules.VEHICLE_CHECKS}, False),
            ({modules.INVENTORY, modules.VEHICLE_CHECKS}, True),
        ):
            with self.subTest(modules=sorted(subscribed)), modules.test_agency_modules(subscribed):
                self.assertEqual(modules.module_is_subscribed(modules.BOTH), expected)
                self.assertEqual(modules.available(modules.BOTH), expected)
                self.assertEqual(
                    navigation.route_available("inspection-item-catalog-map"), expected
                )
                response = self.view("inspection-item-catalog-map")
                if expected:
                    self.assertIsNone(response)
                else:
                    self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    permitted("map_inspection_item_catalog_items", ACTOR, ["ADMINISTRATOR"]),
                    expected,
                )


@requires_full_install
class SharedRecordMarkTests(SimpleTestCase):
    """SPEC 19.0.0 TEN-7, MNT-9, MNT-10 (issue #805): one of several modules is enough."""

    EXPECTED = {
        modules.VEHICLE_RECORDS: {"vehicle_checks", "vehicle_maintenance", "equipment_maintenance"},
        modules.METER_READINGS: {"vehicle_checks", "vehicle_maintenance"},
        modules.SUPPLIER_DIRECTORY: {"inventory", "vehicle_maintenance", "equipment_maintenance"},
        modules.ASSET_RECORDS: {"inventory", "equipment_maintenance"},
        modules.MAINTENANCE: {"vehicle_maintenance", "equipment_maintenance"},
        modules.CHECK_SETTINGS: {"vehicle_checks"},
    }

    def test_every_combination_of_modules(self):
        self.assertEqual(set(self.EXPECTED), set(modules.SHARED))
        for gate_open in (False, True):
            with mock.patch("cya.routing.modules._equipment_checks_open", return_value=gate_open):
                for size in range(len(MODULE_KEYS) + 1):
                    for chosen in combinations(MODULE_KEYS, size):
                        for mark, users in self.EXPECTED.items():
                            with self.subTest(modules=chosen, mark=mark, gate_open=gate_open):
                                available = bool(users & set(chosen))
                                if mark == modules.CHECK_SETTINGS:
                                    available = modules.VEHICLE_CHECKS in chosen or (
                                        modules.EQUIPMENT_MAINTENANCE in chosen and gate_open
                                    )
                                self.assertEqual(modules.has_module(set(chosen), mark), available)
                                with modules.test_agency_modules(chosen):
                                    self.assertEqual(modules.module_is_subscribed(mark), available)
                                    self.assertEqual(modules.available(mark), available)

    def test_a_shared_mark_is_not_a_subscribable_module(self):
        for mark in modules.SHARED:
            with self.subTest(mark=mark):
                self.assertIn(mark, modules.MARKS)
                self.assertNotIn(mark, MODULE_KEYS)
                self.assertNotIn(mark, provisioning.SUBSCRIBABLE_MODULES)
                # A subscription named like the mark gives nothing.
                self.assertFalse(modules.has_module({mark}, mark))

    def test_asset_record_hooks_are_registered_as_the_public_inventory_face(self):
        hooks = registries.registered_hooks("ASSET_RECORDS")
        self.assertEqual(
            set(hooks),
            {
                "contexts",
                "subjects",
                "recorded_place",
                "options",
                "place_history",
                "check_place_labels",
                "inventory_add_options",
                "equipment_place_options",
                "duplicate_serial_in_model",
                "custody_contexts",
                "create",
                "update",
                "move",
                "retire",
                "restore",
                "add_to_inventory",
                "set_status",
                "status_histories",
                "status_page",
                "status_until",
            },
        )
        self.assertEqual(hooks["contexts"].__module__, "cya.inventory.facade")

    @requires_full_install
    def test_shared_routes_and_actions_are_registered_and_marked_once(self):
        registered = {*registries.merged_set("ROUTES"), *modules.CORE_ROUTES}
        for name, mark in modules.SHARED_ROUTES.items():
            with self.subTest(route=name):
                self.assertIn(name, registered)
                self.assertEqual(modules.route_module(name), mark)
        for action, mark in modules.SHARED_ACTIONS.items():
            with self.subTest(action=action):
                self.assertEqual(modules.action_module(action), mark)
        self.assertLessEqual(
            {*modules.SHARED_ROUTES.values(), *modules.SHARED_ACTIONS.values()}, set(modules.SHARED)
        )

    def test_a_shared_notification_follows_the_mark(self):
        event = "synthetic.shared"
        marks = {**modules.NOTIFICATION_MODULES, event: modules.VEHICLE_RECORDS}
        with mock.patch.object(modules, "NOTIFICATION_MODULES", marks):
            for chosen, visible in (({"equipment_maintenance"}, True), ({"inventory"}, False)):
                with self.subTest(modules=chosen), modules.test_agency_modules(chosen):
                    self.assertEqual(event in modules.current_notification_events(), visible)


class MaintenanceModulesTests(SimpleTestCase):
    def test_a_new_agency_may_have_any_combination_of_the_modules(self):
        """SPEC 19.0.0 TEN-7: 15 combinations of one to four modules."""
        keys = sorted(provisioning.SUBSCRIBABLE_MODULES)
        choices = [
            chosen for size in range(1, len(keys) + 1) for chosen in combinations(keys, size)
        ]
        self.assertEqual(len(choices), 15)
        for chosen in choices:
            with self.subTest(modules=chosen):
                self.assertEqual(provisioning.check_modules(chosen), chosen)
                self.assertRegex(",".join(chosen), MODULES_FIELD_PATTERN)

    def test_purchasing_waits_for_its_starting_grants(self):
        """SPEC 20.0.0 PAZ-8: no agency has it until issue #623 records who may do what."""
        self.assertEqual(set(MODULE_KEYS) - provisioning.SUBSCRIBABLE_MODULES, {"purchasing"})
        with self.assertRaises(provisioning.ProvisioningRefused) as caught:
            provisioning.check_modules(["inventory", "purchasing"])
        self.assertEqual(caught.exception.code, "module_not_available")

    def test_a_module_that_is_not_available_is_refused_at_setup(self):
        with (
            mock.patch.object(provisioning, "SUBSCRIBABLE_MODULES", frozenset({"inventory"})),
            self.assertRaises(provisioning.ProvisioningRefused) as caught,
        ):
            provisioning.check_modules(["vehicle_maintenance"])
        self.assertEqual(caught.exception.code, "module_not_available")

    def test_the_columns_hold_every_module(self):
        field = AgencyModuleChange._meta.get_field("module")
        self.assertGreaterEqual(field.max_length, max(map(len, MODULE_KEYS)))
        every = ",".join(sorted(MODULE_KEYS))
        self.assertLessEqual(len(every), MODULES_FIELD_MAX)
        self.assertRegex(every, MODULES_FIELD_PATTERN)
        self.assertNotRegex("unknown", MODULES_FIELD_PATTERN)


@requires_full_install
class RefusalAtEveryLayerTests(SimpleTestCase):
    """An agency without Ambulance checks, whatever the user's roles (TEN-7)."""

    def view(self, name):
        request = RequestFactory().get("/x/")
        request.resolver_match = SimpleNamespace(url_name=name)
        return modules.ModuleMiddleware(lambda r: HttpResponse()).process_view(
            request, None, (), {}
        )

    @requires_module("vehicle_checks")
    def test_routes_answer_404_like_an_unknown_page(self):
        with modules.test_agency_modules(NONE):
            for name in ("inspection", "deficiencies", "status", "api-checks"):
                with self.subTest(name=name):
                    self.assertEqual(self.view(name).status_code, 404)
            self.assertEqual(self.view("inventory-home").status_code, 404)
            for name in ("home", "administration-roles", "api-notifications", "sign-out"):
                with self.subTest(name=name):
                    self.assertIsNone(self.view(name))
        self.assertIsNone(self.view("inspection"))
        self.assertEqual(self.view("not-a-marked-route").status_code, 404)
        with modules.test_agency_modules({modules.INVENTORY}):
            self.assertIsNone(self.view("inventory-home"))
            self.assertEqual(self.view("inspection").status_code, 404)

    def test_existing_inventory_subscriber_gets_the_one_time_access_baseline(self):
        selection = SimpleNamespace(
            routed=True,
            agency_id=TEST_AGENCY_ID,
            offboarding_id=None,
        )
        with (
            mock.patch("cya.routing.modules.selected", return_value=selection),
            mock.patch("cya.routing.modules.module_is_subscribed", return_value=True),
            mock.patch(
                "cya.authorization.inventory_bootstrap.inventory_access_bootstrap_pending",
                return_value=True,
            ),
            mock.patch(
                "cya.authorization.inventory_bootstrap.ensure_inventory_access_bootstrap"
            ) as ensure_bootstrap,
        ):
            self.assertIsNone(self.view("inventory-home"))
        ensure_bootstrap.assert_called_once_with(TEST_AGENCY_ID)

    def test_offboarding_inventory_requests_do_not_attempt_the_bootstrap_write(self):
        selection = SimpleNamespace(
            routed=True,
            agency_id=TEST_AGENCY_ID,
            offboarding_id="offboarding-id",
        )
        with (
            mock.patch("cya.routing.modules.selected", return_value=selection),
            mock.patch("cya.routing.modules.module_is_subscribed", return_value=True),
            mock.patch(
                "cya.authorization.inventory_bootstrap.inventory_access_bootstrap_pending",
                return_value=True,
            ),
            mock.patch(
                "cya.authorization.inventory_bootstrap.ensure_inventory_access_bootstrap"
            ) as ensure_bootstrap,
        ):
            self.assertIsNone(self.view("inventory-home"))
        ensure_bootstrap.assert_not_called()

    def test_failed_existing_subscriber_bootstrap_returns_a_sanitized_503(self):
        selection = SimpleNamespace(
            routed=True,
            agency_id=TEST_AGENCY_ID,
            offboarding_id=None,
        )
        with (
            mock.patch("cya.routing.modules.selected", return_value=selection),
            mock.patch("cya.routing.modules.module_is_subscribed", return_value=True),
            mock.patch(
                "cya.authorization.inventory_bootstrap.inventory_access_bootstrap_pending",
                return_value=True,
            ),
            mock.patch(
                "cya.authorization.inventory_bootstrap.ensure_inventory_access_bootstrap",
                side_effect=RuntimeError("sensitive database details"),
            ),
        ):
            response = self.view("inventory-home")
        self.assertEqual(response.status_code, 503)
        self.assertContains(
            response,
            "Inventory access is unavailable. Contact an agency administrator.",
            status_code=503,
        )
        self.assertNotContains(response, "sensitive database details", status_code=503)

    def test_view_as_refuses_a_pending_inventory_bootstrap_and_records_the_refusal(self):
        selection = SimpleNamespace(
            routed=True,
            agency_id=TEST_AGENCY_ID,
            offboarding_id=None,
        )
        request = RequestFactory().get("/inventory/")
        request.resolver_match = SimpleNamespace(
            url_name="inventory-home", view_name="inventory-home", kwargs={}
        )
        request.cya_view_as_context = ViewAsContext(ACTOR, ACTOR, ACTOR, TEST_AGENCY_ID)

        def get_response(current_request):
            result = modules.ModuleMiddleware(lambda _request: HttpResponse()).process_view(
                current_request, None, (), {}
            )
            return result or HttpResponse("Inventory")

        with (
            mock.patch("cya.routing.modules.selected", return_value=selection),
            mock.patch("cya.routing.modules.module_is_subscribed", return_value=True),
            mock.patch(
                "cya.authorization.inventory_bootstrap.inventory_access_bootstrap_pending",
                return_value=True,
            ),
            mock.patch(
                "cya.authorization.inventory_bootstrap.ensure_inventory_access_bootstrap"
            ) as ensure_bootstrap,
            mock.patch("cya.routing.troubleshoot.record_request") as record_request,
            mock.patch("cya.view_as.context._audit_refusal") as audit_refusal,
        ):
            response = ViewAsMiddleware(get_response)(request)

        self.assertEqual(response.status_code, 403)
        ensure_bootstrap.assert_not_called()
        record_request.assert_called_once()
        self.assertEqual(record_request.call_args.kwargs["outcome"], "REFUSED")
        audit_refusal.assert_called_once()

    @requires_module("vehicle_checks")
    def test_actions_are_denied_before_roles(self):
        self.assertTrue(permitted("record_check", ACTOR, ["ADMINISTRATOR"]))
        with modules.test_agency_modules(NONE):
            self.assertFalse(permitted("record_check", ACTOR, ["ADMINISTRATOR"]))
            self.assertFalse(permitted("manage_vehicles", ACTOR, ["ADMINISTRATOR"]))
            self.assertTrue(permitted("manage_users_roles", ACTOR, ["ADMINISTRATOR"]))
            self.assertTrue(permitted("configure_notifications", ACTOR, ["ADMINISTRATOR"]))
        # Inventory is defined later: no agency has it, so its action is denied everywhere.
        self.assertFalse(permitted("manage_inventory_catalog_orders", ACTOR, ["ADMINISTRATOR"]))

    @requires_module("vehicle_checks")
    def test_navigation_and_administration_links_leave_the_module_out(self):
        with modules.test_agency_modules(NONE):
            self.assertFalse(navigation.route_available("inspection"))
            self.assertFalse(navigation.route_available("vehicle-admin-list"))
            self.assertTrue(navigation.route_available("home"))
            self.assertTrue(navigation.route_available("administration-accounts"))
        self.assertTrue(navigation.route_available("inspection"))

    def run_job(self, name, *, have=NONE):
        row = SimpleNamespace(pk=TEST_AGENCY_ID, database_name=TEST_SELECTION.database_name)
        command = "cya.routing.management.commands.for_agencies"
        out = io.StringIO()
        with (
            modules.test_agency_modules(have),
            mock.patch(f"{command}.selected_agencies", return_value=[row]),
            mock.patch(f"{command}.agency_lock", return_value=nullcontext()),
            mock.patch(f"{command}.drop_begun", return_value=False),
            mock.patch(f"{command}.fence_of", return_value=(False, 0)),
            mock.patch(f"{command}.require_current_schema"),
            mock.patch(f"{command}.call_command") as run,
        ):
            call_command("for_agencies", "--agency", TEST_AGENCY_ID, "--", name, stdout=out)
        return run, out.getvalue()

    def test_recurring_jobs_skip_an_agency_without_their_module(self):
        run, out = self.run_job("notify_overdue")
        run.assert_not_called()
        self.assertIn("skipped, it does not have check-settings", out)
        run, _out = self.run_job("notify_overdue", have=(modules.VEHICLE_CHECKS,))
        run.assert_called_once()
        # Equipment maintenance has overdue problems of its own once equipment checks are open (#836).
        run, _out = self.run_job("notify_overdue", have=(modules.EQUIPMENT_MAINTENANCE,))
        run.assert_not_called()
        with open_equipment_checks():
            run, _out = self.run_job("notify_overdue", have=(modules.EQUIPMENT_MAINTENANCE,))
        run.assert_called_once()

        # So do its sessions, which the same job ends (issue #837).
        for have, called in ((NONE, 0), ((modules.VEHICLE_CHECKS,), 1)):
            run, _out = self.run_job("close_inactive_sessions", have=have)
            self.assertEqual(run.call_count, called)
        equipment = (modules.EQUIPMENT_MAINTENANCE,)
        run, _out = self.run_job("close_inactive_sessions", have=equipment)
        run.assert_not_called()
        with open_equipment_checks():
            run, _out = self.run_job("close_inactive_sessions", have=equipment)
        run.assert_called_once()

        # The one maintenance worker runs if either subject module is subscribed.
        run, out = self.run_job("notify_maintenance_due_alerts")
        run.assert_not_called()
        self.assertIn("skipped, it does not have maintenance", out)
        for selected in (
            (modules.VEHICLE_MAINTENANCE,),
            (modules.EQUIPMENT_MAINTENANCE,),
            (modules.VEHICLE_MAINTENANCE, modules.EQUIPMENT_MAINTENANCE),
        ):
            with self.subTest(selected=selected):
                run, _out = self.run_job("notify_maintenance_due_alerts", have=selected)
                run.assert_called_once()

        run, _out = self.run_job("deliver_notifications")
        run.assert_called_once()


def make_agency(agency_id=AGENCY):
    return Agency.objects.create(
        id=agency_id, name="Module test agency", database_name=database_name(agency_id)
    )


class CommandRefusalTests(TransactionTestCase):
    """run_command needs an autocommit boundary, so this is a TransactionTestCase."""

    def test_commands_are_refused_after_their_own_authorization(self):
        actor = object()

        def prepare(actor):  # pragma: no cover - never reached
            raise AssertionError

        prepare.__module__ = "cya.kits.commands"
        with (
            modules.test_agency_modules(NONE),
            mock.patch.object(audit_commands, "_execute_attempt") as attempt,
        ):
            audit_commands.run_command(
                organization_id=TEST_AGENCY_ID,
                operation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c02",
                command_type="KIT_TEST",
                request_digest="0" * 64,
                correlation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c03",
                request_attempt_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c04",
                authorize=lambda organization: actor,
                prepare=prepare,
            )
        command = attempt.call_args.args[0]
        with self.assertRaises(audit_commands.CommandDenied) as denied:
            command.authorize(None)
        self.assertIs(denied.exception.actor, actor)


class SubscriptionRecordTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", "routing"}

    def test_setup_subscribes_with_an_audit_event_copied_to_the_agency(self):
        agency = make_agency()
        with transaction.atomic(using=ROUTING_ALIAS):
            provisioning.subscribe_at_setup(
                agency, modules.VEHICLE_CHECKS, RoutingActor.system_admin(ACTOR, "agency setup")
            )
        [change] = AgencyModuleChange.objects.all()
        self.assertEqual(
            (change.module, change.subscribed, change.source),
            (modules.VEHICLE_CHECKS, True, AgencyModuleChange.PROVISIONING),
        )
        event = change.audit_event
        self.assertEqual(
            (event.action, event.agency_id, event.actor_kind, event.actor_id),
            (AgencyModuleChange.SUBSCRIBE, AGENCY, "SYSTEM_ADMIN", ACTOR),
        )
        self.assertTrue(RoutingAuditOutbox.objects.filter(event=event).exists())
        self.assertEqual(modules.subscribed_modules(AGENCY), {modules.VEHICLE_CHECKS})
        self.assertEqual(modules.agency_modules(AGENCY), {modules.VEHICLE_CHECKS})

    def test_the_latest_change_decides_and_the_records_are_append_only(self):
        agency = make_agency()
        with transaction.atomic(using=ROUTING_ALIAS):
            provisioning.subscribe_at_setup(
                agency, modules.VEHICLE_CHECKS, RoutingActor.operator("test setup")
            )
        self.assertEqual(modules.subscribed_modules(AGENCY), {modules.VEHICLE_CHECKS})
        with transaction.atomic(using=ROUTING_ALIAS):
            recorded = record_change(
                operation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c05",
                actor=RoutingActor.system_admin(ACTOR),
                action=AgencyModuleChange.END,
                target=("agency", AGENCY),
                prior=None,
                new={"module": modules.VEHICLE_CHECKS, "subscribed": False},
                agency=AGENCY,
            )
            AgencyModuleChange.objects.create(
                agency=agency,
                module=modules.VEHICLE_CHECKS,
                subscribed=False,
                source=AgencyModuleChange.CONSOLE,
                reason="Test.",
                recorded_at=recorded.event.recorded_at,
                audit_event=recorded.event,
            )
        self.assertEqual(modules.subscribed_modules(AGENCY), frozenset())
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            with connection_cursor() as cursor:
                cursor.execute("UPDATE routing_agency_module_change SET reason = 'x'")
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            with connection_cursor() as cursor:
                cursor.execute("DELETE FROM routing_agency_module_change")

    def test_no_source_writes_a_row_without_its_event(self):
        # Only the 16.0.0 migration wrote rows without an event, before it installed the
        # trigger; a MIGRATION row now needs its event like any other (Codex, PR #544).
        agency = make_agency()
        for source in (
            AgencyModuleChange.MIGRATION,
            AgencyModuleChange.PROVISIONING,
            AgencyModuleChange.CONSOLE,
        ):
            with self.subTest(source=source):
                with (
                    self.assertRaisesMessage(
                        DatabaseError, "a module change needs its audit event"
                    ),
                    transaction.atomic(using=ROUTING_ALIAS),
                ):
                    AgencyModuleChange.objects.create(
                        agency=agency,
                        module=modules.INVENTORY,
                        subscribed=True,
                        source=source,
                        reason="Forged.",
                        recorded_at=agency_time(),
                    )
        self.assertEqual(modules.subscribed_modules(AGENCY), frozenset())

    def test_a_change_without_its_audit_event_is_refused(self):
        agency = make_agency()
        with transaction.atomic(using=ROUTING_ALIAS):
            recorded = record_change(
                operation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4c06",
                actor=RoutingActor.system_admin(ACTOR),
                action="SOMETHING_ELSE",
                target=("agency", AGENCY),
                prior=None,
                new={},
                agency=AGENCY,
            )
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            AgencyModuleChange.objects.create(
                agency=agency,
                module=modules.VEHICLE_CHECKS,
                subscribed=True,
                source=AgencyModuleChange.CONSOLE,
                reason="Test.",
                recorded_at=recorded.event.recorded_at,
                audit_event=recorded.event,
            )
        self.assertFalse(AgencyModuleChange.objects.exists())


def agency_time():
    from django.utils import timezone

    return timezone.now()


def connection_cursor():
    from django.db import connections

    return connections[ROUTING_ALIAS].cursor()
