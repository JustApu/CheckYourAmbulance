"""Required route-mark and route-behaviour coverage for view-as (SPEC TEN-15, issue #414)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests, requires_full_install

require_module_for_tests("vehicle_checks")

import asyncio
import re
import uuid
from collections import Counter
from contextlib import ExitStack
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from asgiref.testing import ApplicationCommunicator
from channels.routing import URLRouter
from channels.sessions import SessionMiddlewareStack
from django.conf import settings
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.management import call_command
from django.db import connections, transaction
from django.test import RequestFactory, override_settings
from django.urls import URLPattern, URLResolver, get_resolver, resolve, reverse
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.attention import shared_picture as readiness_shared_picture
from cya.authorization.persistence import current_role_codes
from cya.authorization.roles import grant_initial_crew
from cya.checklists import commands as checklist_commands
from cya.checklists import published_cache
from cya.checklists.models import (
    ChecklistItemDef,
    ChecklistPublication,
    ChecklistTemplate,
    Compartment,
    Vehicle,
)
from cya.checklists.tests.support import ids as command_ids
from cya.checks.commands import record_check
from cya.deficiencies.asset_report import report_asset_problem
from cya.deficiencies.commands import record_correction, start_work
from cya.deficiencies.models import DeficiencyCategory, DeficiencyEvent
from cya.deficiencies.severity import ensure_default_severities
from cya.inspections.commands import open_or_join_session
from cya.kits.commands import add_kit_instance
from cya.kits.definitions import (
    create_kit_definition,
    publish_kit_definition_version,
    save_kit_definition_draft,
)
from cya.kits.models import KitDefinitionItem
from cya.kits.sealable import designate_kit_sealable
from cya.live_updates.groups import vehicle_group, view_as_group
from cya.live_updates.routing import websocket_urlpatterns
from cya.paper.commands import record_paper_entry_batch
from cya.routing import troubleshoot
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import RoutingAuditEvent, RoutingAuditOutbox
from cya.routing.registries import registered_objects
from cya.routing.test_troubleshoot_scope import ScopeCase
from cya.seals.audit_programs import set_audit_program
from cya.seals.audit_selection import select_audits
from cya.seals.models import KitAuditSelection
from cya.seals.tests.audit_support import append_synthetic_reseal
from cya.testing.agency import TEST_AGENCY_ID
from cya.testing.installed import installed
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings
from cya.view_as.context import ViewAsContext, from_access
from cya.view_as.middleware import ViewAsASGIMiddleware, ViewAsMiddleware
from cya.view_as.routes import (
    READABLE,
    READABLE_ROUTE_NAMES,
    REFUSED,
    ROUTE_MARKS,
    URL_ROUTE_NAMES,
    WEBSOCKET_ROUTE_NAMES,
    mark_websocket_route,
    route_is_readable,
)

if installed("inventory"):
    _inventory_route_fixtures = registered_objects("ROUTE_FIXTURES")[0][1]
    INVENTORY_ROUTE_KWARGS = _inventory_route_fixtures.VIEW_AS_ROUTE_KWARGS
    INVENTORY_ROUTE_QUERY = _inventory_route_fixtures.VIEW_AS_ROUTE_QUERY
    seed_view_as_records = _inventory_route_fixtures.seed_view_as_records
else:  # Ambulance checks installed alone: there are no Inventory records or routes.
    INVENTORY_ROUTE_KWARGS = INVENTORY_ROUTE_QUERY = {}

    def seed_view_as_records(*args, **kwargs):
        return {}


UUID = "00000000-0000-4000-8000-000000000001"
READABLE_URL_ROUTE_NAMES = READABLE_ROUTE_NAMES - WEBSOCKET_ROUTE_NAMES
NON_READ_METHODS = ("OPTIONS", "POST", "PUT", "PATCH", "DELETE", "TRACE", "CONNECT")
ROUTE_PARAMS = {
    "action": "open",
    "fmt": "csv",
    "kind": "kit",
    "name": "favicon.svg",
}
ROUTE_QUERY = {
    "api-deficiency-suggestions": {"vehicle_id": UUID},
    "inspection-paper-entry-new": {"template": UUID},
}
MUST_REFUSE_GET_ROUTE_NAMES = frozenset(
    {
        "api-notification-failures",
        "api-paper-entry-performers",
        "api-view-preferences",
        "administration-accounts",
        "administration-role-history",
        "administration-roles",
        "api-deficiency-photo-image",
        "inspection-vehicle-print",
        "kit-library-export",
        "kit-library-template",
        "mail-relay",
        "sign-in",
        "sign-in-callback",
        "sign-out",
        "system-admin-callback",
        "system-admin-sign-in",
        "system-admin-sign-out",
        "vehicle-file-export",
        "vehicle-file-template",
    }
)
DOWNLOAD_ROUTE_NAMES = frozenset(
    {
        "inspection-vehicle-print",
        "kit-library-export",
        "kit-library-template",
        "vehicle-file-export",
        "vehicle-file-template",
    }
)


def _named_routes(patterns=None, namespace=""):
    """Return every named URLPattern and fail visibly on an unnamed leaf route."""
    patterns = get_resolver().url_patterns if patterns is None else patterns
    routes = []
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            nested_namespace = (
                f"{namespace}:{pattern.namespace}"
                if namespace and pattern.namespace
                else pattern.namespace or namespace
            )
            routes.extend(_named_routes(pattern.url_patterns, namespace=nested_namespace))
        elif isinstance(pattern, URLPattern):
            name = pattern.name
            if name:
                routes.append((f"{namespace}:{name}" if namespace else name, pattern))
            else:
                routes.append((None, pattern))
    return routes


def _route_kwargs(pattern):
    values = {}
    for converter_name, key in re.findall(r"<(?:(\w+):)?(\w+)>", str(pattern.pattern)):
        if converter_name == "uuid":
            values[key] = UUID
        elif converter_name == "int":
            values[key] = 1
        elif key in ROUTE_PARAMS:
            values[key] = ROUTE_PARAMS[key]
        elif key.endswith("_id"):
            values[key] = UUID
        else:
            values[key] = "sample"
    return values


def _route_path(name, pattern, route_values=None):
    kwargs = _route_kwargs(pattern)
    route_values = route_values or {}
    kwargs.update({key: value for key, value in route_values.items() if key in kwargs})
    if (
        name.startswith("checklist-template") or name.startswith("checklist-override")
    ) and "template_id" in kwargs:
        kwargs["template_id"] = route_values.get("legacy_template_id", kwargs["template_id"])
    if name.startswith("kit-definition-content") and "item_id" in kwargs:
        kwargs["item_id"] = route_values.get("kit_content_item_id", kwargs["item_id"])
    for key, value_key in INVENTORY_ROUTE_KWARGS.get(name, ()):
        kwargs[key] = route_values.get(value_key, kwargs[key])
    if name.startswith(("vehicle-maintenance", "equipment-maintenance")):
        # Their rules, templates and records are not the other modules' (issues #807 and #808).
        module = name.split("-")[0]
        own = {"rule_id", "template_id", "work_id", "draft_id", "reading_id", "file_id", "meter"}
        own |= {"subject_id", "contract_id", "problem_id"}
        for key in own & set(kwargs):
            kwargs[key] = route_values.get(f"{module}_maintenance_{key}", kwargs[key])
        if "contract_id" in kwargs and "file_id" in kwargs:
            kwargs["file_id"] = route_values.get(
                f"{module}_maintenance_contract_file_id", kwargs["file_id"]
            )
    if name.startswith("equipment-maintenance-checklist-template") and "template_id" in kwargs:
        # A checklist template of an asset, which is not a template of maintenance rules (#835).
        kwargs["template_id"] = route_values.get("check_template_id", kwargs["template_id"])
    if name.startswith("purchasing") and "kind" in kwargs:
        kwargs["kind"] = "locations"
    path = reverse(name, kwargs=kwargs)
    query = dict(ROUTE_QUERY.get(name, {}))
    if name == "inspection-paper-entry-new":
        query["template"] = route_values.get("template_id", query["template"])
    if name == "api-deficiency-suggestions":
        query["vehicle_id"] = route_values.get("vehicle_id", query["vehicle_id"])
    if name in {"api-deficiency-assignment", "api-deficiency-dependency"}:
        query["as_of"] = route_values.get("as_of", timezone.now().isoformat())
    for key, value_key in INVENTORY_ROUTE_QUERY.get(name, ()):
        query[key] = route_values.get(value_key, UUID)
    if query:
        path += "?" + urlencode(query)
    return path


def _sql_write_capture(writes, audit_inserts):
    def capture_sql(execute, sql, params, many, context):
        statement = sql.lstrip()
        while statement:
            if statement.startswith("/*"):
                end = statement.find("*/", 2)
                if end < 0:
                    statement = ""
                    break
                statement = statement[end + 2 :].lstrip()
            elif statement.startswith("#") or statement.startswith("--"):
                end = statement.find("\n")
                if end < 0:
                    statement = ""
                    break
                statement = statement[end + 1 :].lstrip()
            else:
                break
        write_statement = re.match(
            r"(ALTER|CALL|CREATE|DELETE|DROP|INSERT|REPLACE|TRUNCATE|UPDATE)\b",
            statement,
            flags=re.IGNORECASE,
        )
        result = execute(sql, params, many, context)
        if write_statement:
            audit_tables = (
                RoutingAuditEvent._meta.db_table,
                RoutingAuditOutbox._meta.db_table,
            )
            audit_insert = None
            if write_statement.group(1).upper() == "INSERT":
                audit_insert = next(
                    (
                        table
                        for table in audit_tables
                        if re.match(
                            rf"INSERT\s+INTO\s+`?{re.escape(table)}`?(?=\s|\(|$)",
                            statement,
                            flags=re.IGNORECASE,
                        )
                    ),
                    None,
                )
            if audit_insert:
                audit_inserts.append(audit_insert)
            else:
                writes.append(sql)
        return result

    return capture_sql


class ViewAsContextMiddleware:
    """Inject a context built from the test's currently open access before view-as middleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        values = request.session.get("_cya_test_view_as_context")
        if values:
            request.cya_view_as_context = ViewAsContext(*values)
        return self.get_response(request)


class ViewAsRouteMarkTests(ScopeCase):
    databases = {"default", ROUTING_ALIAS}

    def test_sql_write_capture_only_allows_inserts_into_audit_tables(self):
        writes = []
        audit_inserts = []
        capture_sql = _sql_write_capture(writes, audit_inserts)

        def execute(sql, _params, _many, _context):
            return sql

        event_table = RoutingAuditEvent._meta.db_table
        other_table = "unrelated_data"
        for table, quoted in (
            (event_table, False),
            (RoutingAuditOutbox._meta.db_table, True),
        ):
            identifier = f"`{table}`" if quoted else table
            capture_sql(
                execute,
                f"INSERT INTO {identifier} (id) VALUES (1)",
                (),
                False,
                None,
            )

        source_reference = f"INSERT INTO {other_table} (id) SELECT id FROM {event_table}"
        capture_sql(execute, source_reference, (), False, None)

        self.assertEqual(
            audit_inserts,
            [event_table, RoutingAuditOutbox._meta.db_table],
        )
        self.assertEqual(writes, [source_reference])

    @requires_full_install
    def test_every_url_and_websocket_route_has_one_valid_mark(self):
        routes = _named_routes()
        unnamed = [str(pattern.pattern) for name, pattern in routes if name is None]
        actual = [name for name, _pattern in routes if name is not None]
        self.assertEqual(unnamed, [])
        self.assertEqual(len(actual), len(set(actual)), "URL route names must be unique")
        self.assertEqual(set(actual), URL_ROUTE_NAMES)
        self.assertEqual(set(ROUTE_MARKS), URL_ROUTE_NAMES | WEBSOCKET_ROUTE_NAMES)
        self.assertTrue(READABLE_ROUTE_NAMES <= URL_ROUTE_NAMES | WEBSOCKET_ROUTE_NAMES)
        self.assertTrue(MUST_REFUSE_GET_ROUTE_NAMES <= set(ROUTE_MARKS))
        self.assertTrue(MUST_REFUSE_GET_ROUTE_NAMES.isdisjoint(READABLE_ROUTE_NAMES))
        self.assertTrue(DOWNLOAD_ROUTE_NAMES <= set(ROUTE_MARKS))
        self.assertTrue(DOWNLOAD_ROUTE_NAMES.isdisjoint(READABLE_ROUTE_NAMES))
        self.assertEqual(set(ROUTE_MARKS.values()), {READABLE, REFUSED})
        self.assertTrue(
            {name for name in URL_ROUTE_NAMES if name.startswith("system-admin-")}.isdisjoint(
                READABLE_ROUTE_NAMES
            )
        )
        websocket_names = [pattern.name for pattern in websocket_urlpatterns]
        self.assertEqual(len(websocket_names), len(set(websocket_names)))
        self.assertEqual(set(websocket_names), WEBSOCKET_ROUTE_NAMES)
        self.assertEqual(
            {pattern.callback.cya_view_as_route_name for pattern in websocket_urlpatterns},
            WEBSOCKET_ROUTE_NAMES,
        )
        self.assertFalse(route_is_readable("route-added-without-a-mark"))

    def test_each_non_read_method_is_refused_and_recorded_for_every_url_route(self):
        with transaction.atomic():
            grant_initial_crew(user=self.users[0], command_id=str(uuid.uuid4()))
        access = troubleshoot.open_access(
            administrator_id=str(self.admin.pk),
            agency_id=TEST_AGENCY_ID,
            scope_kind="VIEW_AS",
            scope_ids=[str(self.users[0].pk)],
            target_roles=["CREW"],
            reason="Synthetic route guard test.",
            operation_id=str(uuid.uuid4()),
        )
        context = from_access(access, str(self.admin.pk))
        request_factory = RequestFactory()
        application_calls = 0

        def application(_request):
            nonlocal application_calls
            application_calls += 1
            raise AssertionError("a non-read method reached a route")

        middleware = ViewAsMiddleware(application)
        routes = _named_routes()
        for route_name, pattern in routes:
            path = _route_path(route_name, pattern).split("?", 1)[0]
            self.assertEqual(resolve(path).view_name, route_name)
            for method in NON_READ_METHODS:
                with self.subTest(route=route_name, method=method):
                    request = request_factory.generic(method, path)
                    request.cya_view_as_context = context
                    request.resolver_match = resolve(path)
                    request.session = SessionStore()
                    response = middleware(request)
                    self.assertEqual(response.status_code, 403)
        refused_routes = [
            (name, pattern) for name, pattern in routes if ROUTE_MARKS[name] == REFUSED
        ]
        for route_name, pattern in refused_routes:
            path = _route_path(route_name, pattern).split("?", 1)[0]
            request = request_factory.get(path)
            request.cya_view_as_context = context
            request.resolver_match = resolve(path)
            request.session = SessionStore()
            self.assertEqual(middleware(request).status_code, 403)

        request = request_factory.get("/")
        request.cya_view_as_context = context
        request.resolver_match = SimpleNamespace(view_name="future:unmarked")
        request.session = SessionStore()
        self.assertEqual(middleware(request).status_code, 403)
        self.assertEqual(application_calls, 0)
        events = list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action="VIEW_AS_DENIED", target_id=access.pk)
            .order_by("recorded_at", "id")
        )
        expected_methods = len(routes) * len(NON_READ_METHODS)
        expected = expected_methods + len(refused_routes) + 1
        self.assertEqual(len(events), expected)
        self.assertEqual(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS)
            .filter(event_id__in=[event.pk for event in events])
            .count(),
            expected,
        )
        event_counts = Counter()
        for event in events:
            self.assertEqual(event.outcome, "DENIED")
            event_counts[(event.new_snapshot["route_name"], event.reason_code)] += 1
        expected_events = {
            (name, "METHOD_NOT_READ_ONLY"): len(NON_READ_METHODS) for name, _ in routes
        }
        expected_events.update({(name, "ROUTE_NOT_READABLE"): 1 for name, _ in refused_routes})
        expected_events[("future:unmarked", "ROUTE_NOT_READABLE")] = 1
        self.assertEqual(event_counts, expected_events)

    def test_websocket_route_wrapper_fails_closed_and_allows_only_the_marked_route(self):
        async def run_route(name):
            sent = []
            called = False

            async def consumer(_scope, _receive, send):
                nonlocal called
                called = True
                await send({"type": "websocket.close", "code": 1000})

            app = mark_websocket_route(name, consumer)

            async def send(message):
                sent.append(message)

            with mock.patch("cya.view_as.context._audit_refusal") as audit:
                await ViewAsASGIMiddleware(app)(
                    {
                        "type": "websocket",
                        "cya_view_as_context": ViewAsContext(UUID, UUID, UUID, TEST_AGENCY_ID),
                    },
                    lambda: None,
                    send,
                )
            return sent, called, audit

        sent, called, audit = asyncio.run(run_route("vehicle-live-updates"))
        self.assertTrue(called)
        self.assertEqual(sent, [{"type": "websocket.close", "code": 1000}])
        audit.assert_not_called()

        sent, called, audit = asyncio.run(run_route("unknown-websocket"))
        self.assertFalse(called)
        self.assertEqual(sent, [{"type": "websocket.close", "code": 4403}])
        audit.assert_called_once()
        self.assertEqual(audit.call_args.args[1], "ROUTE_NOT_READABLE")


@override_settings(**real_collaborator_settings())
class ReadableRouteViewAsTests(ScopeCase):
    """Run marked routes and fixture-backed candidates for each of the four target roles."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        middleware = list(settings.MIDDLEWARE)
        session_index = middleware.index("django.contrib.sessions.middleware.SessionMiddleware")
        middleware.insert(session_index + 1, "cya.view_as.test_routes.ViewAsContextMiddleware")
        cls._middleware_override = override_settings(MIDDLEWARE=middleware)
        cls._middleware_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._middleware_override.disable()
        super().tearDownClass()

    def setUp(self):
        self._readable_route_setup_complete = False
        self.addCleanup(self._cleanup_incomplete_setup)
        super().setUp()
        from cya.maintenance.bootstrap import STARTING_GRANTS, bootstrap_maintenance_access
        from cya.routing.modules import (
            INVENTORY,
            PURCHASING,
            VEHICLE_CHECKS,
            test_agency_modules,
        )
        from cya.testing.equipment_checks import open_equipment_checks

        modules = {VEHICLE_CHECKS, INVENTORY, PURCHASING, *STARTING_GRANTS}
        self.enterContext(test_agency_modules(modules))
        # Pages behind the closed gate of issue #832 are registered as readable too.
        self.enterContext(open_equipment_checks())
        from cya.authorization.inventory_bootstrap import (
            ensure_inventory_access_bootstrap,
        )

        self.google_harness = RoleHttpHarness(organization=self.org)
        self.agency_admin_client, self.agency_admin = self.google_harness.make_administrator(
            "view-as-route-admin"
        )
        self.targets = {}
        client, user = self.google_harness.sign_in("view-as-route-crew")
        self.targets["CREW"] = (client, user)
        client, user = self.google_harness.sign_in("view-as-route-supervisor")
        self.google_harness.change(self.agency_admin_client, user, role="SUPERVISOR")
        self.targets["SUPERVISOR"] = (client, user)
        client, user = self.google_harness.sign_in("view-as-route-supply")
        self.google_harness.change(self.agency_admin_client, user, role="SUPPLY_OFFICER")
        self.targets["SUPPLY_OFFICER"] = (client, user)
        self.targets["ADMINISTRATOR"] = (self.agency_admin_client, self.agency_admin)
        ensure_inventory_access_bootstrap(str(self.org.pk))
        for module in STARTING_GRANTS:
            bootstrap_maintenance_access(str(self.org.pk), module)
        self.route_values = self._seed_route_family_fixtures()
        self.route_values |= self._seed_maintenance_fixtures()
        self.route_values |= self._seed_purchasing_fixtures()
        self.routes = dict(_named_routes())
        if installed("inventory"):
            self.assertEqual(set(self.routes), URL_ROUTE_NAMES)
        else:
            self.assertLessEqual(set(self.routes), URL_ROUTE_NAMES)
        self._readable_route_setup_complete = True

    def _cleanup_incomplete_setup(self):
        if self._readable_route_setup_complete:
            return
        for database in self.databases:
            call_command(
                "flush",
                database=database,
                verbosity=0,
                interactive=False,
                reset_sequences=True,
            )

    def _seed_purchasing_fixtures(self):
        if not installed("purchasing"):
            return {}
        from cya.purchasing.lists import ValueText, create_value

        value = create_value(
            kind="LOCATION",
            text=ValueText("Synthetic station", address="Synthetic address"),
            organization_id=str(self.org.pk),
            actor_id=str(self.agency_admin.pk),
            **command_ids(),
        )
        return {"value_id": value.body["value_id"]}

    def _seed_maintenance_fixtures(self):
        """A rule, template, work, draft, file and contract of each maintenance module."""
        from cya.maintenance import assets, contract_files, contracts, files, rules, work
        from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE

        text = rules.RuleText(name="Synthetic service", time_amount=1, time_unit="years")
        done = {"kind": "REPAIR", "description": "Synthetic repair", "performed_by": "Synthetic"}

        def upload():
            return {
                "stored_file_id": str(uuid.uuid4()),
                "kind": "PDF",
                "original_sha256": "0" * 64,
                "content_hash": "0" * 64,
                "size_bytes": 1,
                "invoice": False,
            }

        def run(command, **values):
            return command(
                organization_id=str(self.org.pk),
                actor_id=str(self.agency_admin.pk),
                **command_ids(),
                **values,
            ).body

        subjects = [(VEHICLE_SCOPE, str(self.vehicles[0].pk))]
        if installed("equipment_maintenance"):  # Without it there are no assets and no routes.
            asset = run(
                assets.create_equipment_asset,
                values={"asset_tag": "SYN-ROUTE", "name": "Synthetic monitor"},
            )
            subjects.append((ASSET_SCOPE, asset["asset_id"]))
        found = {}
        for scope, subject_id in subjects:
            named = {scope.column: subject_id}
            template = run(rules.create_template, module=scope.module, text=text)
            rule = run(
                rules.create_rule, **named, text=text, start=rules.Start(timezone.now().date())
            )
            readings = {"hours": Decimal(1)} if scope.has_readings else {}
            posted = run(
                work.post_work,
                **named,
                text=work.WorkText(**done, performed_at=timezone.now(), readings=readings),
            )
            draft = run(work.save_draft, **named, text=work.WorkText(**done))
            file = run(files.add_file, scope=scope, draft_id=draft["draft_id"], **upload())
            values = {
                "subject_id": subject_id,
                "work_id": posted["work_id"],
                "draft_id": draft["draft_id"],
                "file_id": file["file_id"],
                "rule_id": rule["rules"][0]["rule_id"],
                "template_id": template["template_id"],
            }
            if vendor_id := self.route_values.get("supplier_id"):  # Suppliers are Inventory's.
                values["contract_id"] = run(
                    contracts.create_contract,
                    scope=scope,
                    text=contracts.ContractText("SERVICE", "Synthetic plan", vendor_id),
                    terms=(contracts.TermChange(timezone.now().date()),),
                    cover=(contracts.CoverChange(scope.kind, (subject_id,)),),
                )["contract_id"]
                values["contract_file_id"] = run(
                    contract_files.add_contract_file,
                    scope=scope,
                    contract_id=values["contract_id"],
                    about=scope.kind,
                    **upload(),
                )["file_id"]
            if not scope.has_readings:
                # The category and severity are those of the vehicle's problem (issue #836).
                values["problem_id"] = run(
                    report_asset_problem,
                    asset_id=subject_id,
                    category_id=self.route_values["category_id"],
                    severity="HIGH",
                    summary="Synthetic route problem",
                    description="Synthetic route fixture evidence.",
                )["deficiency_id"]
            if scope.has_readings:
                values.update(reading_id=posted["entries"]["hours"], meter="hours")
            found.update({f"{scope.module}_{key}": value for key, value in values.items()})
        if installed("equipment_maintenance"):
            from cya.equipment_maintenance.check_templates import save_template

            found["check_template_id"] = run(
                save_template,
                user=self.agency_admin,
                name="Synthetic checklist",
                items=[{"name": "Synthetic item", "kind": "condition"}],
            )["template_id"]
        return found

    def _seed_route_family_fixtures(self):
        """Synthetic, cross-linked checklist, kit, session, paper and deficiency rows."""
        from cya.checklists.cutover import migrate_to_vehicle_checklists
        from cya.operations.templates import create_vehicle_checklist

        organization_id = str(self.org.pk)
        vehicle_id = str(self.vehicles[0].pk)
        admin_id = str(self.agency_admin.pk)
        crew = self.targets["CREW"][1]
        crew_id = str(crew.pk)

        def context(actor_id):
            return {"organization_id": organization_id, "actor_id": str(actor_id), **command_ids()}

        slot_id = new_id()
        compartment_effective_at = timezone.now() - timedelta(days=1)
        compartments = [
            Compartment.objects.create(
                organization=self.org,
                vehicle=vehicle,
                stable_slot_id=slot_id,
                revision=1,
                label="Synthetic sealed compartment",
                effective_at=compartment_effective_at,
                sealable=True,
            )
            for vehicle in self.vehicles
        ]
        compartment = compartments[0]
        legacy_template = ChecklistTemplate.objects.create(
            organization=self.org,
            label="Synthetic legacy route checklist",
        )
        legacy_version_id = checklist_commands.save_template_draft(
            template_id=str(legacy_template.pk),
            items=[
                {
                    "new_item": "Synthetic route inspection item",
                    "display_order": 1,
                    "kind": "PRESENCE_CONDITION",
                    "instructions": "Synthetic route fixture.",
                    "allowed_outcomes": ["PASSED", "FAILED", "UNABLE_TO_INSPECT"],
                    "compartment_id": str(compartment.pk),
                }
            ],
            **context(admin_id),
        ).body["version_id"]
        checklist_commands.publish_template_version(
            version_id=legacy_version_id, **context(admin_id)
        )
        legacy_item_id = str(
            ChecklistItemDef.objects.get(checklist_version_id=legacy_version_id).item_id
        )
        migrate_to_vehicle_checklists(
            organization_id=organization_id,
            actor_id=admin_id,
            operation_id=str(uuid.uuid4()),
        )
        kit_definition_id = create_kit_definition(
            key="synthetic-route-kit",
            label="Synthetic route kit",
            **context(admin_id),
        ).body["definition_id"]
        kit_version_id = save_kit_definition_draft(
            definition_id=kit_definition_id,
            contents=[
                {
                    "new_item": "Synthetic route kit item",
                    "display_order": 1,
                    "kind": "PRESENCE_CONDITION",
                    "allowed_outcomes": ["PASSED", "FAILED"],
                }
            ],
            **context(admin_id),
        ).body["version_id"]
        publish_kit_definition_version(version_id=kit_version_id, **context(admin_id))
        kit_instance_id = add_kit_instance(
            label="Synthetic route physical kit",
            vehicle_id=vehicle_id,
            compartment_id=str(compartment.pk),
            definition_id=kit_definition_id,
            **context(admin_id),
        ).body["kit_id"]
        designate_kit_sealable(
            kit_id=kit_instance_id,
            sealable=True,
            **context(str(self.targets["SUPERVISOR"][1].pk)),
        )
        # A sealed kit and one recorded audit selection, for the selection detail page (#608).
        supervisor = self.targets["SUPERVISOR"][1]
        append_synthetic_reseal(
            self.org, supervisor, Vehicle.objects.get(pk=vehicle_id), kit_id=str(kit_instance_id)
        )
        set_audit_program(
            subject="KIT_DEFINITION",
            kit_definition_id=kit_definition_id,
            mode="RANDOM",
            period_days=30,
            select_count=1,
            **context(str(supervisor.pk)),
        )
        select_audits(str(self.org.pk))
        selection_id = KitAuditSelection.objects.get(organization=self.org).pk

        template_id = create_vehicle_checklist(
            vehicle_id=vehicle_id,
            label="Synthetic route checklist",
            **context(admin_id),
        ).body["checklist_id"]
        version_id = checklist_commands.save_template_draft(
            template_id=template_id,
            items=[
                {
                    "item_id": legacy_item_id,
                    "display_order": 1,
                    "kind": "PRESENCE_CONDITION",
                    "instructions": "Synthetic route fixture.",
                    "allowed_outcomes": ["PASSED", "FAILED", "UNABLE_TO_INSPECT"],
                    "compartment_id": str(compartment.pk),
                }
            ],
            placements=[{"definition_id": kit_definition_id, "display_order": 10}],
            **context(admin_id),
        ).body["version_id"]
        publication_instant = timezone.now().replace(second=0, microsecond=0)
        with mock.patch("django.utils.timezone.now", return_value=publication_instant):
            checklist_commands.publish_template_version(
                version_id=version_id,
                effective_at=publication_instant,
                **context(admin_id),
            )
        item_definition = ChecklistItemDef.objects.get(checklist_version_id=version_id)
        item_id = str(item_definition.item_id)

        kit_item = KitDefinitionItem.objects.get(version_id=kit_version_id)

        now = timezone.now()
        ensure_default_severities(organization_id, now)
        category = DeficiencyCategory.objects.create(
            organization_id=organization_id,
            stable_category_id=new_id(),
            revision=1,
            label="Synthetic route deficiency",
            supply_related=False,
            effective_at=now,
        )
        deficiency_id = record_check(
            vehicle_id=vehicle_id,
            item_id=item_id,
            checklist_version_id=version_id,
            outcome="FAILED",
            purpose="ROUTINE",
            deficiency={
                "create": {
                    "category_id": str(category.stable_category_id),
                    "severity": "HIGH",
                    "summary": "Synthetic route deficiency",
                    "description": "Synthetic route fixture evidence.",
                }
            },
            **context(crew_id),
        ).body["deficiency_ids"][0]
        last_event_id = str(
            DeficiencyEvent.objects.filter(deficiency_id=deficiency_id)
            .order_by("-sequence")
            .values_list("pk", flat=True)
            .first()
        )
        supervisor_id = str(self.targets["SUPERVISOR"][1].pk)
        start_work(
            deficiency_id=str(deficiency_id),
            expected_event_id=last_event_id,
            **context(supervisor_id),
        )
        last_event_id = str(
            DeficiencyEvent.objects.filter(deficiency_id=deficiency_id)
            .order_by("-sequence")
            .values_list("pk", flat=True)
            .first()
        )
        record_correction(
            deficiency_id=str(deficiency_id),
            expected_event_id=last_event_id,
            **context(crew_id),
        )

        session_id = open_or_join_session(
            vehicle_id=vehicle_id,
            template_id=template_id,
            **context(crew_id),
        ).body["session_id"]
        publication = ChecklistPublication.objects.get(checklist_version_id=version_id)
        performance_time = publication.effective_at.astimezone(ZoneInfo(self.org.station_zone))
        batch_id = record_paper_entry_batch(
            vehicle_id=vehicle_id,
            checklist_version_id=version_id,
            performed_on=performance_time.date(),
            performed_time=performance_time.time().replace(tzinfo=None),
            performer_ids=[crew_id],
            **context(crew_id),
        ).body["batch_id"]

        # The inventory module's records (cya/inventory/tests/route_fixtures.py; issue #692).
        inventory_values = seed_view_as_records(
            organization=self.org, crew=crew, admin_context=lambda: context(admin_id)
        )

        return {
            **inventory_values,
            "vehicle_id": vehicle_id,
            "template_id": template_id,
            "legacy_template_id": str(legacy_template.pk),
            "version_id": version_id,
            "item_id": item_id,
            "definition_id": kit_definition_id,
            "kit_content_item_id": str(kit_item.item_id),
            "kit_id": str(kit_instance_id),
            "session_id": str(session_id),
            "batch_id": str(batch_id),
            "deficiency_id": str(deficiency_id),
            "category_id": str(category.stable_category_id),
            "selection_id": str(selection_id),
            "subject_id": str(kit_instance_id),
            "as_of": timezone.now().isoformat(),
        }

    def _enable_view_as(self, client, user):
        access = troubleshoot.open_access(
            administrator_id=str(self.admin.pk),
            agency_id=str(self.org.pk),
            scope_kind="VIEW_AS",
            scope_ids=[str(user.pk)],
            target_roles=current_role_codes(user),
            reason="Synthetic route coverage test.",
            operation_id=str(uuid.uuid4()),
        )
        context = from_access(access, str(self.admin.pk))
        session = client.session
        session["_cya_test_view_as_context"] = [
            context.access_id,
            context.administrator_id,
            context.target_user_id,
            context.agency_id,
        ]
        session.save()
        client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
        return access

    @staticmethod
    def _assert_page_redirect_or_refusal(test_case, response, route_name, role):
        status = response.status_code
        if 200 <= status < 300:
            test_case.assertNotIn("attachment", response.get("Content-Disposition", "").lower())
            content_type = response.get("Content-Type", "").split(";", 1)[0].lower()
            test_case.assertTrue(
                content_type == "text/html"
                or content_type == "application/json"
                or content_type == "application/manifest+json"
                or content_type.endswith("+json")
                or content_type.startswith("image/"),
                f"{role}/{route_name}: unexpected page content type {content_type!r}",
            )
            return
        if status in {400, 401, 403, 404, 409, 410, 423, 429, 503}:
            return
        if 300 <= status < 400:
            location = response.get("Location", "")
            parsed = urlsplit(location)
            test_case.assertTrue(location, f"{role}/{route_name}: redirect has no Location")
            test_case.assertFalse(parsed.netloc and parsed.netloc != "testserver")
            test_case.assertFalse(location.startswith("//"))
            return
        test_case.fail(f"{role}/{route_name}: unexpected HTTP {status}")

    def test_every_readable_route_gets_a_target_role_request(self):
        successful_routes = set()
        for role, (client, user) in self.targets.items():
            access = self._enable_view_as(client, user)
            try:
                # setUp requires every route in a full install, so this narrows only a scoped one.
                for route_name in sorted(READABLE_URL_ROUTE_NAMES & set(self.routes)):
                    pattern = self.routes[route_name]
                    url = _route_path(route_name, pattern, self.route_values)
                    path = urlsplit(url).path
                    self.assertEqual(resolve(path).view_name, route_name)
                    with self.subTest(role=role, route=route_name):
                        writes = []
                        audit_inserts = []
                        capture_sql = _sql_write_capture(writes, audit_inserts)

                        denied_before = (
                            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
                            .filter(action="VIEW_AS_DENIED", target_id=access.pk)
                            .count()
                        )
                        with ExitStack() as stack:
                            for connection in connections.all():
                                stack.enter_context(connection.execute_wrapper(capture_sql))
                            published_cache.clear()
                            self.assertIsNone(
                                readiness_shared_picture.STORE.get(str(self.org.pk)),
                                f"{role}/{route_name} started with a shared readiness picture",
                            )
                            if route_name in {"fleet-readiness", "fleet-readiness-panel"}:
                                shared_picture_mock = stack.enter_context(
                                    mock.patch("cya.attention.readiness_views.live_picture")
                                )
                            response = client.get(url, follow=False)
                            if route_name in {"fleet-readiness", "fleet-readiness-panel"}:
                                shared_picture_mock.assert_not_called()
                            self.assertIsNone(
                                readiness_shared_picture.STORE.get(str(self.org.pk)),
                                f"{role}/{route_name} stored a shared readiness picture",
                            )
                            if hasattr(readiness_shared_picture.STORE, "_leases"):
                                self.assertNotIn(
                                    str(self.org.pk),
                                    readiness_shared_picture.STORE._leases,
                                    f"{role}/{route_name} retained a readiness lease",
                                )
                        if 200 <= response.status_code < 400:
                            successful_routes.add(route_name)
                        self._assert_page_redirect_or_refusal(self, response, route_name, role)
                        # The access's own request log (TEN-15, #417) is the one write allowed.
                        writes = [
                            sql for sql in writes if "routing_troubleshoot_request" not in sql
                        ]
                        self.assertEqual(writes, [], f"{role}/{route_name} issued a database write")
                        denial_records = list(
                            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
                            .filter(
                                action="VIEW_AS_DENIED",
                                target_id=access.pk,
                            )
                            .order_by("recorded_at", "id")
                            .values_list("reason_code", "new_snapshot")
                        )
                        new_denials = denial_records[denied_before:]
                        self.assertEqual(
                            Counter(audit_inserts),
                            Counter(
                                {
                                    RoutingAuditEvent._meta.db_table: len(new_denials),
                                    RoutingAuditOutbox._meta.db_table: len(new_denials),
                                }
                            ),
                            f"{role}/{route_name}: refusal audit event/outbox mismatch",
                        )
                        # A page the target role may not open is refused as it would be for
                        # the target (NOT_PERMITTED, 403); that is a refused read, not an effect.
                        allowed_reasons = {"AGENCY_STATE_WRITE"}
                        if response.status_code == 403:
                            allowed_reasons.add("NOT_PERMITTED")
                        self.assertEqual(
                            {reason for reason, _snapshot in new_denials} - allowed_reasons,
                            set(),
                            f"{role}/{route_name} triggered a guarded effect",
                        )
                        for reason, snapshot in new_denials:
                            self.assertEqual(reason, snapshot["refusal_code"])
                            self.assertEqual(snapshot["access_id"], str(access.pk))
                            self.assertEqual(snapshot["route_name"], route_name)
                        if new_denials:
                            self.assertIn(response.status_code, {403, 503})
                        self.assertNotIn(
                            settings.SESSION_COOKIE_NAME,
                            response.cookies,
                            f"{role}/{route_name} changed the session cookie",
                        )
                        self.assertEqual(
                            [len(cache) for cache in published_cache._CACHES],
                            [0, 0, 0, 0],
                            f"{role}/{route_name} populated a shared checklist cache",
                        )
            finally:
                troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
                session = client.session
                session.pop("_cya_test_view_as_context", None)
                session.save()
                client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
        self.assertEqual(
            successful_routes & READABLE_URL_ROUTE_NAMES,
            READABLE_URL_ROUTE_NAMES & set(self.routes),
            "every route marked readable must reach its page or an in-app redirect "
            "for at least one role",
        )

    def test_target_can_search_only_vehicles_in_their_agency(self):
        client, target = self.targets["ADMINISTRATOR"]
        target_vehicle_name = self.vehicles[0].display_name
        other_agency = Organization.objects.create(
            name="Synthetic unrelated agency", station_zone="UTC"
        )
        Vehicle.objects.create(
            organization=other_agency,
            display_name=f"{target_vehicle_name} hidden",
            number="H0",
        )
        access = self._enable_view_as(client, target)
        try:
            response = client.get(reverse("vehicle-admin-list"), {"q": target_vehicle_name})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                [vehicle["id"] for vehicle in response.context["vehicles"]],
                [self.vehicles[0].pk],
            )
        finally:
            troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
            session = client.session
            session.pop("_cya_test_view_as_context", None)
            session.save()
            client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key

    def test_readable_websocket_connects_for_each_target_role(self):
        vehicle = self.vehicles[0]
        group = vehicle_group(str(self.org.pk), str(self.org.pk), str(vehicle.pk))
        app = SessionMiddlewareStack(ViewAsASGIMiddleware(URLRouter(websocket_urlpatterns)))

        async def connect(client, context):
            cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
            communicator = ApplicationCommunicator(
                app,
                {
                    "type": "websocket",
                    "path": f"/ws/v1/vehicles/{vehicle.pk}/live/",
                    "headers": [
                        (b"host", b"testserver"),
                        (b"cookie", f"{settings.SESSION_COOKIE_NAME}={cookie}".encode()),
                    ],
                    "query_string": b"",
                    "subprotocols": [],
                    "cya_view_as_context": context,
                    "cya_view_as_groups": {group, view_as_group(context.access_id)},
                },
            )
            await communicator.send_input({"type": "websocket.connect"})
            accepted = await communicator.receive_output(timeout=5)
            ready = await communicator.receive_output(timeout=5)
            await communicator.send_input({"type": "websocket.disconnect", "code": 1000})
            await communicator.wait(timeout=5)
            return accepted, ready

        for role, (client, user) in self.targets.items():
            access = self._enable_view_as(client, user)
            try:
                context = from_access(access, str(self.admin.pk))
                accepted, ready = asyncio.run(connect(client, context))
                with self.subTest(role=role):
                    self.assertEqual(accepted["type"], "websocket.accept")
                    self.assertIn('"type":"connection.ready"', ready["text"])
                    self.assertIn(str(vehicle.pk), ready["text"])
            finally:
                troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
                session = client.session
                session.pop("_cya_test_view_as_context", None)
                session.save()
                client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
